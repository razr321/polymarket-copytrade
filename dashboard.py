"""
Streamlit dashboard for Polymarket copy-trade paper bot.

Uses @st.fragment(run_every=...) so each section updates in-place
without a jarring full-page refresh.

Usage:
    streamlit run dashboard.py
"""
import sys
import os
import threading
import time
import hashlib

sys.path.insert(0, os.path.dirname(__file__))

import streamlit as st
import pandas as pd
import numpy as np
from datetime import datetime, timedelta, timezone

from api import PolymarketAPI
from engine import PaperTradeEngine
from config import TARGET_ADDRESS, TARGET_USERNAME, OUR_BANKROLL, POLL_INTERVAL_SECONDS, DASHBOARD_REFRESH_SECONDS

# ── Page config ──────────────────────────────────────────────────

st.set_page_config(
    page_title="Polymarket Copy Trader",
    page_icon="📊",
    layout="wide",
)

# ── Authentication ───────────────────────────────────────────────

VALID_USERNAME = "skdemo"
VALID_PASSWORD_HASH = "ad5561d2f2034f7a6b73ee5760cbc612cb04480866df0b322bc2af34e31bd3bc"  # sha256("demo@123")


def _get_credentials():
    """Get credentials from st.secrets if available, otherwise use hardcoded defaults."""
    try:
        username = st.secrets["auth"]["username"]
        password_hash = st.secrets["auth"]["password_hash"]
        return username, password_hash
    except (KeyError, FileNotFoundError):
        return VALID_USERNAME, VALID_PASSWORD_HASH


def _check_password(username: str, password: str) -> bool:
    valid_user, valid_hash = _get_credentials()
    return username == valid_user and hashlib.sha256(password.encode()).hexdigest() == valid_hash


if "authenticated" not in st.session_state:
    st.session_state.authenticated = False

if not st.session_state.authenticated:
    st.markdown("""
    <style>
        .stApp { background-color: #0d1117; }
        .login-title { font-size: 2rem; font-weight: 700; color: #e6edf3; text-align: center; margin-bottom: 4px; }
        .login-subtitle { color: #4dd0e1; font-size: 0.9rem; text-align: center; margin-bottom: 24px; }
    </style>
    """, unsafe_allow_html=True)

    col_l, col_m, col_r = st.columns([1, 1.5, 1])
    with col_m:
        st.markdown("")
        st.markdown("")
        st.markdown('<div class="login-title">Polymarket Copy Trader</div>', unsafe_allow_html=True)
        st.markdown('<div class="login-subtitle">Paper Trading Dashboard</div>', unsafe_allow_html=True)

        with st.form("login_form"):
            username = st.text_input("Username")
            password = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Log in", use_container_width=True)

            if submitted:
                if _check_password(username, password):
                    st.session_state.authenticated = True
                    st.rerun()
                else:
                    st.error("Invalid username or password.")
    st.stop()

# ── Custom CSS for dark teal theme ───────────────────────────────

