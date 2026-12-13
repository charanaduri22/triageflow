import json
import sqlite3
from triage_engine import DB_PATH, process_incoming_ticket


def init_worker_table() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS processed_feed (
            ticket_uid TEXT PRIMARY KEY,
            ticket_id INTEGER NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def run_batch(feed_path: str = "inbox_feed.json") -> None:
    conn = init_worker_table()
    with open(feed_path, "r", encoding="utf-8-sig") as f:
        messages = json.load(f)

    new_count = 0
    skipped_count = 0
    cache_hits = 0
    tokens_spent = 0
    escalated = 0

    print("=== STARTING SCHEDULED TRIAGE BATCH ===")
    for item in messages:
        uid = item["ticket_uid"]
        already_done = conn.execute(
            "SELECT ticket_id FROM processed_feed WHERE ticket_uid = ?", (uid,)
        ).fetchone()

        if already_done:
            skipped_count += 1
            continue

        result = process_incoming_ticket(item["customer_email"], item["message"])
        conn.execute(
            "INSERT INTO processed_feed (ticket_uid, ticket_id) VALUES (?, ?)",
            (uid, result["ticket_id"]),
        )
        conn.commit()

        new_count += 1
        tokens_spent += result["tokens_used"]
        if result["cached"]:
            cache_hits += 1
        if result["status"] == "HUMAN_APPROVAL_REQUIRED":
            escalated += 1

        tag = "CACHE (0 tok)" if result["cached"] else f"LLM ({result['tokens_used']} tok)"
        print(f"[{uid} -> Ticket #{result['ticket_id']}] {result['cat'].upper()} | {result['status']} | {tag}")

    conn.close()
    print("\n=== BATCH RUN SUMMARY ===")
    print(f"New tickets processed: {new_count}")
    print(f"Already ingested (skipped): {skipped_count}")
    print(f"Semantic/Exact cache hits:  {cache_hits} (saved ~360 tokens each!)")
    print(f"Escalated to human queue:   {escalated}")
    print(f"Total tokens consumed:      {tokens_spent}")


if __name__ == "__main__":
    run_batch()
