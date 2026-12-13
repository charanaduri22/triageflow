import json
import streamlit as st
from batch_worker import run_batch
from triage_engine import MODEL_NAME, get_db, process_incoming_ticket

st.set_page_config(
    page_title="TriageFlow · Operations Console",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# --- CUSTOM MINIMALIST ENGINEERING CONSOLE CSS ---
st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap');

    html, body, [class*="css"] {
        font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
        color: #FAFAFA;
    }

    code, pre, .mono {
        font-family: 'JetBrains Mono', monospace !important;
    }

    /* Clean top padding & hide default Streamlit chrome */
    #MainMenu, footer, header {visibility: hidden;}
    .block-container {
        padding-top: 2.2rem;
        padding-bottom: 3rem;
        max-width: 1240px;
    }

    /* Header Bar */
    .tf-header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        padding-bottom: 1.25rem;
        border-bottom: 1px solid #1F1F23;
        margin-bottom: 1.75rem;
    }
    .tf-title {
        font-size: 1.35rem;
        font-weight: 600;
        letter-spacing: -0.02em;
        color: #FAFAFA;
        margin: 0;
    }
    .tf-subtitle {
        font-size: 0.82rem;
        color: #71717A;
        margin-top: 0.2rem;
    }
    .tf-model-badge {
        font-family: 'JetBrains Mono', monospace;
        font-size: 0.75rem;
        color: #A1A1AA;
        background: #111114;
        border: 1px solid #27272A;
        padding: 0.35rem 0.7rem;
        border-radius: 6px;
    }
    .tf-dot {
        display: inline-block;
        width: 7px;
        height: 7px;
        background-color: #10B981;
        border-radius: 50%;
        margin-right: 6px;
    }

    /* Telemetry Cards */
    .kpi-grid {
        display: grid;
        grid-template-columns: repeat(5, 1fr);
        gap: 0.85rem;
        margin-bottom: 1.75rem;
    }
    .kpi-card {
        background: #111114;
        border: 1px solid #1F1F23;
        border-radius: 8px;
        padding: 1rem 1.15rem;
    }
    .kpi-label {
        font-size: 0.72rem;
        text-transform: uppercase;
        letter-spacing: 0.06em;
        color: #71717A;
        margin-bottom: 0.45rem;
    }
    .kpi-value {
        font-family: 'JetBrains Mono', monospace;
        font-size: 1.45rem;
        font-weight: 500;
        color: #FAFAFA;
        line-height: 1.1;
    }
    .kpi-delta {
        font-family: 'JetBrains Mono', monospace;
        font-size: 0.72rem;
        color: #10B981;
        margin-top: 0.4rem;
    }
    .kpi-delta.neutral {
        color: #71717A;
    }

    /* Section Headings */
    .section-label {
        font-size: 0.75rem;
        font-weight: 600;
        text-transform: uppercase;
        letter-spacing: 0.07em;
        color: #A1A1AA;
        margin-bottom: 0.75rem;
    }

    /* Status Pills */
    .pill {
        display: inline-block;
        font-family: 'JetBrains Mono', monospace;
        font-size: 0.68rem;
        font-weight: 500;
        padding: 0.18rem 0.55rem;
        border-radius: 4px;
        letter-spacing: 0.02em;
    }
    .pill-warn {
        background: rgba(245, 158, 11, 0.12);
        color: #FBBF24;
        border: 1px solid rgba(245, 158, 11, 0.28);
    }
    .pill-ok {
        background: rgba(16, 185, 129, 0.10);
        color: #34D399;
        border: 1px solid rgba(16, 185, 129, 0.25);
    }
    .pill-muted {
        background: #18181B;
        color: #A1A1AA;
        border: 1px solid #27272A;
    }

    /* Ticket Review Card */
    .ticket-quote {
        font-size: 0.88rem;
        line-height: 1.5;
        color: #D4D4D8;
        background: #09090B;
        border-left: 2px solid #F59E0B;
        padding: 0.65rem 0.85rem;
        margin: 0.65rem 0;
        border-radius: 0 4px 4px 0;
    }

    /* Subtle Buttons */
    .stButton > button {
        border-radius: 6px;
        font-size: 0.82rem;
        font-weight: 500;
        border: 1px solid #27272A;
        background-color: #18181B;
        color: #FAFAFA;
        transition: all 0.15s ease;
    }
    .stButton > button:hover {
        border-color: #52525B;
        background-color: #27272A;
    }
    .stButton > button[kind="primary"] {
        background-color: #FAFAFA;
        color: #09090B;
        border: 1px solid #FAFAFA;
    }
    .stButton > button[kind="primary"]:hover {
        background-color: #E4E4E7;
        border-color: #E4E4E7;
    }

    /* Clean Tabs */
    .stTabs [data-baseweb="tab-list"] {
        gap: 1.5rem;
        border-bottom: 1px solid #1F1F23;
    }
    .stTabs [data-baseweb="tab"] {
        font-size: 0.85rem;
        font-weight: 500;
        color: #71717A;
        padding-bottom: 0.65rem;
    }
    .stTabs [aria-selected="true"] {
        color: #FAFAFA !important;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# --- DATA FETCH ---
conn = get_db()
rows = conn.execute("SELECT * FROM tickets ORDER BY id DESC").fetchall()

total_tickets = len(rows)
cached_hits = sum(r["cached"] for r in rows)
total_tokens = sum(r["tokens_used"] for r in rows)
flagged_rows = [r for r in rows if r["status"] == "HUMAN_APPROVAL_REQUIRED"]
pending_count = len(flagged_rows)

tokens_saved = (cached_hits * 360) + (pending_count * 200)
est_cost = total_tokens * (0.30 / 1_000_000)
est_saved_usd = tokens_saved * (0.30 / 1_000_000)
cache_rate = f"{(cached_hits / total_tickets * 100):.1f}%" if total_tickets else "0.0%"

# --- TOP CONSOLE BAR ---
st.markdown(
    f"""
    <div class="tf-header">
        <div>
            <div class="tf-title">TriageFlow</div>
            <div class="tf-subtitle">Token-efficient autonomous support triage · Pydantic · Top-2 RAG · SHA-256 Cache</div>
        </div>
        <div class="tf-model-badge"><span class="tf-dot"></span>{MODEL_NAME}</div>
    </div>
    """,
    unsafe_allow_html=True,
)

# --- KPI TELEMETRY STRIP ---
st.markdown(
    f"""
    <div class="kpi-grid">
        <div class="kpi-card">
            <div class="kpi-label">Processed</div>
            <div class="kpi-value">{total_tickets}</div>
            <div class="kpi-delta neutral">All-time tickets</div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label">Cache Hit Rate</div>
            <div class="kpi-value">{cache_rate}</div>
            <div class="kpi-delta">{cached_hits} zero-token hits</div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label">Review Queue</div>
            <div class="kpi-value">{pending_count}</div>
            <div class="kpi-delta neutral">Flagged by guardrail</div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label">Tokens Consumed</div>
            <div class="kpi-value">{total_tokens:,}</div>
            <div class="kpi-delta">-{tokens_saved:,} saved</div>
        </div>
        <div class="kpi-card">
            <div class="kpi-label">Est. Cloud Spend</div>
            <div class="kpi-value">${est_cost:.5f}</div>
            <div class="kpi-delta">-${est_saved_usd:.5f} avoided</div>
        </div>
    </div>
    """,
    unsafe_allow_html=True,
)

# --- MAIN WORKSPACE TABS ---
tab_triage, tab_queue, tab_audit = st.tabs(
    [
        "Live Triage",
        f"Approval Queue ({pending_count})",
        "Audit Log & Rules",
    ]
)

# TAB 1: LIVE TRIAGE & BATCH EXECUTION
with tab_triage:
    col_in, col_out = st.columns([1.05, 0.95], gap="large")

    with col_in:
        st.markdown('<div class="section-label">Ingest Simulator</div>', unsafe_allow_html=True)
        preset = st.selectbox(
            "Scenario preset",
            [
                "Custom payload",
                "High-risk refund · Order #KB-992 is 10 days late. Refund my $180 now or I will file a chargeback!",
                "Standard bug · The analytics export spins forever and throws a 502 error.",
                "Duplicate charge · I was double charged $29 on my card today, TX-881.",
                "Cache hit test · Hi, my order #TR-551 has been stuck in transit for 11 days. Please cancel and refund $65.",
            ],
            label_visibility="collapsed",
        )

        default_msg = "" if preset == "Custom payload" else preset.split(" · ", 1)[1]
        email_input = st.text_input("Sender", value="customer@example.com")
        msg_input = st.text_area("Payload", value=default_msg, height=120, placeholder="Paste customer message...")

        b_run, b_batch = st.columns(2)
        with b_run:
            run_clicked = st.button("Execute Triage", type="primary", use_container_width=True)
        with b_batch:
            batch_clicked = st.button("Run Inbox Batch", use_container_width=True)

        if batch_clicked:
            with st.spinner("Ingesting inbox_feed.json..."):
                run_batch("inbox_feed.json")
            st.rerun()

    with col_out:
        st.markdown('<div class="section-label">Pipeline Trace</div>', unsafe_allow_html=True)
        if run_clicked:
            if not msg_input.strip():
                st.warning("Provide a ticket message before running.")
            else:
                with st.spinner("Running extraction and policy lookup..."):
                    res = process_incoming_ticket(email_input, msg_input)
                st.session_state["last_trace"] = res
                st.rerun()

        trace = st.session_state.get("last_trace")
        if trace:
            pill_cls = "pill-warn" if trace["status"] == "HUMAN_APPROVAL_REQUIRED" else "pill-ok"
            source_lbl = "CACHE HIT · 0 TOKENS" if trace["cached"] else f"LLM · {trace['tokens_used']} TOKENS"
            st.markdown(
                f"""
                <div style="background:#111114; border:1px solid #1F1F23; border-radius:8px; padding:1.1rem;">
                    <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:0.85rem;">
                        <span class="pill {pill_cls}">{trace['status']}</span>
                        <span class="pill pill-muted">{source_lbl}</span>
                    </div>
                    <div style="font-size:0.78rem; color:#71717A; margin-bottom:0.25rem;">DRAFTED RESPONSE ({trace['policy_used']})</div>
                    <div style="font-size:0.9rem; color:#E4E4E7; line-height:1.5; margin-bottom:0.9rem;">{trace['reply']}</div>
                </div>
                """,
                unsafe_allow_html=True,
            )
            with st.expander("Structured Pydantic Output", expanded=True):
                st.json(
                    {
                        "ticket_id": trace["ticket_id"],
                        "category": trace["cat"],
                        "urgency": trace["urg"],
                        "order_id": trace["oid"],
                        "amount_usd": trace["amt"],
                        "threat_detected": trace["threat"],
                        "policy_matched": trace["policy_used"],
                    }
                )
        else:
            st.markdown(
                """
                <div style="background:#111114; border:1px dashed #27272A; border-radius:8px; padding:2.4rem 1.5rem; text-align:center; color:#71717A; font-size:0.85rem;">
                    Execute a ticket on the left to inspect token telemetry, schema extraction, and guardrail routing.
                </div>
                """,
                unsafe_allow_html=True,
            )

# TAB 2: HUMAN-IN-THE-LOOP APPROVAL QUEUE
with tab_queue:
    if not flagged_rows:
        st.markdown(
            """
            <div style="background:#111114; border:1px solid #1F1F23; border-radius:8px; padding:2rem; text-align:center; color:#71717A; font-size:0.85rem;">
                Queue clear. No high-risk tickets awaiting manual sign-off.
            </div>
            """,
            unsafe_allow_html=True,
        )
    else:
        for r in flagged_rows:
            with st.container(border=True):
                st.markdown(
                    f"""
                    <div style="display:flex; justify-content:space-between; align-items:center;">
                        <div>
                            <span class="mono" style="font-weight:600; color:#FAFAFA;">#{r['id']}</span>
                            <span style="color:#71717A; margin:0 0.4rem;">·</span>
                            <span class="pill pill-muted">{r['cat'].upper()}</span>
                            <span style="color:#71717A; margin:0 0.4rem;">·</span>
                            <span class="mono" style="font-size:0.82rem; color:#FBBF24;">${r['amt']:.2f}</span>
                        </div>
                        <span class="mono" style="font-size:0.75rem; color:#71717A;">{r['customer_email']}</span>
                    </div>
                    <div class="ticket-quote">{r['raw_text']}</div>
                    """,
                    unsafe_allow_html=True,
                )
                edited_reply = st.text_input(
                    "Outbound response",
                    value=r["draft_reply"],
                    key=f"reply_{r['id']}",
                )
                c_app, c_rej, _ = st.columns([1, 1, 3])
                with c_app:
                    if st.button("Approve & Dispatch", key=f"app_{r['id']}", type="primary", use_container_width=True):
                        conn.execute(
                            "UPDATE tickets SET status = 'APPROVED_BY_HUMAN', draft_reply = ? WHERE id = ?",
                            (edited_reply, r["id"]),
                        )
                        conn.commit()
                        st.rerun()
                with c_rej:
                    if st.button("Reject", key=f"rej_{r['id']}", use_container_width=True):
                        conn.execute(
                            "UPDATE tickets SET status = 'REJECTED_BY_HUMAN' WHERE id = ?",
                            (r["id"],),
                        )
                        conn.commit()
                        st.rerun()

# TAB 3: AUDIT LOG & RETRIEVAL RULES
with tab_audit:
    st.markdown('<div class="section-label">Execution Ledger</div>', unsafe_allow_html=True)
    if rows:
        table_data = [
            {
                "ID": r["id"],
                "Status": r["status"],
                "Category": r["cat"],
                "Amount": f"${r['amt']:.2f}",
                "Policy": r["policy_used"],
                "Tokens": r["tokens_used"],
                "Cache": "HIT" if r["cached"] else "MISS",
                "Response": r["draft_reply"],
            }
            for r in rows
        ]
        st.dataframe(table_data, use_container_width=True, hide_index=True)

    st.markdown('<div class="section-label" style="margin-top:1.5rem;">Active Policy Store (policies.json)</div>', unsafe_allow_html=True)
    with open("policies.json", "r", encoding="utf-8-sig") as f:
        st.json(json.load(f))

conn.close()
