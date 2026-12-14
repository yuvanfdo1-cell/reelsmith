"""One engine for backtests and paper sessions, so the two cannot drift apart.

Per timestamp:  executor fills pending orders at the bar open, checks stops and
targets, marks to market  ->  equity, drawdown and daily-loss halts  ->  for
each symbol: analyst report -> strategist -> risk -> queue for the next open.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import pandas as pd

from .agents import risk as risk_mod
from .agents.analyst import build_report
from .agents.executor import Executor, Order, Portfolio, Rejection
from .agents.strategist import propose
from .config import RiskConfig, StrategyParams
from .data import gap_flags
from .indicators import add_indicators
from .market import candle_close, session_bounds_utc
from .schemas import AnalystReport, DataOrigin, RiskDecision, Signal


@dataclass
class SymbolData:
    """Validated candles plus causal precomputed columns (fast path for backtests)."""
    symbol: str
    asset_class: str
    interval: timedelta
    df: pd.DataFrame
    close_time: list
    session_last: list
    rows: list = None          # plain dicts of df, for a fast inner loop

    def __post_init__(self) -> None:
        if self.rows is None:
            recs = self.df.to_dict("records")
            for r in recs:
                r["timestamp"] = r["timestamp"].to_pydatetime()
            self.rows = recs


def scan_flags(df: pd.DataFrame, settings: dict) -> pd.Series:
    n = int(settings["lookback_bars"])
    v = df["volume"].rolling(n, min_periods=n).mean()
    dv = (df["volume"] * df["close"]).rolling(n, min_periods=n).mean()
    return (v >= settings["min_avg_volume"]) & (dv >= settings["min_avg_dollar_volume"]) & \
        (df["close"] >= settings["min_price"])


def prepare(symbol: str, df: pd.DataFrame, asset_class: str, interval: timedelta, p: StrategyParams,
            scanner: dict) -> SymbolData:
    ind = add_indicators(df, p.fast, p.slow, p.atr_period)
    ind["gaps_lb"] = gap_flags(df, interval, asset_class).rolling(p.lookback, min_periods=1).sum().astype(int)
    ind["scan_ok"] = scan_flags(df, scanner)
    ct, last = [], []
    for t in ind["timestamp"]:
        t = t.to_pydatetime()
        c = candle_close(t, interval, asset_class)
        ct.append(c)
        b = session_bounds_utc(t) if asset_class == "equity" else None
        last.append(bool(b and c >= b[1]))
    return SymbolData(symbol, asset_class, interval, ind.reset_index(drop=True), ct, last)


def report_at(sd: SymbolData, i: int, p: StrategyParams) -> AnalystReport:
    row = sd.rows[i]
    prev = sd.rows[i - 1] if i > 0 else None
    return build_report(sd.symbol, sd.close_time[i], row, prev, min(i + 1, p.lookback + 1),
                        int(row["gaps_lb"]), p)


class Engine:
    def __init__(self, cfg: RiskConfig, p: StrategyParams, version: str, fee_bps: float, slip_bps: float,
                 origin: DataOrigin, version_approved: bool = True, controls_fn=None,
                 portfolio: Portfolio | None = None, record_signals: bool = True):
        self.cfg, self.p, self.version, self.origin = cfg, p, version, origin
        self.fee_bps, self.slip_bps = fee_bps, slip_bps
        self.version_approved = version_approved
        self.controls_fn = controls_fn or (lambda: risk_mod.Controls())
        self.pf = portfolio or Portfolio(cash=cfg.starting_equity, origin=origin)
        self.ex = Executor(self.pf, fee_bps, slip_bps)
        self.record_signals = record_signals
        self.events: list[tuple[Signal, RiskDecision | None]] = []
        self.abstains = 0

    # ------------------------------------------------------------ state
    def view(self) -> risk_mod.PortfolioView:
        pf, eq = self.pf, self.pf.equity()
        dd = (pf.peak_equity - eq) / pf.peak_equity * 100 if pf.peak_equity else 0.0
        dl = (pf.day_start_equity - eq) / pf.day_start_equity * 100 if pf.day_start_equity else 0.0
        return risk_mod.PortfolioView(
            equity=eq, cash=pf.cash, gross_exposure=pf.gross(), open_symbols=frozenset(pf.positions),
            pending_symbols=frozenset(o.symbol for o in pf.pending if o.side == "BUY"),
            halted_drawdown=pf.halted_drawdown, halted_daily=pf.halted_daily, drawdown_pct=max(0.0, dd),
            daily_loss_pct=max(0.0, dl))

    def begin(self, t: datetime) -> None:
        day = t.strftime("%Y-%m-%d")
        if self.pf.day != day:
            self.pf.day, self.pf.day_start_equity, self.pf.halted_daily = day, self.pf.equity(), False
        if self.controls_fn().kill_switch:
            self.ex.cancel_entries(t, "kill switch engaged")

    def bar(self, sd: SymbolData, i: int) -> None:
        r = sd.rows[i]
        self.ex.on_bar(sd.symbol, r["timestamp"], float(r["open"]), float(r["high"]),
                       float(r["low"]), float(r["close"]), sd.close_time[i], sd.session_last[i],
                       self.cfg.flatten_equities_at_close)

    def mark(self, t: datetime) -> None:
        pf, eq = self.pf, self.pf.equity()
        pf.peak_equity = max(pf.peak_equity, eq)
        if (pf.peak_equity - eq) / pf.peak_equity * 100 >= self.cfg.max_drawdown_pct:
            pf.halted_drawdown = True     # sticky: a human must start a new session
        if (pf.day_start_equity - eq) / pf.day_start_equity * 100 >= self.cfg.daily_loss_limit_pct:
            pf.halted_daily = True
        pf.equity_curve.append((t, eq, pf.cash, pf.gross()))

    # ------------------------------------------------------------ decisions
    def decide(self, rep: AnalystReport, asset_class: str, interval: timedelta,
               scan_ok: bool) -> tuple[Signal, RiskDecision | None]:
        has_pos = rep.symbol in self.pf.positions
        sig = propose(rep, self.p, self.version, has_pos)
        if sig.action == "ENTER_LONG" and not scan_ok:
            sig = Signal(symbol=sig.symbol, as_of_utc=sig.as_of_utc, action="ABSTAIN", strategy_version=self.version,
                         rationale="Cross seen, but the Scanner filtered this symbol (liquidity/volume/price).")
        if sig.action == "ABSTAIN":
            self.abstains += 1
            return sig, None
        now = rep.as_of_utc
        dec = risk_mod.evaluate(sig, rep, self.view(), self.cfg, self.controls_fn(), now, interval, asset_class,
                                self.fee_bps, self.slip_bps, self.version_approved)
        if self.record_signals:
            self.events.append((sig, dec))
        if not dec.approved:
            self.pf.rejections.append(Rejection(now, sig.symbol, "risk", "; ".join(dec.reasons)[:500]))
        elif sig.action == "EXIT":
            self.ex.queue(Order(sig.symbol, "SELL", self.pf.positions[sig.symbol].qty, now, "exit_signal",
                                strategy_version=self.version, asset_class=asset_class))
        else:
            self.ex.queue(Order(sig.symbol, "BUY", dec.quantity, now, "entry", stop=sig.stop, target=sig.target,
                                strategy_version=self.version, asset_class=asset_class))
        return sig, dec


def run_engine(data: dict[str, SymbolData], engine: Engine, start: datetime | None = None,
               end: datetime | None = None) -> Engine:
    """Replay bars with open time in [start, end). Earlier bars only warm up indicators.

    Open positions are force-closed at the last processed close (fees and slippage applied).
    """
    timeline: dict[datetime, list[tuple[SymbolData, int]]] = {}
    for sd in data.values():
        for i, r in enumerate(sd.rows):
            t = r["timestamp"]
            if (start is None or t >= start) and (end is None or t < end):
                timeline.setdefault(t, []).append((sd, i))
    last_t = None
    for t in sorted(timeline):
        engine.begin(t)
        group = timeline[t]
        for sd, i in group:
            engine.bar(sd, i)
        close_t = max(sd.close_time[i] for sd, i in group)
        engine.mark(close_t)
        for sd, i in group:
            rep = report_at(sd, i, engine.p)
            engine.decide(rep, sd.asset_class, sd.interval, bool(sd.rows[i]["scan_ok"]))
        last_t = close_t
    if last_t is not None:
        engine.pf.pending = [o for o in engine.pf.pending if o.side != "BUY"]
        engine.ex.force_close_all(last_t, "end_of_test")
        engine.mark(last_t)
    return engine
