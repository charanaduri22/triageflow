import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from typing import Literal, Optional
import requests
from dotenv import load_dotenv
from openai import OpenAI
from pydantic import BaseModel, Field, ValidationError

load_dotenv()


def get_config(key: str, default: str) -> str:
    val = os.getenv(key)
    if val:
        return val
    try:
        import streamlit as st
        if key in st.secrets:
            return str(st.secrets[key])
    except Exception:
        pass
    return default


API_BASE_URL = get_config("LLM_BASE_URL", "http://localhost:11434/v1")
API_KEY = get_config("LLM_API_KEY", "ollama")
MODEL_NAME = get_config("LLM_MODEL", "qwen2.5-coder:3b")
DISCORD_WEBHOOK_URL = get_config("DISCORD_WEBHOOK_URL", "")
DB_PATH = "triageflow.db"

client = OpenAI(base_url=API_BASE_URL, api_key=API_KEY)


class TicketTriage(BaseModel):
    cat: Literal["refund", "bug", "billing", "other"]
    urg: Literal["low", "med", "high"]
    oid: Optional[str] = None
    amt: float = Field(ge=0)
    threat: bool


class DraftResponse(BaseModel):
    policy_used: str
    reply: str = Field(max_length=300)


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cache (
            ticket_hash TEXT PRIMARY KEY,
            result_json TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            customer_email TEXT NOT NULL,
            raw_text TEXT NOT NULL,
            cat TEXT NOT NULL,
            urg TEXT NOT NULL,
            oid TEXT,
            amt REAL NOT NULL,
            status TEXT NOT NULL,
            policy_used TEXT NOT NULL,
            draft_reply TEXT NOT NULL,
            tokens_used INTEGER NOT NULL,
            cached INTEGER NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def get_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.lower().split()).encode("utf-8")).hexdigest()


def retrieve_top_policies(ticket_text: str, category: str, top_k: int = 2) -> list[dict]:
    with open("policies.json", "r", encoding="utf-8-sig") as f:
        policies = json.load(f)

    words = set(re.findall(r"\w+", ticket_text.lower()))
    words.add(category.lower())

    scored = [(len(words.intersection(set(p["tags"]))), p) for p in policies]
    scored.sort(key=lambda x: x[0], reverse=True)
    return [p for _, p in scored[:top_k]]


def classify_ticket(ticket_text: str) -> tuple[TicketTriage, int]:
    system_prompt = (
        "Return valid JSON only: "
        '{"cat":"refund|bug|billing|other","urg":"low|med|high","oid":"str|null","amt":0,"threat":false}. '
        "cat rules: bug=502/error/crash/broken/export; refund=return/cancel order; "
        "billing=double charge/overcharge/invoice; other=general questions about shipping time or support hours. "
        "threat=true ONLY if user threatens chargeback or lawyer."
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": ticket_text.strip()},
    ]
    tokens = 0
    for _ in range(3):
        resp = client.chat.completions.create(
            model=MODEL_NAME,
            temperature=0,
            max_tokens=80,
            response_format={"type": "json_object"},
            messages=messages,
        )
        tokens += resp.usage.prompt_tokens + resp.usage.completion_tokens
        raw = resp.choices[0].message.content
        try:
            return TicketTriage.model_validate_json(raw), tokens
        except ValidationError as e:
            err = e.errors()[0]
            field = ".".join(str(x) for x in err["loc"])
            messages.append({"role": "assistant", "content": raw})
            messages.append({"role": "user", "content": f"Fix '{field}': {err['msg']}. JSON only."})
    raise RuntimeError("Classification failed after retries")