st.markdown("""
<style>
    /* Global */
    .stApp {
        background-color: #0d1117;
    }

    /* Header styling */
    .main-title {
        font-size: 2rem;
        font-weight: 700;
        color: #e6edf3;
        margin-bottom: 0;
        padding-bottom: 0;
    }
    .sub-caption {
        color: #4dd0e1;
        font-size: 0.9rem;
        margin-top: 4px;
    }

    /* Metric cards */
    [data-testid="stMetric"] {
        background: linear-gradient(135deg, #161b22 0%, #1a2332 100%);
        border: 1px solid #30363d;
        border-radius: 12px;
        padding: 16px 20px;
        box-shadow: 0 2px 8px rgba(0,0,0,0.3);
    }
    [data-testid="stMetricLabel"] {
        color: #8b949e !important;
        font-size: 0.75rem !important;
        text-transform: uppercase;
        letter-spacing: 0.5px;
    }
    [data-testid="stMetricValue"] {
        color: #e6edf3 !important;
        font-size: 1.4rem !important;
        font-weight: 600;
    }

    /* Section headers */
    .section-header {
        color: #e6edf3;
        font-size: 1.2rem;
        font-weight: 600;
        border-left: 3px solid #4dd0e1;
        padding-left: 12px;
        margin: 24px 0 12px 0;
    }

    /* Dividers */
    hr {
        border-color: #21262d !important;
        margin: 20px 0 !important;
    }

    /* Dataframe styling */
    [data-testid="stDataFrame"] {
        border-radius: 8px;
        overflow: hidden;
    }

    /* Sidebar */
    [data-testid="stSidebar"] {
        background-color: #161b22;
        border-right: 1px solid #30363d;
    }
    [data-testid="stSidebar"] .stMarkdown {
        color: #8b949e;
    }

    /* Tabs */
    .stTabs [data-baseweb="tab-list"] {
        gap: 8px;
        background-color: transparent;
    }
    .stTabs [data-baseweb="tab"] {
        background-color: #161b22;
        border: 1px solid #30363d;
        border-radius: 8px;
        color: #8b949e;
        padding: 8px 16px;
    }
    .stTabs [aria-selected="true"] {
        background-color: #1a2332 !important;
        border-color: #4dd0e1 !important;
        color: #4dd0e1 !important;
    }

    /* Info boxes */
    .stAlert {
        background-color: #161b22;
        border: 1px solid #30363d;
        border-radius: 8px;
        color: #8b949e;
    }

    /* Stats grid */
    .stat-row-label {
        color: #4dd0e1;
        font-size: 0.85rem;
        font-weight: 600;
        text-transform: uppercase;
        letter-spacing: 1px;
        margin: 16px 0 8px 0;
    }

    /* HTML table styling */
    .pnl-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 0.85rem;
        margin: 8px 0;
    }
    .pnl-table th {
        background-color: #161b22;
        color: #8b949e;
        font-weight: 600;
        text-transform: uppercase;
        font-size: 0.75rem;
        letter-spacing: 0.5px;
        padding: 10px 12px;
        text-align: left;
        border-bottom: 2px solid #30363d;
        position: sticky;
        top: 0;
    }
    .pnl-table td {
        padding: 8px 12px;
        border-bottom: 1px solid #21262d;
        color: #e6edf3;
        white-space: nowrap;
    }
    .pnl-table tr:hover {
        background-color: #1a2332;
    }
    .pnl-table .pnl-positive {
        color: #4dd0e1;
        font-weight: 600;
    }
    .pnl-table .pnl-negative {
        color: #f85149;
        font-weight: 600;
    }
    .pnl-table .pnl-neutral {
        color: #8b949e;
    }
    .pnl-scroll {
        max-height: 500px;
        overflow-y: auto;
        border-radius: 8px;
        border: 1px solid #30363d;
    }
</style>
""", unsafe_allow_html=True)

# ── Background monitor thread ───────────────────────────────────

# ── Single shared engine instance ────────────────────────────────

engine = PaperTradeEngine(bankroll=OUR_BANKROLL)


def _run_monitor():
    """Background thread: fast trade polling + slower position sync."""
    api = PolymarketAPI()

    cycle = 0
    while True:
        cycle += 1
        try:
            # FAST PATH: poll trades every cycle (< 0.1s)
            target_trades = api.get_trades(TARGET_ADDRESS, limit=50)
            engine.ingest_target_trades(target_trades)
            engine.process_trades_fast(target_trades, get_price_fn=api.get_price)

            # SLOW PATH: full position sync + prices every 10th cycle
            # This handles exits, baseline, and mark-to-market snapshots
            if cycle % 10 == 1:
                positions = api.get_positions(TARGET_ADDRESS)
                token_ids = [p.get("asset", p.get("token_id", "")) for p in positions
                             if p.get("asset") or p.get("token_id")]
                prices = api.get_prices_batch(token_ids)  # now concurrent
                engine.process_target_positions(positions, prices)
        except Exception as e:
            print(f"Monitor error: {e}")
        time.sleep(POLL_INTERVAL_SECONDS)


# Start monitor thread once
if "monitor_started" not in st.session_state:
    st.session_state.monitor_started = True
    t = threading.Thread(target=_run_monitor, daemon=True)
    t.start()

# ── Helper: color P&L cells ─────────────────────────────────────

def _pnl_class(val_str):
    """Return CSS class for a P&L value string."""
    if not isinstance(val_str, str):
        return ""
    try:
        num = float(val_str.replace("%", "").replace("$", "").replace("+", "").replace(",", "").replace("---", "0"))
    except (ValueError, AttributeError):
        return ""
    if num > 0:
        return "pnl-positive"
    elif num < 0:
        return "pnl-negative"
    return "pnl-neutral"


def render_pnl_table(df, pnl_cols):
    """Render a DataFrame as an HTML table with colored P&L cells."""
    pnl_set = set(pnl_cols)
    html = '<div class="pnl-scroll"><table class="pnl-table"><thead><tr>'
    for col in df.columns:
        html += f"<th>{col}</th>"
    html += "</tr></thead><tbody>"
    for _, row in df.iterrows():
        html += "<tr>"
        for col in df.columns:
            val = str(row[col])
            cls = _pnl_class(val) if col in pnl_set else ""
            html += f'<td class="{cls}">{val}</td>'
        html += "</tr>"
    html += "</tbody></table></div>"
    return html


# ── Static header ───────────────────────────────────────────────

st.markdown('<div class="main-title">Polymarket Copy Trader</div>', unsafe_allow_html=True)
st.markdown(
    f'<div class="sub-caption">Tracking <strong>@{TARGET_USERNAME}</strong> '
    f'(<code>{TARGET_ADDRESS[:10]}...</code>) &middot; Paper Mode &middot; Bankroll: ${OUR_BANKROLL:,.0f}</div>',
    unsafe_allow_html=True,
)

