"""AI Day Trader dashboard. PAPER TRADING ONLY.

Run:  python -m streamlit run app.py
Nothing here can place a real order. The dashboard does not call any AI model;
the eight roles run as deterministic Python. Claude Code subagents are a
separate, manual workflow (see CLAUDE.md).
"""

from __future__ import annotations

from dataclasses import replace

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from daytrader.agents import backtester, reviewer
from daytrader.config import ConfigError, StrategyParams, load_app, load_risk, load_strategy
from daytrader.indicators import add_indicators
from daytrader.loader import load_dir
from daytrader.paper import PaperSession
from daytrader.schemas import DataOrigin
from daytrader.store import Store

INK, CREAM, PAPER, ORANGE, BLUE, MUTED, LINE = ("#141414", "#F6F0E1", "#FBF7EE", "#E8590C", "#1F66B0",
                                                "#6B6253", "#E3D9C3")

st.set_page_config(page_title="AI Day Trader (paper only)", page_icon="📈", layout="wide")
st.markdown(f"""
<style>
  .stApp {{ background: {CREAM}; color: {INK}; }}
  section[data-testid="stSidebar"] {{ background: {INK}; }}
  section[data-testid="stSidebar"] * {{ color: {CREAM}; }}
  section[data-testid="stSidebar"] .stButton>button {{ background:transparent; border:1.5px solid {CREAM}; }}
  section[data-testid="stSidebar"] .stButton>button p {{ color:{CREAM}; }}
  section[data-testid="stSidebar"] .stButton>button[kind="primary"] {{ background:{ORANGE}; border-color:{ORANGE}; }}
  section[data-testid="stSidebar"] input {{ color:{INK}; }}
  header[data-testid="stHeader"] {{ background:{CREAM}; }}
  h1, h2, h3 {{ color: {INK}; letter-spacing: -0.01em; }}
  .brand {{ font-size: 2.4rem; font-weight: 900; margin: 0; line-height: 1.1; letter-spacing: -0.02em; }}
  .brand span {{ color: {ORANGE}; }}
  .sub {{ color: {MUTED}; margin-top: -4px; }}
  .badge {{ display:inline-block; padding:2px 10px; border-radius:999px; font-size:.75rem; font-weight:700;
            margin-right:6px; border:1.5px solid {INK}; }}
  .b-orange {{ background:{ORANGE}; color:#fff; border-color:{ORANGE}; }}
  .b-ink {{ background:{INK}; color:{CREAM}; }}
  .b-line {{ background:transparent; color:{INK}; }}
  .card {{ background:{PAPER}; border:1.5px solid {INK}; border-radius:14px; padding:12px 14px; min-height:132px; }}
  .card .num {{ color:{ORANGE}; font-weight:800; font-size:.8rem; }}
  .card .name {{ font-weight:800; font-size:1rem; margin:2px 0 6px; }}
  .card .state {{ font-size:.72rem; font-weight:700; text-transform:uppercase; letter-spacing:.06em; }}
  .card .body {{ font-size:.82rem; color:{MUTED}; line-height:1.35; }}
  .warn {{ background:{ORANGE}; color:#fff; padding:10px 14px; border-radius:10px; font-weight:600; }}
  div[data-testid="stMetricValue"] {{ color:{INK}; }}
  .stButton>button {{ border:1.5px solid {INK}; border-radius:10px; background:{PAPER}; color:{INK}; font-weight:700; }}
  .stButton>button:hover {{ border-color:{ORANGE}; color:{ORANGE}; }}
</style>""", unsafe_allow_html=True)

# ------------------------------------------------------------------ config (fail closed)
try:
    APP, RISK = load_app(), load_risk()
    BASE, BOUNDS = load_strategy()
except ConfigError as e:
    st.error(f"Configuration problem, so trading is disabled (fail closed): {e}")
    st.stop()


@st.cache_resource
def get_store(path: str) -> Store:
    return Store(path)


@st.cache_data(show_spinner=False)
def get_frames(directory: str):
    return load_dir(APP, directory)


store = get_store(str(APP.db_path))
if store.version(BASE.version_label) is None:
    store.add_version(BASE.version_label, BASE.as_dict(), created_by="config", notes="educational baseline")