def draft_reply(ticket_text: str, triage: TicketTriage, policies: list[dict]) -> tuple[DraftResponse, int]:
    rules_context = "\n".join(f"- [{p['id']}] {p['rule']}" for p in policies)
    system_prompt = (
        "Write a polite 1-sentence support reply (under 25 words) using ONLY the rules below. "
        "Never mention internal limits, chargebacks, or lawyers. "
        'Return JSON: {"policy_used":"RULE-ID","reply":"short sentence"}.\n'
        f"Rules:\n{rules_context}"
    )
    resp = client.chat.completions.create(
        model=MODEL_NAME,
        temperature=0.1,
        max_tokens=85,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"cat={triage.cat} | {ticket_text.strip()}"},
        ],
    )
    tokens = resp.usage.prompt_tokens + resp.usage.completion_tokens
    data = json.loads(resp.choices[0].message.content)
    data["reply"] = str(data.get("reply", ""))[:300]
    return DraftResponse.model_validate(data), tokens


def send_escalation_alert(ticket_id: int, customer_email: str, triage: TicketTriage, text: str) -> bool:
    alert_msg = (
        f"[ALERT] Ticket #{ticket_id} requires HUMAN APPROVAL | "
        f"Cat: {triage.cat} | Amount: ${triage.amt} | Threat: {triage.threat} | From: {customer_email}"
    )
    if DISCORD_WEBHOOK_URL:
        try:
            requests.post(
                DISCORD_WEBHOOK_URL,
                json={"content": f"**{alert_msg}**\n> {text[:200]}"},
                timeout=5,
            )
            return True
        except requests.RequestException:
            return False
    return True


def process_incoming_ticket(customer_email: str, ticket_text: str) -> dict:
    conn = get_db()
    t_hash = get_hash(ticket_text)
    row = conn.execute("SELECT result_json FROM cache WHERE ticket_hash = ?", (t_hash,)).fetchone()

    if row:
        cached_data = json.loads(row["result_json"])
        tokens_used = 0
        is_cached = 1
    else:
        triage, t1 = classify_ticket(ticket_text)
        needs_human = triage.threat or (triage.amt > 100)

        if needs_human:
            status = "HUMAN_APPROVAL_REQUIRED"
            policy_used = "ESCALATION-GATE"
            reply_text = "Thank you for reaching out. Your request has been escalated to a senior specialist for priority review."
            tokens_used = t1
        else:
            top_rules = retrieve_top_policies(ticket_text, triage.cat, top_k=2)
            draft, t2 = draft_reply(ticket_text, triage, top_rules)
            status = "AUTO_READY"
            policy_used = draft.policy_used
            reply_text = draft.reply
            tokens_used = t1 + t2

        cached_data = {
            "cat": triage.cat,
            "urg": triage.urg,
            "oid": triage.oid,
            "amt": triage.amt,
            "threat": triage.threat,
            "status": status,
            "policy_used": policy_used,
            "reply": reply_text,
        }
        conn.execute(
            "INSERT OR REPLACE INTO cache (ticket_hash, result_json) VALUES (?, ?)",
            (t_hash, json.dumps(cached_data)),
        )
        is_cached = 0

    now_iso = datetime.now(timezone.utc).isoformat()
    cursor = conn.execute(
        """
        INSERT INTO tickets (
            created_at, customer_email, raw_text, cat, urg, oid, amt,
            status, policy_used, draft_reply, tokens_used, cached
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            now_iso,
            customer_email,
            ticket_text.strip(),
            cached_data["cat"],
            cached_data["urg"],
            cached_data["oid"],
            cached_data["amt"],
            cached_data["status"],
            cached_data["policy_used"],
            cached_data["reply"],
            tokens_used,
            is_cached,
        ),
    )
    ticket_id = cursor.lastrowid
    conn.commit()
    conn.close()

    if cached_data["status"] == "HUMAN_APPROVAL_REQUIRED":
        triage_obj = TicketTriage(
            cat=cached_data["cat"],
            urg=cached_data["urg"],
            oid=cached_data["oid"],
            amt=cached_data["amt"],
            threat=cached_data["threat"],
        )
        send_escalation_alert(ticket_id, customer_email, triage_obj, ticket_text)

    return {
        "ticket_id": ticket_id,
        "cached": bool(is_cached),
        "tokens_used": tokens_used,
        **cached_data,
    }
