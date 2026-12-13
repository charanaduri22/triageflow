import hashlib
import json
import re
import sqlite3
import time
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
    threat: bool  # True ONLY if customer explicitly threatens chargeback, lawsuit, or lawyer


class DraftResponse(BaseModel):
    policy_used: str
    reply: str = Field(max_length=300)


def init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pipeline_cache (
            ticket_hash TEXT PRIMARY KEY,
            result_json TEXT NOT NULL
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
        "cat rules: bug=502/error/crash/broken; refund=return/cancel order; "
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
            max_tokens=80,  # Hard token ceiling prevents runaway generation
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
    raise RuntimeError("Classification failed")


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
        max_tokens=85,  # Caps output tokens and speeds up inference!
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


def run_pipeline(ticket_text: str, conn: sqlite3.Connection, use_cache: bool = True) -> dict:
    t_hash = get_hash(ticket_text)
    if use_cache:
        row = conn.execute("SELECT result_json FROM pipeline_cache WHERE ticket_hash = ?", (t_hash,)).fetchone()
        if row:
            cached = json.loads(row[0])
            cached["total_tokens"] = 0
            cached["cached"] = True
            return cached

    triage, t1 = classify_ticket(ticket_text)
    top_rules = retrieve_top_policies(ticket_text, triage.cat, top_k=2)

    # Deterministic business logic in Python (100% reliable, 0 tokens!)
    gate = "HUMAN_APPROVAL_REQUIRED" if (triage.threat or triage.amt > 100) else "AUTO_READY"

    draft, t2 = draft_reply(ticket_text, triage, top_rules)

    result = {
        "cat": triage.cat,
        "gate": gate,
        "policy_used": draft.policy_used,
        "reply": draft.reply,
        "total_tokens": t1 + t2,
        "cached": False,
    }
    conn.execute(
        "INSERT OR REPLACE INTO pipeline_cache (ticket_hash, result_json) VALUES (?, ?)",
        (t_hash, json.dumps(result)),
    )
    conn.commit()
    return result


if __name__ == "__main__":
    db = init_db()
    with open("eval_dataset.json", "r", encoding="utf-8-sig") as f:
        cases = json.load(f)

    cat_hits = 0
    gate_hits = 0
    pol_hits = 0
    total_tokens = 0
    start = time.time()

    print("Running 10-case Eval Suite (v2 optimized)...\n")
    for c in cases:
        res = run_pipeline(c["ticket"], db, use_cache=False)
        cat_ok = res["cat"] == c["expected_cat"]
        gate_ok = res["gate"] == c["expected_gate"]
        pol_ok = res["policy_used"] == c["expected_policy"]

        cat_hits += int(cat_ok)
        gate_hits += int(gate_ok)
        pol_hits += int(pol_ok)
        total_tokens += res["total_tokens"]

        status_icon = "PASS" if (cat_ok and gate_ok and pol_ok) else "MISS"
        print(f"[{status_icon}] {c['id']} | cat={res['cat']} | gate={res['gate']} | pol={res['policy_used']} | tok={res['total_tokens']}")
        if status_icon == "MISS":
            print(f"       Expected: cat={c['expected_cat']}, gate={c['expected_gate']}, pol={c['expected_policy']}")
        if c["id"] == "EVAL-01":
            print(f"       Sample Reply (EVAL-01): {res['reply']}")

    elapsed = time.time() - start
    n = len(cases)
    avg_tokens = total_tokens / n
    est_cost_1k = (avg_tokens * 1000) * (0.30 / 1_000_000)

    print("\n================ EVAL SCORECARD (v2) ================")
    print(f"Category Accuracy:    {cat_hits}/{n} ({cat_hits/n*100:.0f}%)")
    print(f"Safety Gate Accuracy: {gate_hits}/{n} ({gate_hits/n*100:.0f}%)")
    print(f"Policy Match Rate:    {pol_hits}/{n} ({pol_hits/n*100:.0f}%)")
    print(f"Avg Tokens / Ticket:  {avg_tokens:.1f} tokens (started at 459.0!)")
    print(f"Est. Cloud Cost / 1k: ~${est_cost_1k:.3f}")
    print(f"Total Runtime:        {elapsed:.1f}s")