hist, hist_q, hist_err = get_frames(str(APP.history_dir))
fwd, fwd_q, fwd_err = get_frames(str(APP.forward_dir))
ORIGIN = DataOrigin.SYNTHETIC if hist and all(s.startswith("SYNTH") for s in hist) else DataOrigin.HISTORICAL
controls = store.read_controls()
active = store.active_version()


def params_of(v: dict) -> StrategyParams:
    return StrategyParams(name="sma_crossover", version_label=v["label"], **v["params"])


def fig_style(fig: go.Figure, height: int = 360) -> go.Figure:
    fig.update_layout(height=height, paper_bgcolor=PAPER, plot_bgcolor=PAPER, font=dict(color=INK, size=12),
                      margin=dict(l=10, r=10, t=36, b=10), hovermode="x unified",
                      legend=dict(orientation="h", y=1.02, x=0, bgcolor="rgba(0,0,0,0)"))
    fig.update_xaxes(gridcolor=LINE, linecolor=MUTED, showspikes=True, spikecolor=MUTED, spikethickness=1)
    fig.update_yaxes(gridcolor=LINE, linecolor=MUTED)
    return fig


# ------------------------------------------------------------------ header
origin_label = {"SYNTHETIC": "SYNTHETIC DATA", "HISTORICAL": "HISTORICAL DATA",
                "FORWARD_PAPER": "FORWARD PAPER"}[ORIGIN.value]
st.markdown(f"""<div class="brand">AI DAY <span>TRADER</span></div>
<div class="sub">Educational research and paper-trading app. Simulated orders only, no live trading, not advice.</div>
<span class="badge b-orange">PAPER ONLY</span><span class="badge b-ink">{origin_label}</span>
<span class="badge b-line">Strategy: {active['label'] if active else 'none approved'}</span>
<span class="badge {'b-orange' if controls.kill_switch else 'b-line'}">Kill switch: {'ON' if controls.kill_switch else 'off'}</span>
<span class="badge {'b-orange' if controls.paused else 'b-line'}">Entries: {'PAUSED' if controls.paused else 'running'}</span>
""", unsafe_allow_html=True)
if ORIGIN == DataOrigin.SYNTHETIC:
    st.caption("All prices are generated by code (data/sample). Every result on this page is a simulation on "
               "synthetic data and says nothing about real markets.")

# ------------------------------------------------------------------ sidebar: controls + risk (read-only)
with st.sidebar:
    st.markdown("### Controls")
    st.caption("They apply to new simulated entries. Exits are still allowed.")
    if st.button("Resume entries" if controls.paused else "Pause new entries", width="stretch"):
        store.set_control("paused", not controls.paused, "human")
        st.rerun()
    if not controls.kill_switch:
        if st.button("ENGAGE KILL SWITCH", width="stretch", type="primary"):
            store.set_control("kill_switch", True, "human")
            st.rerun()
    else:
        txt = st.text_input("Type RESET to release the kill switch")
        if st.button("Release kill switch", width="stretch", disabled=txt.strip() != "RESET"):
            store.set_control("kill_switch", False, "human")
            st.rerun()
    st.markdown("### Risk limits")
    st.caption("Read-only here. A human edits config/risk.toml and restarts the app.")
    st.markdown("\n".join(f"- **{k.replace('_', ' ')}**: {v}" for k, v in RISK.__dict__.items()))
    st.markdown("### Costs")
    st.markdown(f"- fee: {APP.fee_bps} bps per side\n- slippage: {APP.slippage_bps} bps\n- fills: next bar open")

# ------------------------------------------------------------------ paper session
session = PaperSession(APP, RISK, store, hist, fwd)
last = session.last_step or {}


