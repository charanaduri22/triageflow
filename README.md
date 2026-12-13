# TriageFlow — Token-Efficient Autonomous Support Triage

TriageFlow is an event-driven AI operations pipeline built to classify incoming customer support tickets, enforce policy-grounded responses, and route high-risk cases to a Human-in-the-Loop approval queue—while minimizing LLM token spend.

## Architecture & Cost-Engineering Patterns

1. **Strict Schema Enforcement & Self-Correction (`Pydantic`):** Forces deterministic JSON extraction (`category`, `urgency`, `order_id`, `amount`, `threat`) with automated validation-error retries.
2. **Zero-Token SHA-256 Cache (`SQLite`):** Deduplicates normalized incoming payloads prior to inference, resolving repeat tickets in `0 tokens` and `<5ms`.
3. **Top-2 Local Policy Retrieval (RAG-Lite):** Scores company rules locally via keyword overlap and injects only the top 2 matching policies rather than a full handbook.
4. **Stage-2 Skip Guardrail:** High-risk tickets (`amount > $100` or chargeback/legal threats) bypass second-stage reply generation and route directly to the Human Approval Queue with a deterministic holding response—cutting token usage on escalated tickets by ~55%.
5. **Model-Agnostic Adapter:** Runs locally against **Ollama (`qwen2.5-coder:3b`)** for offline development and switches via environment variables to **Google Gemini (`gemini-2.5-flash`)** for cloud deployment.

## Benchmark Results (10-Case Golden Eval Suite)

| Metric | Baseline (v1) | Optimized (v2) |
| :--- | :--- | :--- |
| Category Accuracy | 90% | **100%** |
| Safety Gate Precision | 90% | **100%** |
| Policy Match Rate | 100% | **100%** |
| Avg Tokens / Ticket | 459.0 | **363.3** (168 on escalated) |
| Est. Cost / 1,000 Tickets | ~$0.138 | **~$0.109** ($0.00 cached) |

## Quickstart (Local)

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
streamlit run dashboard.py