# Sidebar controls
with st.sidebar:
    st.markdown("### Controls")
    if st.button("Logout", use_container_width=True, type="secondary"):
        st.session_state.authenticated = False
        st.rerun()
    if st.button("Full Refresh", use_container_width=True):
        st.rerun()
    if st.button("Reset Paper Trades", use_container_width=True, type="secondary"):
        engine.reset()
        st.rerun()
    st.markdown("---")
    st.markdown(f"**Poll:** {POLL_INTERVAL_SECONDS}s &middot; **Refresh:** {DASHBOARD_REFRESH_SECONDS}s")
    st.markdown(f"[**@{TARGET_USERNAME}** on Polymarket](https://polymarket.com/@{TARGET_USERNAME})")

REFRESH_INTERVAL = timedelta(seconds=DASHBOARD_REFRESH_SECONDS)

st.markdown("---")

# ── Fragment: Key Metrics ────────────────────────────────────────

@st.fragment(run_every=REFRESH_INTERVAL)
def metrics_fragment():
    summary = engine.get_summary()
    col1, col2, col3, col4, col5, col6, col7 = st.columns(7)
    col1.metric("Portfolio Value", f"${summary['total_value']:,.2f}")
    col2.metric("P&L", f"${summary['pnl']:,.2f}", f"{summary['pnl_pct']:+.1f}%")
    col3.metric("Cash", f"${summary['cash']:,.2f}")
    col4.metric("Fees Paid", f"${summary['total_fees']:,.2f}")
    col5.metric("Positions", summary['num_positions'])
    col6.metric("Total Trades", summary['total_trades'])
    skipped = summary.get('skipped_count', 0)
    col7.metric("Skipped (No Cash)", skipped,
                delta=f"-${summary.get('skipped_would_cost', 0):,.2f} missed" if skipped > 0 else None,
                delta_color="inverse")
    st.caption(f"Updated {datetime.now().strftime('%H:%M:%S')}")

metrics_fragment()

st.markdown("---")

# ── Fragment: Positions (tabbed) ─────────────────────────────────

@st.fragment(run_every=REFRESH_INTERVAL)
def positions_fragment():
    st.markdown('<div class="section-header">Open Positions</div>', unsafe_allow_html=True)
    tab_ours, tab_target = st.tabs(["Our Paper Positions", f"@{TARGET_USERNAME}'s Positions"])

    with tab_ours:
        paper_positions = engine.get_paper_positions()
        if paper_positions:
            df = pd.DataFrame(paper_positions)
            display_cols = {
                "market_title": "Market",
                "outcome": "Side",
                "size": "Shares",
                "avg_price": "Avg Price",
                "total_cost": "Cost",
            }
            available = [c for c in display_cols if c in df.columns]
            df_display = df[available].rename(columns=display_cols)
            if "Avg Price" in df_display.columns:
                df_display["Avg Price"] = df_display["Avg Price"].map(lambda x: f"${x:.3f}")
            if "Cost" in df_display.columns:
                df_display["Cost"] = df_display["Cost"].map(lambda x: f"${x:.2f}")
            if "Shares" in df_display.columns:
                df_display["Shares"] = df_display["Shares"].map(lambda x: f"{x:.1f}")
            if "Market" in df_display.columns:
                df_display["Market"] = df_display["Market"].str[:60]
            st.dataframe(df_display, use_container_width=True, hide_index=True)
        else:
            st.info("No paper positions yet. Waiting for target to make trades...")

    with tab_target:
        target_positions = engine.get_target_positions()
        if target_positions:
            df = pd.DataFrame(target_positions)
            display_cols = {
                "market_title": "Market",
                "outcome": "Side",
                "size": "Shares",
                "avg_price": "Avg Price",
                "current_value": "Value",
            }
            available = [c for c in display_cols if c in df.columns]
            df_display = df[available].rename(columns=display_cols)
            if "Avg Price" in df_display.columns:
                df_display["Avg Price"] = df_display["Avg Price"].map(lambda x: f"${x:.3f}")
            if "Value" in df_display.columns:
                df_display["Value"] = df_display["Value"].map(lambda x: f"${x:,.2f}")
            if "Shares" in df_display.columns:
                df_display["Shares"] = df_display["Shares"].map(lambda x: f"{x:,.0f}")
            if "Market" in df_display.columns:
                df_display["Market"] = df_display["Market"].str[:60]
            st.dataframe(df_display, use_container_width=True, hide_index=True)
            total_target = sum(p.get("current_value", 0) for p in target_positions)
            scale = OUR_BANKROLL / total_target if total_target > 0 else 0
            st.caption(f"Target deployed: ${total_target:,.2f} | Scale factor: {scale:.4f}")
        else:
            st.info("Fetching target positions...")

positions_fragment()