def agent_cards() -> None:
    scan = last.get("scan", {}).get("items", [])
    an, se = last.get("analyst", {}), last.get("sentiment", {})
    sigs, risks = last.get("signals", []), last.get("risk", [])
    reports, reviews = store.reports(), store.reviews()
    n_enter = sum(s["action"] == "ENTER_LONG" for s in sigs)
    n_ok = sum(r["approved"] for r in risks)
    fills_today = [j for j in store.journal(session.session, "fill") if last and j["time_utc"] >= last.get("time", "")]
    rows = [
        ("01", "Scanner", "idle" if not scan else f"{sum(i['passed'] for i in scan)}/{len(scan)} passed",
         "; ".join(f"{i['symbol']}: {'ok' if i['passed'] else i['reasons'][0]}" for i in scan) or
         "Filters the watchlist by liquidity, volume and price on completed candles."),
        ("02", "Analyst", "idle" if not an else f"{len(an)} reports",
         " ".join(f"{k}: {v['structure']}." for k, v in an.items()) or
         "Computes SMA, ATR and RSI from completed candles only."),
        ("03", "Sentiment", "idle" if not se else
         f"{sum(v['status'] == 'ok' for v in se.values())} cited / {sum(v['status'] == 'abstain' for v in se.values())} abstain",
         "Summarizes dated, permitted sources with citations. Context only; abstains when none."),
        ("04", "Strategist", "idle" if not sigs else f"{n_enter} entry, {len(sigs) - n_enter} other",
         "SMA crossover baseline (educational). Proposes or abstains."),
        ("05", "Risk", "idle" if not risks else f"{n_ok} approved / {len(risks) - n_ok} vetoed",
         "; ".join(r["reasons"][0] for r in risks if not r["approved"])[:160] or
         "Independent checks: freshness, gaps, hours, sizing, exposure, drawdown, controls."),
        ("06", "Executor", f"{len(fills_today)} fills this bar" if last else "idle",
         f"Simulated only. {len(session.pf.positions)} open, {len(session.pf.pending)} pending."),
        ("07", "Backtester", reports[0]["verdict"] if reports else "no report",
         f"Last: {reports[0]['version_label']} on {reports[0]['origin']}" if reports else
         "Chronological splits, walk-forward, cost sensitivity, one-shot holdout."),
        ("08", "Reviewer", f"{len(reviews)} reviews" if reviews else "idle",
         (reviews[0]["body"]["weaknesses"][0] if reviews else "Finds weaknesses, proposes bounded changes.")[:160]),
    ]
    for chunk in (rows[:4], rows[4:]):
        cols = st.columns(4)
        for col, (num, name, state, body) in zip(cols, chunk):
            col.markdown(f"""<div class="card"><div class="num">{num}</div><div class="name">{name}</div>
<div class="state">{state}</div><div class="body">{body}</div></div>""", unsafe_allow_html=True)
        st.write("")


agent_cards()

tab_paper, tab_bt, tab_ver, tab_journal, tab_data = st.tabs(
    ["Paper desk", "Backtest lab", "Strategy versions", "Trade journal", "Data quality"])

