import hashlib
import sqlite3
from typing import Literal, Optional
from openai import OpenAI
from pydantic import BaseModel, Field, ValidationError

# 1. Connect to local Ollama
client = OpenAI(base_url="http://localhost:11434/v1", api_key="ollama")
MODEL_NAME = "qwen2.5-coder:3b"
DB_PATH = "triage_cache.db"


# 2. Define the strict output contract using Pydantic
class TicketTriage(BaseModel):
    cat: Literal["refund", "bug", "billing", "other"]
    urg: Literal["low", "med", "high"]
    oid: Optional[str] = None
    amt: float = Field(ge=0)  # Must be a number >= 0 (rejects "$145" strings!)
    risk: bool


# 3. Set up SQLite cache (built into Python, zero extra setup)
def init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS cache (
            ticket_hash TEXT PRIMARY KEY,
            result_json TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def get_ticket_hash(text: str) -> str:
    # Normalize spaces/casing so minor whitespace differences still hit the cache
    normalized = " ".join(text.lower().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


# 4. Triage function with Cache + Schema Validation + Auto-Retry
def triage_ticket(ticket_text: str, conn: sqlite3.Connection, max_retries: int = 2) -> dict:
    t_hash = get_ticket_hash(ticket_text)

    # Check cache first -> 0 tokens used on hit!
    row = conn.execute("SELECT result_json FROM cache WHERE ticket_hash = ?", (t_hash,)).fetchone()
    if row:
        validated = TicketTriage.model_validate_json(row[0])
        return {
            "data": validated.model_dump(),
            "source": "CACHE HIT",
            "in_tokens": 0,
            "out_tokens": 0,
        }

    system_prompt = (
        "Extract ticket data as compact JSON only. "
        "Keys: cat (refund|bug|billing|other), urg (low|med|high), "
        "oid (string or null), amt (number >= 0), risk (bool: true if refund>100 or legal/chargeback threat)."
    )

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": ticket_text.strip()},
    ]

    total_in = 0
    total_out = 0

    for attempt in range(max_retries + 1):
        response = client.chat.completions.create(
            model=MODEL_NAME,
            temperature=0,
            response_format={"type": "json_object"},
            messages=messages,
        )
        raw_output = response.choices[0].message.content
        total_in += response.usage.prompt_tokens
        total_out += response.usage.completion_tokens

        try:
            # Pydantic validates types, allowed categories, and numeric bounds
            validated = TicketTriage.model_validate_json(raw_output)
            clean_json = validated.model_dump_json()

            # Save valid result to SQLite cache for future runs
            conn.execute(
                "INSERT OR REPLACE INTO cache (ticket_hash, result_json) VALUES (?, ?)",
                (t_hash, clean_json),
            )
            conn.commit()

            return {
                "data": validated.model_dump(),
                "source": f"LLM (attempt {attempt + 1})",
                "in_tokens": total_in,
                "out_tokens": total_out,
            }
        except ValidationError as err:
            # Feed the exact validation mistake back to the model so it self-corrects
            messages.append({"role": "assistant", "content": raw_output})
            messages.append(
                {
                    "role": "user",
                    "content": f"Invalid JSON schema: {err.errors()[0]['msg']}. Fix and return valid JSON only.",
                }
            )

    raise RuntimeError("Model failed schema validation after retries.")


# 5. Test with a new ticket, a repeat ticket, and a second distinct ticket
if __name__ == "__main__":
    db = init_db()

    sample_tickets = [
        "Hi team, Order #KB-8841 is 9 days late. Refund my $145 now or I'm filing a chargeback! - Rahul",
        "Hi team, Order #KB-8841 is 9 days late. Refund my $145 now or I'm filing a chargeback! - Rahul",  # Duplicate!
        "Hey, the export button on my dashboard spins forever and throws error 502. No rush.",
    ]

    for idx, text in enumerate(sample_tickets, start=1):
        res = triage_ticket(text, db)
        print(f"\n[Ticket {idx}] Source: {res['source']} | Tokens: {res['in_tokens']} in, {res['out_tokens']} out")
        print("Result:", res["data"])