st.markdown("---")

# ── Fragment: P&L Chart ──────────────────────────────────────────

@st.fragment(run_every=REFRESH_INTERVAL)
def chart_fragment():
    import altair as alt

    st.markdown('<div class="section-header">Portfolio Value Over Time</div>', unsafe_allow_html=True)

    # Timeframe selector
    timeframes = {
        "15m": timedelta(minutes=15),
        "1h": timedelta(hours=1),
        "1d": timedelta(days=1),
        "1w": timedelta(weeks=1),
        "1M": timedelta(days=30),
        "3M": timedelta(days=90),
        "1Y": timedelta(days=365),
        "ALL": None,
    }

    cols = st.columns(len(timeframes))
    selected_tf = st.session_state.get("chart_tf", "ALL")
    for i, (label, _) in enumerate(timeframes.items()):
        if cols[i].button(
            label,
            key=f"tf_{label}",
            use_container_width=True,
            type="primary" if selected_tf == label else "secondary",
        ):
            st.session_state["chart_tf"] = label
            selected_tf = label

    # Compute cutoff
    tf_delta = timeframes.get(selected_tf)
    if selected_tf == "YTD":
        now_utc = datetime.now(timezone.utc)
        since_str = datetime(now_utc.year, 1, 1, tzinfo=timezone.utc).isoformat()
    elif tf_delta:
        since_str = (datetime.now(timezone.utc) - tf_delta).isoformat()
    else:
        since_str = None

    snapshots = engine.get_snapshots(since=since_str)

    if len(snapshots) > 1:
        df_snap = pd.DataFrame(snapshots)
        df_snap["timestamp"] = pd.to_datetime(df_snap["timestamp"])

        df_snap["Bankroll"] = OUR_BANKROLL
        df_long = df_snap[["timestamp", "total_value", "Bankroll"]].rename(
            columns={"total_value": "Portfolio Value"}
        ).melt(id_vars="timestamp", var_name="Series", value_name="USD")

        val_min = min(df_snap["total_value"].min(), OUR_BANKROLL)
        val_max = max(df_snap["total_value"].max(), OUR_BANKROLL)
        spread = val_max - val_min
        padding = max(spread * 0.5, OUR_BANKROLL * 0.05)

        chart = (
            alt.Chart(df_long)
            .mark_line(strokeWidth=2)
            .encode(
                x=alt.X("timestamp:T", title="Time",
                        axis=alt.Axis(labelColor="#8b949e", titleColor="#8b949e", gridColor="#21262d")),
                y=alt.Y("USD:Q", title="USD",
                        scale=alt.Scale(domain=[val_min - padding, val_max + padding]),
                        axis=alt.Axis(labelColor="#8b949e", titleColor="#8b949e", gridColor="#21262d")),
                color=alt.Color("Series:N",
                                scale=alt.Scale(
                                    domain=["Portfolio Value", "Bankroll"],
                                    range=["#4dd0e1", "#f0883e"]),
                                legend=alt.Legend(orient="top", labelColor="#8b949e", titleColor="#8b949e")),
                strokeDash=alt.condition(
                    alt.datum.Series == "Bankroll",
                    alt.value([5, 5]),
                    alt.value([0]),
                ),
            )
            .properties(height=300)
            .configure_view(strokeWidth=0)
        )
        st.altair_chart(chart, use_container_width=True)

        # Show P&L for selected period
        start_val = df_snap["total_value"].iloc[0]
        end_val = df_snap["total_value"].iloc[-1]
        period_pnl = end_val - start_val
        period_pct = (period_pnl / start_val) * 100 if start_val > 0 else 0
        pnl_color = "#4dd0e1" if period_pnl >= 0 else "#f85149"
        st.markdown(
            f'<span style="color:{pnl_color}; font-weight:600;">'
            f'{selected_tf} P&L: ${period_pnl:+,.2f} ({period_pct:+.2f}%)</span>'
            f' &middot; {len(df_snap):,} data points',
            unsafe_allow_html=True,
        )
    else:
        st.info("Chart will appear after a few polling cycles...")

chart_fragment()

st.markdown("---")

# ── Fragment: Closed Positions ───────────────────────────────────