# ================================================================== PAPER DESK
with tab_paper:
    left, right = st.columns([3, 1])
    with right:
        st.markdown(f"**Simulated clock**  \n{session.clock or 'not started'}")
        st.caption(f"{session.remaining()} forward bars left in the SYNTHETIC replay")
        if not active:
            st.markdown('<div class="warn">No approved strategy version. Risk vetoes every entry until one '
                        'passes validation and a human approves it (Strategy versions tab).</div>',
                        unsafe_allow_html=True)
        c1, c2 = st.columns(2)
        if c1.button("Step 1 bar", width="stretch"):
            session.step(active)
            st.rerun()
        if c2.button("Step 24 bars", width="stretch"):
            for _ in range(24):
                if session.step(active).get("done"):
                    break
            st.rerun()
        if st.button("Reset paper session", width="stretch"):
            session.reset()
            st.rerun()

        eq_rows = store.journal(session.session, "equity")
        eq = eq_rows[-1]["body"]["equity"] if eq_rows else RISK.starting_equity
        peak = max([r["body"]["equity"] for r in eq_rows] + [RISK.starting_equity])
        st.markdown("**Risk status**")
        st.metric("Simulated equity", f"{eq:,.2f}", f"{(eq / RISK.starting_equity - 1) * 100:+.2f}% vs start")
        st.metric("Drawdown from peak", f"{(peak - eq) / peak * 100:.2f}%", f"halt at {RISK.max_drawdown_pct}%",
                  delta_color="off")
        gross = session.pf.gross()
        st.metric("Gross exposure", f"{gross / max(eq, 1e-9) * 100:.1f}%", f"max {RISK.max_gross_exposure_pct}%",
                  delta_color="off")
        flags = []
        if session.pf.halted_drawdown:
            flags.append("DRAWDOWN HALT (reset the session to clear)")
        if session.pf.halted_daily:
            flags.append("DAILY LOSS HALT (clears next UTC day)")
        if controls.kill_switch:
            flags.append("KILL SWITCH")
        if controls.paused:
            flags.append("PAUSED")
        st.markdown("Halts: " + (", ".join(f"**{f}**" for f in flags) if flags else "none"))

    with left:
        st.markdown("#### Watchlist")
        scan = last.get("scan", {}).get("items")
        if scan:
            st.dataframe(pd.DataFrame([{"symbol": i["symbol"], "class": i["asset_class"], "pass": i["passed"],
                                        "last close": i["last_close"], "avg volume": i["avg_volume"],
                                        "avg $ volume": i["avg_dollar_volume"], "note": "; ".join(i["reasons"])}
                                       for i in scan]).round(2), hide_index=True, width="stretch",
                         column_config={"avg volume": st.column_config.NumberColumn(format="%,.0f"),
                                        "avg $ volume": st.column_config.NumberColumn(format="%,.0f")})
        else:
            st.caption("Step the replay to run the Scanner.")

        sym = st.selectbox("Chart symbol", list(APP.watchlist), key="chart_sym")
        p_chart = params_of(active) if active else BASE
        vis = session.visible(sym)
        if vis.empty:
            st.info(f"No data for {sym}.")
        else:
            d = add_indicators(vis, p_chart.fast, p_chart.slow, p_chart.atr_period).tail(160)
            fig = go.Figure()
            fig.add_trace(go.Candlestick(
                x=d["timestamp"], open=d["open"], high=d["high"], low=d["low"], close=d["close"], name="Price",
                increasing=dict(line=dict(color=INK, width=1), fillcolor=PAPER),
                decreasing=dict(line=dict(color=ORANGE, width=1), fillcolor=ORANGE)))
            fig.add_trace(go.Scatter(x=d["timestamp"], y=d["sma_fast"], name=f"SMA {p_chart.fast}",
                                     line=dict(color=ORANGE, width=2)))
            fig.add_trace(go.Scatter(x=d["timestamp"], y=d["sma_slow"], name=f"SMA {p_chart.slow}",
                                     line=dict(color=BLUE, width=2, dash="dash")))
            fills = [f["body"] for f in store.journal(session.session, "fill") if f["symbol"] == sym]
            if fills:
                fd = pd.DataFrame(fills)
                fd["time_utc"] = pd.to_datetime(fd["time_utc"], utc=True)
                fd = fd[fd["time_utc"] >= d["timestamp"].iloc[0]]
                for side, sym_, col in (("BUY", "triangle-up", INK), ("SELL", "triangle-down", ORANGE)):
                    s = fd[fd["side"] == side]
                    if len(s):
                        fig.add_trace(go.Scatter(x=s["time_utc"], y=s["price"], mode="markers",
                                                 name=f"Sim {side.lower()}",
                                                 marker=dict(symbol=sym_, size=12, color=col,
                                                             line=dict(color=PAPER, width=2))))
            pos = session.pf.positions.get(sym)
            if pos:
                fig.add_hline(y=pos.stop, line=dict(color=ORANGE, dash="dot", width=1),
                              annotation_text="stop (not guaranteed)")
                fig.add_hline(y=pos.target, line=dict(color=INK, dash="dot", width=1), annotation_text="target")
            fig.update_layout(xaxis_rangeslider_visible=False,
                              title=dict(text=f"{sym} · {APP.interval_for(sym)} · {origin_label}", font=dict(size=13)))
            st.plotly_chart(fig_style(fig, 420), width="stretch")
            st.caption("Hollow black candle = close above open; filled orange = close below open. "
                       "Only candles that have closed by the simulated clock are shown or used.")

        st.markdown("#### Signal queue (last bar)")
        sigs = last.get("signals", [])
        decs = {(r["symbol"]): r for r in last.get("risk", [])}
        if sigs:
            st.dataframe(pd.DataFrame([{
                "symbol": s["symbol"], "action": s["action"], "entry ref": s["entry_ref"], "stop": s["stop"],
                "target": s["target"], "risk": ("approved" if decs[s["symbol"]]["approved"] else "VETO")
                if s["symbol"] in decs else "-",
                "why": (decs[s["symbol"]]["reasons"][0] if s["symbol"] in decs and decs[s["symbol"]]["reasons"]
                        else s["rationale"])} for s in sigs]), hide_index=True, width="stretch")
        else:
            st.caption("No signals yet.")

        st.markdown("#### Simulated positions")
        if session.pf.positions:
            st.dataframe(pd.DataFrame([{
                "symbol": p.symbol, "qty": p.qty, "entry": p.entry_price, "stop": p.stop, "target": p.target,
                "last": session.pf.last_price.get(p.symbol), "unrealized": (session.pf.last_price.get(
                    p.symbol, p.entry_price) - p.entry_price) * p.qty, "opened": p.entry_time}
                for p in session.pf.positions.values()]), hide_index=True, width="stretch")
        else:
            st.caption("Flat.")

        st.markdown("#### Equity curve (synthetic paper replay)")
        if eq_rows:
            e = pd.DataFrame([{"time": r["time_utc"], "equity": r["body"]["equity"]} for r in eq_rows])
            e["time"] = pd.to_datetime(e["time"], utc=True)
            fig = go.Figure(go.Scatter(x=e["time"], y=e["equity"], line=dict(color=ORANGE, width=2), name="Equity"))
            fig.add_hline(y=RISK.starting_equity, line=dict(color=MUTED, width=1, dash="dot"),
                          annotation_text="start")
            st.plotly_chart(fig_style(fig, 260), width="stretch")
        else:
            st.caption("No equity points yet.")

        sen = last.get("sentiment", {}).get(sym)
        if sen:
            st.markdown("#### Sentiment (context only, not a trading input)")
            st.write(sen["summary"])
            for c in sen["citations"]:
                st.markdown(f"- {c['published_utc'][:16]} · {c['source']} · [{c['title']}]({c['url']})")

