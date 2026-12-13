from typing import Optional
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from triage_engine import get_db, process_incoming_ticket

app = FastAPI(
    title="TriageFlow AI Automation API",
    description="Token-efficient AI support triage with RAG-lite, SQLite caching, and Human-in-the-Loop guardrails.",
    version="1.0.0",
)


class IncomingTicket(BaseModel):
    customer_email: str = Field(..., examples=["rahul@example.com"])
    message: str = Field(..., min_length=5, examples=["Order #KB-8841 is 9 days late. Refund my $145 now!"])


class ApprovalAction(BaseModel):
    approved: bool
    final_reply: Optional[str] = None


@app.get("/")
def health_check():
    return {"status": "online", "service": "TriageFlow Automation Server"}


@app.post("/webhook/ticket")
def ingest_ticket(payload: IncomingTicket):
    return process_incoming_ticket(payload.customer_email, payload.message)


@app.get("/tickets")
def list_tickets(status: Optional[str] = None):
    conn = get_db()
    if status:
        rows = conn.execute("SELECT * FROM tickets WHERE status = ? ORDER BY id DESC", (status,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM tickets ORDER BY id DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.post("/tickets/{ticket_id}/approve")
def review_ticket(ticket_id: int, action: ApprovalAction):
    conn = get_db()
    row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Ticket not found")

    new_status = "APPROVED_BY_HUMAN" if action.approved else "REJECTED_BY_HUMAN"
    updated_reply = action.final_reply if action.final_reply else row["draft_reply"]

    conn.execute(
        "UPDATE tickets SET status = ?, draft_reply = ? WHERE id = ?",
        (new_status, updated_reply, ticket_id),
    )
    conn.commit()
    conn.close()
    return {"ticket_id": ticket_id, "status": new_status, "final_reply": updated_reply}


@app.get("/metrics")
def get_metrics():
    conn = get_db()
    rows = conn.execute("SELECT tokens_used, cached, status FROM tickets").fetchall()
    conn.close()

    total = len(rows)
    if total == 0:
        return {"total_tickets": 0, "cache_hit_rate": "0%", "total_tokens": 0, "est_cloud_cost_usd": 0.0}

    cached_count = sum(r["cached"] for r in rows)
    total_tokens = sum(r["tokens_used"] for r in rows)
    flagged_count = sum(1 for r in rows if r["status"] == "HUMAN_APPROVAL_REQUIRED")
    est_cost = total_tokens * (0.30 / 1_000_000)

    return {
        "total_tickets": total,
        "cache_hits": cached_count,
        "cache_hit_rate": f"{(cached_count / total) * 100:.1f}%",
        "pending_human_approvals": flagged_count,
        "total_tokens_used": total_tokens,
        "est_cloud_cost_usd": round(est_cost, 6),
    }