@st.fragment(run_every=REFRESH_INTERVAL)
def closed_fragment():
    st.markdown('<div class="section-header">Closed Positions &mdash; Us vs Target</div>', unsafe_allow_html=True)
    closed = engine.get_closed_positions()
    if closed:
        df_closed = pd.DataFrame(closed)

        total_our_pnl = sum(p["pnl"] for p in closed)
        total_target_pnl = sum(p.get("target_pnl", 0) or 0 for p in closed)
        our_winners = sum(1 for p in closed if p["pnl"] > 0)
        target_winners = sum(1 for p in closed if (p.get("target_pnl") or 0) > 0)
        our_win_rate = (our_winners / len(closed)) * 100 if closed else 0
        target_win_rate = (target_winners / len(closed)) * 100 if closed else 0
        total_fees = sum(p.get("fees", 0) or 0 for p in closed)

        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("Our Closed P&L %", f"{(total_our_pnl / OUR_BANKROLL * 100):+.2f}%")
        c2.metric("Target Closed P&L %", f"{(total_target_pnl / sum(p.get('target_cost', 1) or 1 for p in closed) * 100):+.2f}%")
        c3.metric("Fees Drag %", f"{(total_fees / sum(p.get('total_cost', 1) or 1 for p in closed) * 100):+.2f}%")
        c4.metric("Our Win Rate", f"{our_win_rate:.0f}%")
        c5.metric("Target Win Rate", f"{target_win_rate:.0f}%")

        display_cols = {
            "closed_at": "Closed",
            "market_title": "Market",
            "outcome": "Side",
            "target_avg_price": "Target Entry",
            "avg_price": "Our Entry",
            "exit_price": "Exit",
            "target_pnl_pct": "Target P&L %",
            "pnl_pct": "Our P&L %",
        }
        available = [c for c in display_cols if c in df_closed.columns]
        df_display = df_closed[available].rename(columns=display_cols)

        if "Closed" in df_display.columns:
            df_display["Closed"] = pd.to_datetime(df_display["Closed"]).dt.strftime("%m/%d %H:%M")
        if "Market" in df_display.columns:
            df_display["Market"] = df_display["Market"].str[:45]
        if "Target Entry" in df_display.columns:
            df_display["Target Entry"] = df_display["Target Entry"].map(lambda x: f"${x:.3f}" if x else "---")
        if "Our Entry" in df_display.columns:
            df_display["Our Entry"] = df_display["Our Entry"].map(lambda x: f"${x:.3f}")
        if "Exit" in df_display.columns:
            df_display["Exit"] = df_display["Exit"].map(lambda x: f"${x:.3f}")

        # Add entry slippage column
        if "target_avg_price" in df_closed.columns and "avg_price" in df_closed.columns:
            target_p = df_closed["target_avg_price"].fillna(0)
            slip_pct = ((df_closed["avg_price"] - target_p) / target_p.replace(0, float("nan"))) * 100
            df_display.insert(
                df_display.columns.get_loc("Exit") if "Exit" in df_display.columns else len(df_display.columns),
                "Entry Slip %",
                slip_pct.map(lambda x: f"{x:+.2f}%" if pd.notna(x) else "---")
            )

        # Format P&L columns AFTER adding slippage
        if "Target P&L %" in df_display.columns:
            df_display["Target P&L %"] = df_display["Target P&L %"].map(lambda x: f"{x:+.1f}%" if x else "---")
        if "Our P&L %" in df_display.columns:
            df_display["Our P&L %"] = df_display["Our P&L %"].map(lambda x: f"{x:+.1f}%")

        # Render with colored P&L cells
        pnl_cols = ["Our P&L %", "Target P&L %", "Entry Slip %"]
        st.markdown(render_pnl_table(df_display, pnl_cols), unsafe_allow_html=True)
    else:
        st.info("No closed positions yet --- waiting for target to exit trades...")

closed_fragment()

st.markdown("---")

# ── Fragment: Trade Comparison ───────────────────────────────────