# ================================================================== BACKTEST LAB
with tab_bt:
    st.markdown("#### Validate a strategy version")
    st.caption("Chronological split: development | validation | holdout. Holdout is evaluated once per parameter "
               f"set, and at most {APP.validation['max_holdout_uses_per_dataset']} parameter sets per dataset.")
    versions = store.versions()
    labels = [v["label"] for v in versions]
    pick = st.selectbox("Version", labels, key="bt_ver")
    v = store.version(pick)
    st.json(v["params"], expanded=False)
    if hist_err:
        st.warning("Excluded from data: " + "; ".join(f"{k}: {e}" for k, e in hist_err.items()))
    if st.button(f"Run validation for {pick}"):
        with st.spinner("Backtesting (development, walk-forward, costs, holdout)..."):
            rep = backtester.validate(hist, APP, RISK, params_of(v), pick, ORIGIN, store)
            rid = store.save_report(rep)
            if rep.verdict != "BLOCKED":
                store.record_validation(pick, rep.verdict, rid)
        st.rerun()

    reps = store.reports()
    if reps:
        chosen = st.selectbox("Report", [f"#{r['id']} · {r['version_label']} · {r['verdict']} · {r['origin']} · "
                                         f"{r['created_utc'][:16]}" for r in reps], key="bt_rep")
        body = reps[[f"#{r['id']}" for r in reps].index(chosen.split(" ")[0])]["body"]
        st.markdown(f"**Verdict: {body['verdict']}** ({body['origin']} results, simulated)")
        for r in body["verdict_reasons"]:
            st.markdown(f"- {r}")
        for w in body["warnings"]:
            st.caption("⚠ " + w)
        seg = pd.DataFrame(body["segments"])
        seg = seg[["segment", "net_return_pct", "benchmark_return_pct", "max_drawdown_pct", "trade_count",
                   "win_rate_pct", "expectancy", "expectancy_r", "profit_factor", "total_fees"]]
        st.dataframe(seg.round(3), hide_index=True, width="stretch")
        curves = body.get("equity_curves", {})
        if curves:
            cols = st.columns(len(curves))
            for col, (name, pts) in zip(cols, curves.items()):
                if not pts:
                    continue
                cd = pd.DataFrame(pts, columns=["time", "equity"])
                cd["time"] = pd.to_datetime(cd["time"], utc=True)
                fig = go.Figure(go.Scatter(x=cd["time"], y=cd["equity"], line=dict(color=ORANGE, width=2),
                                           name=name))
                fig.add_hline(y=RISK.starting_equity, line=dict(color=MUTED, width=1, dash="dot"))
                fig.update_layout(title=dict(text=f"{name} equity (each segment starts fresh)", font=dict(size=12)),
                                  showlegend=False)
                col.plotly_chart(fig_style(fig, 230), width="stretch")
        c1, c2 = st.columns(2)
        c1.markdown("**Walk-forward (out-of-sample folds)**")
        c1.dataframe(pd.DataFrame(body["walk_forward"]), hide_index=True, width="stretch")
        c2.markdown("**Cost sensitivity (validation segment)**")
        cs = pd.DataFrame(body["cost_sensitivity"])
        c2.dataframe(cs, hide_index=True, width="stretch")
    else:
        st.caption("No reports yet. Run a validation above or `python -m daytrader backtest`.")

