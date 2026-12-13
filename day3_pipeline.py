import json
import re
import sqlite3
from typing import Literal, Optional
from openai import OpenAI
from pydantic import BaseModel, Field, ValidationError

client = OpenAI(base_url="http://localhost:11434/v1", api_key="ollama")
MODEL_NAME = "qwen2.5-coder:3b"
DB_PATH = "triage_cache.db"


class TicketTriage(BaseModel):
    cat: Literal["refund", "bug", "billing", "other"]
    urg: Literal["low", "med", "high"]
    oid: Optional[str] = None
    amt: float = Field(ge=0)
    risk: bool


class DraftResponse(BaseModel):
    policy_used: str
    reply: str = Field(max_length=400)


def init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            raw_text TEXT NOT NULL,
            triage_json TEXT NOT NULL,
            status TEXT NOT NULL,
            policy_used TEXT NOT NULL,
            draft_reply TEXT NOT NULL,
            total_tokens INTEGER NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def retrieve_top_policies(ticket_text: str, category: str, top_k: int = 2) -> list[dict]:
    with open("policies.json", "r", encoding="utf-8-sig") as f:
        policies = json.load(f)

    words = set(re.findall(r"\w+", ticket_text.lower()))
    words.add(category.lower())

    scored = []
    for pol in policies:
        overlap = len(words.intersection(set(pol["tags"])))
        scored.append((overlap, pol))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [pol for _, pol in scored[:top_k]]


def classify_ticket(ticket_text: str) -> tuple[TicketTriage, int]:
    # Explicit keys + tiny format example keeps 3B models reliable while staying token-lean
    system_prompt = (
        "Return valid JSON matching this exact schema: "
        '{"cat": "refund|bug|billing|other", "urg": "low|med|high", "oid": "string or null", "amt": 0, "risk": false}. '
        "Rules: use bug for 502/errors/crashes/broken features; use refund for returns/cancellations; "
        "use billing for duplicate/wrong charges; set risk=true if amt>100 or chargeback/legal threat."
    )

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": ticket_text.strip()},
    ]

    tokens_used = 0
    last_raw = ""
    for _ in range(3):
        resp = client.chat.completions.create(
            model=MODEL_NAME,
            temperature=0,
            response_format={"type": "json_object"},
            messages=messages,
        )
        tokens_used += resp.usage.prompt_tokens + resp.usage.completion_tokens
        last_raw = resp.choices[0].message.content
        try:
            return TicketTriage.model_validate_json(last_raw), tokens_used
        except ValidationError as e:
            err = e.errors()[0]
            field = ".".join(str(x) for x in err["loc"])
            messages.append({"role": "assistant", "content": last_raw})
            messages.append({"role": "user", "content": f"Error on key '{field}': {err['msg']}. Return valid JSON."})

    raise RuntimeError(f"Classification failed after retries. Last model output: {last_raw}")


def draft_reply(ticket_text: str, triage: TicketTriage, policies: list[dict]) -> tuple[DraftResponse, int]:
    rules_context = "\n".join(f"- [{p['id']}] {p['rule']}" for p in policies)

    system_prompt = (
        "Write a polite, concise customer support reply (max 2 sentences) using ONLY the rules below. "
        'Return JSON: {"policy_used": "exact rule ID", "reply": "your short reply"}.\n'
        f"Rules:\n{rules_context}"
    )

    resp = client.chat.completions.create(
        model=MODEL_NAME,
        temperature=0.2,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Category: {triage.cat} | Ticket: {ticket_text.strip()}"},
        ],
    )
    tokens_used = resp.usage.prompt_tokens + resp.usage.completion_tokens
    data = json.loads(resp.choices[0].message.content)
    # Trim reply safely if the model writes slightly over 400 chars instead of crashing
    data["reply"] = str(data.get("reply", ""))[:400]
    draft = DraftResponse.model_validate(data)
    return draft, tokens_used


def run_pipeline(ticket_text: str, conn: sqlite3.Connection) -> dict:
    triage, t1 = classify_ticket(ticket_text)
    top_rules = retrieve_top_policies(ticket_text, triage.cat, top_k=2)
    status = "HUMAN_APPROVAL_REQUIRED" if (triage.risk or triage.amt > 100) else "AUTO_READY"
    draft, t2 = draft_reply(ticket_text, triage, top_rules)
    total_tokens = t1 + t2

    conn.execute(
        """
        INSERT INTO tickets (raw_text, triage_json, status, policy_used, draft_reply, total_tokens)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (ticket_text.strip(), triage.model_dump_json(), status, draft.policy_used, draft.reply, total_tokens),
    )
    conn.commit()

    return {
        "triage": triage.model_dump(),
        "status": status,
        "policy_used": draft.policy_used,
        "reply": draft.reply,
        "total_tokens": total_tokens,
    }


if __name__ == "__main__":
    db = init_db()

    test_batch = [
        "Hi team, Order #KB-8841 is 9 days late. Refund my $145 now or I'm filing a chargeback! - Rahul",
        "Hey, the export button on my dashboard spins forever and throws error 502. No rush.",
        "I was charged twice ($29 each) for my monthly plan today. Transaction #TX-409.",
    ]

    for i, msg in enumerate(test_batch, start=1):
        out = run_pipeline(msg, db)
        print(f"\n=== TICKET {i} ===")
        print(f"Gate Status:  {out['status']}")
        print(f"Triage Data:  {out['triage']}")
        print(f"Policy Used:  {out['policy_used']}")
        print(f"Draft Reply:  {out['reply']}")
        print(f"Total Tokens: {out['total_tokens']}")