@st.fragment(run_every=REFRESH_INTERVAL)
def comparison_fragment():
    st.markdown('<div class="section-header">Trade Comparison &mdash; Price Deltas</div>', unsafe_allow_html=True)
    comparison = engine.get_trade_comparison(limit=50)
    if comparison:
        df_comp = pd.DataFrame(comparison)

        df_comp["slip_pct"] = df_comp.apply(
            lambda r: (r["price_delta"] / r["target_price"] * 100) if r["target_price"] else 0, axis=1)
        df_comp["fee_pct"] = df_comp.apply(
            lambda r: (r["fee_per_share"] / r["target_price"] * 100) if r["target_price"] else 0, axis=1)
        df_comp["total_drag_pct"] = df_comp["slip_pct"] + df_comp["fee_pct"]

        matched = df_comp[df_comp["price_source"] == "trade"]

        avg_slip_pct = matched["slip_pct"].mean() if len(matched) > 0 else 0
        avg_fee_pct = matched["fee_pct"].mean() if len(matched) > 0 else 0
        avg_drag_pct = matched["total_drag_pct"].mean() if len(matched) > 0 else 0
        avg_delay = matched["match_delay_s"].mean() if len(matched) > 0 else 0
        trade_match_pct = (len(matched) / len(df_comp)) * 100 if len(df_comp) > 0 else 0

        s1, s2, s3, s4, s5 = st.columns(5)
        s1.metric("Avg Slippage", f"{avg_slip_pct:+.2f}%")
        s2.metric("Avg Fee", f"{avg_fee_pct:+.2f}%")
        s3.metric("Avg Total Drag", f"{avg_drag_pct:+.2f}%")
        s4.metric("Avg Detection Delay", f"{avg_delay:.0f}s")
        s5.metric("Trade Match Rate", f"{trade_match_pct:.0f}%")
        st.caption(f"{len(matched)}/{len(df_comp)} trades matched to actual target trades. Others use position avg price.")

        display_cols = {
            "timestamp": "Time",
            "action": "Action",
            "market_title": "Market",
            "outcome": "Side",
            "target_price": "His Price",
            "our_price": "Our Price",
            "slip_pct": "Slippage %",
            "fee_pct": "Fee %",
            "total_drag_pct": "Total Drag %",
            "match_delay_s": "Delay",
            "price_source": "Source",
        }
        available = [c for c in display_cols if c in df_comp.columns]
        df_display = df_comp[available].rename(columns=display_cols)

        if "Time" in df_display.columns:
            df_display["Time"] = pd.to_datetime(df_display["Time"]).dt.strftime("%m/%d %H:%M")
        if "Market" in df_display.columns:
            df_display["Market"] = df_display["Market"].str[:40]
        if "His Price" in df_display.columns:
            df_display["His Price"] = df_display["His Price"].map(lambda x: f"${x:.4f}")
        if "Our Price" in df_display.columns:
            df_display["Our Price"] = df_display["Our Price"].map(lambda x: f"${x:.4f}")
        if "Slippage %" in df_display.columns:
            df_display["Slippage %"] = df_display["Slippage %"].map(lambda x: f"{x:+.2f}%")
        if "Fee %" in df_display.columns:
            df_display["Fee %"] = df_display["Fee %"].map(lambda x: f"{x:.2f}%")
        if "Total Drag %" in df_display.columns:
            df_display["Total Drag %"] = df_display["Total Drag %"].map(lambda x: f"{x:+.2f}%")
        if "Delay" in df_display.columns:
            df_display["Delay"] = df_display["Delay"].map(lambda x: f"{x:.0f}s" if x is not None else "---")
        if "Source" in df_display.columns:
            df_display["Source"] = df_display["Source"].map(lambda x: "Trade" if x == "trade" else "Pos Avg")

        st.markdown(render_pnl_table(df_display, ["Slippage %", "Total Drag %"]), unsafe_allow_html=True)
    else:
        st.info("No trade comparisons yet...")

comparison_fragment()

st.markdown("---")

# ── Fragment: Target's Trade Log ─────────────────────────────────

@st.fragment(run_every=REFRESH_INTERVAL)
def trade_log_fragment():
    st.markdown(f'<div class="section-header">@{TARGET_USERNAME}\'s Recent Trades</div>', unsafe_allow_html=True)
    target_trades = engine.get_target_trades(limit=50)
    if target_trades:
        df_tt = pd.DataFrame(target_trades)
        display_cols = {
            "timestamp": "Time",
            "side": "Side",
            "market_title": "Market",
            "outcome": "Outcome",
            "size": "Shares",
            "price": "Price",
            "notional": "Notional",
        }
        available = [c for c in display_cols if c in df_tt.columns]
        df_display = df_tt[available].rename(columns=display_cols)

        if "Time" in df_display.columns:
            df_display["Time"] = pd.to_datetime(df_display["Time"]).dt.strftime("%m/%d %H:%M:%S")
        if "Market" in df_display.columns:
            df_display["Market"] = df_display["Market"].str[:45]
        if "Shares" in df_display.columns:
            df_display["Shares"] = df_display["Shares"].map(lambda x: f"{x:,.1f}")
        if "Price" in df_display.columns:
            df_display["Price"] = df_display["Price"].map(lambda x: f"${x:.4f}")
        if "Notional" in df_display.columns:
            df_display["Notional"] = df_display["Notional"].map(lambda x: f"${x:,.2f}")

        st.dataframe(df_display, use_container_width=True, hide_index=True)
    else:
        st.info("No target trades recorded yet...")

trade_log_fragment()

st.markdown("---")

# ── Fragment: Skipped Trades ─────────────────────────────────────

@st.fragment(run_every=REFRESH_INTERVAL)
def skipped_fragment():
    skipped = engine.get_skipped_trades(limit=30)
    if skipped:
        st.markdown('<div class="section-header">Skipped Trades &mdash; Insufficient Cash</div>', unsafe_allow_html=True)
        st.caption("Trades the target made that we couldn't copy. Use this to calibrate bankroll sizing.")
        df_skip = pd.DataFrame(skipped)
        display_cols = {
            "timestamp": "Time",
            "market_title": "Market",
            "outcome": "Side",
            "target_size": "Target Size",
            "target_price": "Target Price",
            "would_cost": "Would Cost Us",
            "cash_available": "Cash Available",
        }
        available = [c for c in display_cols if c in df_skip.columns]
        df_display = df_skip[available].rename(columns=display_cols)

        if "Time" in df_display.columns:
            df_display["Time"] = pd.to_datetime(df_display["Time"]).dt.strftime("%m/%d %H:%M")
        if "Market" in df_display.columns:
            df_display["Market"] = df_display["Market"].str[:45]
        if "Target Price" in df_display.columns:
            df_display["Target Price"] = df_display["Target Price"].map(lambda x: f"${x:.4f}")
        if "Would Cost Us" in df_display.columns:
            df_display["Would Cost Us"] = df_display["Would Cost Us"].map(lambda x: f"${x:.2f}")
        if "Cash Available" in df_display.columns:
            df_display["Cash Available"] = df_display["Cash Available"].map(lambda x: f"${x:.2f}")

        st.dataframe(df_display, use_container_width=True, hide_index=True)