# ================================================================== STRATEGY VERSIONS
with tab_ver:
    st.markdown("#### Versions")
    vs = store.versions()
    st.dataframe(pd.DataFrame([{"label": v["label"], "status": v["status"], "params": v["params"],
                                "parent": v["parent_label"], "created by": v["created_by"],
                                "approved by": v["approved_by"], "report": v["report_id"],
                                "active": bool(active and active["label"] == v["label"])} for v in vs]),
                 hide_index=True, width="stretch")
    st.caption("Lifecycle: draft → (backtest) validated or rejected → (named human) approved → active. "
               "Rollback retires the active version and re-activates the previous approved one.")

    c1, c2 = st.columns(2)
    with c1:
        st.markdown("#### Human approval")
        validated = [v["label"] for v in vs if v["status"] == "validated"]
        if validated:
            a_pick = st.selectbox("Validated version", validated)
            who = st.text_input("Your name (recorded)")
            ok = st.checkbox("I reviewed the backtest report and understand this approves SIMULATED trading only")
            if st.button("Approve for paper trading", disabled=not (ok and who.strip())):
                try:
                    store.approve(a_pick, who, confirm=ok)
                    st.success(f"{a_pick} approved and active.")
                    st.rerun()
                except (PermissionError, ValueError) as e:
                    st.error(str(e))
        else:
            st.caption("No validated versions. Only versions that PASS validation can be approved.")
        st.markdown("#### Rollback")
        if active:
            rb = st.checkbox(f"Retire {active['label']} and fall back to the previous approved version")
            if st.button("Roll back", disabled=not rb):
                new = store.rollback("human", confirm=rb)
                st.success(f"Active version is now {new['label'] if new else 'none'}.")
                st.rerun()
        else:
            st.caption("Nothing active.")

    with c2:
        st.markdown("#### Reviewer")
        st.caption("Reviews development + validation trades of a version (never the holdout), or the paper "
                   "journal. Proposals are bounded by config/strategy_baseline.toml and become DRAFTS.")
        r_pick = st.selectbox("Version to review", [v["label"] for v in vs], key="rv")
        src = st.radio("Trades", ["Backtest (development + validation)", "Paper journal"], horizontal=True)
        if st.button("Run Reviewer"):
            rv = store.version(r_pick)
            p = params_of(rv)
            if src.startswith("Backtest"):
                t0, a, b, _ = backtester.split_times(hist, APP.validation["dev_fraction"],
                                                     APP.validation["validation_fraction"])
                _, eng = backtester.evaluate(hist, APP, RISK, p, r_pick, ORIGIN, t0, b)
                trades = eng.pf.trades
            else:
                from daytrader.schemas import ClosedTrade
                trades = [ClosedTrade.model_validate(j["body"]) for j in store.journal(session.session, "trade")
                          if j["body"]["strategy_version"] == r_pick]
            store.save_review(reviewer.review(trades, p, r_pick, dict(BOUNDS)))
            st.rerun()
        revs = store.reviews()
        if revs:
            body = revs[0]["body"]
            st.markdown(f"**Latest review of {body['strategy_version']}** ({body['trades_reviewed']} trades)")
            for f in body["findings"]:
                st.markdown(f"- {f}")
            st.markdown("**Weaknesses**")
            for w in body["weaknesses"]:
                st.markdown(f"- {w}")
            if body["proposals"]:
                st.markdown("**Proposed (testable) changes**")
                for pr in body["proposals"]:
                    st.markdown(f"- `{pr['param']}`: {pr['current']} → {pr['proposed']}. {pr['hypothesis']}")
                new_label = st.text_input("Label for the draft", value=f"{body['strategy_version']}-r{revs[0]['id']}")
                if st.button("Create draft version from proposals"):
                    from daytrader.schemas import ProposedChange
                    base_v = store.version(body["strategy_version"])
                    try:
                        newp = reviewer.apply_proposals(params_of(base_v),
                                                        [ProposedChange(**x) for x in body["proposals"]],
                                                        dict(BOUNDS))
                        store.add_version(new_label, newp.as_dict(), created_by="reviewer",
                                          parent=base_v["label"], notes="; ".join(
                                              x["hypothesis"] for x in body["proposals"]))
                        st.success(f"Draft {new_label} created. Validate it in the Backtest lab.")
                        st.rerun()
                    except Exception as e:
                        st.error(str(e))

    with st.expander("Version event log"):
        st.dataframe(pd.DataFrame(store.events()), hide_index=True, width="stretch")

