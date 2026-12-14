"""Paper-trading session: Scan -> Analyze -> Sentiment -> Plan -> Risk -> Simulate -> Journal.

SYNTHETIC replay reveals the forward file one bar at a time on a simulated
clock. It uses the agent functions directly (scanner.scan, analyst.analyze with
completed-candle filtering), not the backtester's precomputed fast path.
Requires an APPROVED strategy version; otherwise every entry is vetoed.
"""

from __future__ import annotations

from datetime import datetime

import pandas as pd

from .agents import scanner, sentiment
from .agents.analyst import analyze
from .agents.executor import Portfolio, portfolio_from_dict, portfolio_to_dict
from .config import AppConfig, RiskConfig, StrategyParams
from .engine import Engine
from .market import candle_close, parse_interval, session_bounds_utc
from .schemas import DataOrigin
from .store import Store

SESSION = "synthetic-replay"


class PaperSession:
    def __init__(self, app: AppConfig, risk: RiskConfig, store: Store, history: dict, forward: dict,
                 session: str = SESSION, origin: DataOrigin = DataOrigin.SYNTHETIC):
        self.app, self.risk, self.store = app, risk, store
        self.history, self.forward, self.session, self.origin = history, forward, session, origin
        saved = store.load_paper_state(session)
        if saved:
            self.pf = portfolio_from_dict(saved["portfolio"])
            self.clock = datetime.fromisoformat(saved["clock"]) if saved["clock"] else None
        else:
            self.pf, self.clock = Portfolio(cash=risk.starting_equity, origin=origin), None
        self.last_step: dict = saved.get("last_step", {}) if saved else {}
        self.news = sentiment.load_news(app.news_dir)

    def intervals(self):
        return {s: parse_interval(self.app.interval_for(s)) for s in self.app.watchlist}

    def visible(self, sym: str) -> pd.DataFrame:
        """History plus the forward bars that have opened by the clock."""
        h, f = self.history.get(sym), self.forward.get(sym)
        parts = [x for x in (h, f) if x is not None]
        if not parts:
            return pd.DataFrame()
        df = pd.concat(parts, ignore_index=True).drop_duplicates("timestamp")
        if self.clock is None:
            return df[df["timestamp"].isin(h["timestamp"])] if h is not None else df.iloc[0:0]
        return df[df["timestamp"] < pd.Timestamp(self.clock)].reset_index(drop=True)

    def next_time(self) -> datetime | None:
        cands = []
        for sym, f in self.forward.items():
            nxt = f[f["timestamp"] >= pd.Timestamp(self.clock)] if self.clock else f
            if len(nxt):
                cands.append(nxt["timestamp"].iloc[0].to_pydatetime())
        return min(cands) if cands else None

    def remaining(self) -> int:
        n = set()
        for f in self.forward.values():
            n |= set(f["timestamp"][f["timestamp"] >= pd.Timestamp(self.clock)] if self.clock else f["timestamp"])
        return len(n)

    def step(self, active: dict | None) -> dict:
        """Advance one bar. `active` is the approved strategy version (or None -> entries vetoed)."""
        t = self.next_time()
        if t is None:
            return {"done": True}
        if active:
            p = StrategyParams(name="sma_crossover", version_label=active["label"], **active["params"])
            label, approved = active["label"], True
        else:
            from .config import load_strategy
            p, _ = load_strategy()
            label, approved = "none-approved", False
        eng = Engine(self.risk, p, label, self.app.fee_bps, self.app.slippage_bps, self.origin,
                     version_approved=approved, controls_fn=self.store.read_controls, portfolio=self.pf)
        n_fills, n_trades, n_rej = len(self.pf.fills), len(self.pf.trades), len(self.pf.rejections)
        n_eq = len(self.pf.equity_curve)
        eng.begin(t)
        ivs = self.intervals()
        bar_syms, close_ts = [], []
        for sym, f in self.forward.items():
            row = f[f["timestamp"] == pd.Timestamp(t)]
            if row.empty:
                continue
            r = row.iloc[0]
            ac, iv = self.app.watchlist[sym], ivs[sym]
            ct = candle_close(t, iv, ac)
            b = session_bounds_utc(t) if ac == "equity" else None
            eng.ex.on_bar(sym, t, float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]), ct,
                          bool(b and ct >= b[1]), self.risk.flatten_equities_at_close)
            bar_syms.append(sym)
            close_ts.append(ct)
        now = max(close_ts)
        eng.mark(now)
        self.clock = now                      # everything that opened before `now` is now visible
        frames = {s: self.visible(s) for s in self.app.watchlist}
        scan = scanner.scan(frames, dict(self.app.watchlist), ivs, now, dict(self.app.scanner))
        passed = set(scan.passed_symbols)
        out = {"time": now.isoformat(), "scan": scan.model_dump(mode="json"), "analyst": {}, "sentiment": {},
               "signals": [], "risk": []}
        for sym in bar_syms:
            ac, iv = self.app.watchlist[sym], ivs[sym]
            rep = analyze(sym, frames[sym], now, iv, ac, p)
            if rep is None:
                continue
            out["analyst"][sym] = rep.model_dump(mode="json")
            sen = sentiment.summarize(sym, now, self.news)
            out["sentiment"][sym] = sen.model_dump(mode="json")
            sig, dec = eng.decide(rep, ac, iv, sym in passed)
            out["signals"].append(sig.model_dump(mode="json"))
            if dec is not None:
                out["risk"].append(dec.model_dump(mode="json"))
                self.store.log(self.session, "signal", now, sym, self.origin.value, sig.model_dump(mode="json"))
                self.store.log(self.session, "risk", now, sym, self.origin.value, dec.model_dump(mode="json"))
        for f in self.pf.fills[n_fills:]:
            self.store.log(self.session, "fill", f.time_utc, f.symbol, self.origin.value, f.model_dump(mode="json"))
        for tr in self.pf.trades[n_trades:]:
            self.store.log(self.session, "trade", tr.exit_time_utc, tr.symbol, self.origin.value,
                           tr.model_dump(mode="json"))
        for rj in self.pf.rejections[n_rej:]:
            self.store.log(self.session, "rejection", rj.time_utc, rj.symbol, self.origin.value,
                           {"stage": rj.stage, "reason": rj.reason})
        for t_, eq, cash, gross in self.pf.equity_curve[n_eq:]:
            self.store.log(self.session, "equity", t_, None, self.origin.value,
                           {"equity": eq, "cash": cash, "gross": gross})
        # keep in-memory lists small; the journal is the record
        self.pf.fills, self.pf.trades, self.pf.rejections, self.pf.equity_curve = [], [], [], []
        self.last_step = out
        self.save()
        return out

    def save(self) -> None:
        self.store.save_paper_state(self.session, {
            "portfolio": portfolio_to_dict(self.pf), "clock": self.clock.isoformat() if self.clock else None,
            "last_step": self.last_step})

    def reset(self) -> None:
        self.store.clear_paper(self.session)
        self.pf, self.clock, self.last_step = Portfolio(cash=self.risk.starting_equity, origin=self.origin), None, {}