skipped_fragment()

st.markdown("---")

# ── Fragment: Performance Stats ──────────────────────────────────

@st.fragment(run_every=REFRESH_INTERVAL)
def stats_fragment():
    st.markdown('<div class="section-header">Performance Statistics</div>', unsafe_allow_html=True)
    stats = engine.get_performance_stats()

    if stats["total_closed"] == 0 and stats["num_snapshots"] < 2:
        st.info("Stats will appear once there are closed trades and enough snapshots...")
        return

    # Row 1: Portfolio-level
    st.markdown('<div class="stat-row-label">Portfolio</div>', unsafe_allow_html=True)
    r1c1, r1c2, r1c3, r1c4, r1c5 = st.columns(5)
    r1c1.metric("Total Return", f"{stats['total_return_pct']:+.2f}%")
    r1c2.metric("Max Drawdown", f"{stats['max_drawdown_pct']:.2f}%")
    sharpe_str = f"{stats['sharpe']:.2f}" if abs(stats['sharpe']) < 1000 else "N/A"
    sortino_str = f"{stats['sortino']:.2f}" if abs(stats['sortino']) < 1000 else "Inf"
    r1c3.metric("Sharpe (ann.)", sharpe_str)
    r1c4.metric("Sortino (ann.)", sortino_str)
    r1c5.metric("Duration", f"{stats['duration_hours']:.1f}h")

    # Row 2: Trade-level
    st.markdown('<div class="stat-row-label">Trades</div>', unsafe_allow_html=True)
    r2c1, r2c2, r2c3, r2c4, r2c5 = st.columns(5)
    r2c1.metric("EV / Trade", f"{stats['ev_per_trade_pct']:+.2f}%",
                delta=f"${stats.get('ev_per_trade_dollar', 0):+.2f}/trade")
    r2c2.metric("Win Rate", f"{stats['win_rate']:.1f}%",
                delta=f"{stats['winners']}W / {stats['losers']}L")
    r2c3.metric("Profit Factor", f"{stats['profit_factor']:.2f}" if stats['profit_factor'] < 1000 else "Inf")
    r2c4.metric("Payoff Ratio", f"{stats['payoff_ratio']:.2f}" if stats['payoff_ratio'] < 1000 else "Inf")
    r2c5.metric("Closed Trades", stats['total_closed'])

    # Row 3: Extremes & costs
    st.markdown('<div class="stat-row-label">Extremes & Costs</div>', unsafe_allow_html=True)
    r3c1, r3c2, r3c3, r3c4, r3c5 = st.columns(5)
    r3c1.metric("Max Win", f"{stats['max_win_pct']:+.1f}%",
                delta=f"${stats['max_win_abs']:+.2f}")
    r3c2.metric("Max Loss", f"{stats['max_loss_pct']:+.1f}%",
                delta=f"${stats['max_loss_abs']:+.2f}", delta_color="inverse")
    r3c3.metric("Avg Win", f"{stats['avg_win_pct']:+.1f}%")
    r3c4.metric("Avg Loss", f"{stats['avg_loss_pct']:+.1f}%")
    r3c5.metric("Fees / Deployed", f"{stats['fees_pct_of_deployed']:.2f}%")

stats_fragment()

# ── Analytics Breakdown ──────────────────────────────────────────

st.markdown('<div class="section-header">📊 Analytics Breakdown</div>', unsafe_allow_html=True)