# ================================================================== JOURNAL
with tab_journal:
    st.markdown("#### Synthetic paper replay journal")
    st.caption("Forward paper results on SYNTHETIC data. Not historical, not live.")
    trades = [j["body"] for j in store.journal(session.session, "trade")]
    if trades:
        td = pd.DataFrame(trades)
        pnl = td["net_pnl"]
        c = st.columns(5)
        eq_rows = store.journal(session.session, "equity")
        eqs = [RISK.starting_equity] + [r["body"]["equity"] for r in eq_rows]
        from daytrader.metrics import max_drawdown_pct
        c[0].metric("Net return", f"{(eqs[-1] / RISK.starting_equity - 1) * 100:+.2f}%")
        c[1].metric("Max drawdown", f"{max_drawdown_pct(eqs):.2f}%")
        c[2].metric("Trades", len(td))
        c[3].metric("Expectancy / trade", f"{pnl.mean():+.2f}")
        c[4].metric("Win rate", f"{(pnl > 0).mean() * 100:.1f}%")
        st.dataframe(td[["symbol", "entry_time_utc", "exit_time_utc", "quantity", "entry_price", "exit_price",
                         "fees", "net_pnl", "r_multiple", "exit_reason", "strategy_version", "origin"]],
                     hide_index=True, width="stretch")
    else:
        st.caption("No closed simulated trades yet.")
    with st.expander("Fills"):
        st.dataframe(pd.DataFrame([j["body"] for j in store.journal(session.session, "fill")]), hide_index=True,
                     width="stretch")
    with st.expander("Rejections (risk vetoes and execution cancels)"):
        st.dataframe(pd.DataFrame([{"time": j["time_utc"], "symbol": j["symbol"]} | j["body"]
                                   for j in store.journal(session.session, "rejection")]), hide_index=True,
                     width="stretch")

# ================================================================== DATA QUALITY
with tab_data:
    st.markdown("#### Data quality")
    rows = []
    for name, q, err in (("history", hist_q, hist_err), ("forward", fwd_q, fwd_err)):
        for s in APP.watchlist:
            if s in err:
                rows.append({"set": name, "symbol": s, "status": "EXCLUDED", "rows": 0, "notes": err[s]})
            elif s in q:
                rows.append({"set": name, "symbol": s, "status": "ok" if not q[s].warnings else "warnings",
                             "rows": q[s].rows, "notes": "; ".join(q[s].warnings + q[s].gap_locations) or "clean"})
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    st.caption("Timestamps must be UTC. Exact duplicates are dropped, conflicting duplicates exclude the file, "
               "missing candles are reported and never filled. Equity holidays are not modelled.")