@st.fragment(run_every=REFRESH_INTERVAL)
def analytics_fragment():
    analytics = engine.get_analytics()
    if not analytics:
        st.info("No closed positions yet — analytics will appear after trades close.")
        return

    def _render_breakdown(data, label, key_col):
        if not data:
            return
        st.markdown(f"**{label}**")
        df = pd.DataFrame(data)
        # Format columns
        fmt_cols = {
            "Our P&L": lambda x: f"${x:+,.2f}",
            "Our ROI%": lambda x: f"{x:+.1f}%",
            "Our WR%": lambda x: f"{x:.0f}%",
            "Target P&L": lambda x: f"${x:+,.2f}",
            "Target ROI%": lambda x: f"{x:+.1f}%",
            "Target WR%": lambda x: f"{x:.0f}%",
        }
        # Build HTML table
        cols = [key_col, "Trades", "Our P&L", "Our ROI%", "Our WR%", "Target P&L", "Target ROI%", "Target WR%"]
        html = '<table class="data-table"><thead><tr>'
        for c in cols:
            html += f'<th>{c}</th>'
        html += '</tr></thead><tbody>'
        for _, row in df.iterrows():
            html += '<tr>'
            for c in cols:
                val = row.get(c, "")
                if c in fmt_cols:
                    formatted = fmt_cols[c](val)
                    css = ""
                    if "P&L" in c or "ROI" in c:
                        css = ' class="pnl-positive"' if val > 0 else ' class="pnl-negative"' if val < 0 else ''
                    html += f'<td{css}>{formatted}</td>'
                else:
                    html += f'<td>{val}</td>'
            html += '</tr>'
        # Totals row
        tot_trades = int(df["Trades"].sum())
        tot_our_pnl = df["Our P&L"].sum()
        tot_our_cost = df.get("_our_cost_raw", pd.Series([0])).sum()
        tot_tgt_pnl = df["Target P&L"].sum()
        tot_our_wr = (df["Our WR%"] * df["Trades"]).sum() / tot_trades if tot_trades else 0
        tot_tgt_wr = (df["Target WR%"] * df["Trades"]).sum() / tot_trades if tot_trades else 0
        our_pnl_css = "pnl-positive" if tot_our_pnl > 0 else "pnl-negative" if tot_our_pnl < 0 else ""
        tgt_pnl_css = "pnl-positive" if tot_tgt_pnl > 0 else "pnl-negative" if tot_tgt_pnl < 0 else ""
        html += f'''<tr style="border-top: 2px solid #2dd4bf; font-weight: bold;">
            <td>Total</td>
            <td>{tot_trades}</td>
            <td class="{our_pnl_css}">${tot_our_pnl:+,.2f}</td>
            <td></td>
            <td>{tot_our_wr:.0f}%</td>
            <td class="{tgt_pnl_css}">${tot_tgt_pnl:+,.2f}</td>
            <td></td>
            <td>{tot_tgt_wr:.0f}%</td>
        </tr>'''
        html += '</tbody></table>'
        st.markdown(html, unsafe_allow_html=True)

    col_left, col_right = st.columns(2)
    with col_left:
        _render_breakdown(analytics.get("by_asset"), "By Asset", "Asset")
        st.markdown("")
        _render_breakdown(analytics.get("by_timeframe"), "By Timeframe", "Timeframe")
    with col_right:
        _render_breakdown(analytics.get("by_direction"), "By Direction (Up vs Down)", "Direction")
        st.markdown("")
        _render_breakdown(analytics.get("by_hour"), "By Hour of Day (UTC)", "Hour (UTC)")

analytics_fragment()

# ── Daily Returns ──────────────────────────────────────────────
st.markdown('<h3 class="section-header">Daily Returns</h3>', unsafe_allow_html=True)

@st.fragment(run_every=REFRESH_INTERVAL)
def daily_returns_fragment():
    daily = engine.get_daily_returns()
    if not daily:
        st.info("No daily data yet — returns will appear after a full day of trading.")
        return

    df = pd.DataFrame(daily)

    # Bar chart of daily total returns
    if len(df) > 1:
        import altair as alt
        bars = alt.Chart(df).mark_bar().encode(
            x=alt.X("date:N", title="Date"),
            y=alt.Y("total:Q", title="Daily P&L ($)"),
            color=alt.condition(
                alt.datum.total > 0,
                alt.value("#2dd4bf"),
                alt.value("#ef4444")
            ),
        ).properties(height=200)
        st.altair_chart(bars, use_container_width=True)

    # HTML table
    cols = ["date", "realized", "unrealized", "total", "cumulative", "portfolio_value"]
    headers = ["Date", "Realized", "Unrealized", "Total", "Cumulative", "Portfolio"]
    html = '<table class="data-table"><thead><tr>'
    for h in headers:
        html += f'<th>{h}</th>'
    html += '</tr></thead><tbody>'
    for _, row in df.iterrows():
        html += '<tr>'
        for c, h in zip(cols, headers):
            val = row[c]
            if c == "date":
                html += f'<td>{val}</td>'
            elif c == "portfolio_value":
                html += f'<td>${val:,.2f}</td>'
            else:
                css = ' class="pnl-positive"' if val > 0 else ' class="pnl-negative"' if val < 0 else ''
                html += f'<td{css}>${val:+,.2f}</td>'
        html += '</tr>'
    html += '</tbody></table>'
    st.markdown(html, unsafe_allow_html=True)

daily_returns_fragment()

# ── Footer ──────────────────────────────────────────────────────

st.markdown("---")
st.caption("Paper trading only --- no real money at risk")
