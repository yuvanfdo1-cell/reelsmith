"""02 ANALYST: indicators from completed candles; plain-language market structure."""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd

from ..config import StrategyParams
from ..data import gap_flags
from ..indicators import add_indicators
from ..market import completed
from ..schemas import AnalystReport


def _f(x) -> float | None:
    return None if pd.isna(x) else float(x)


def analyze(symbol: str, df: pd.DataFrame, now: datetime, interval: timedelta, asset_class: str,
            p: StrategyParams) -> AnalystReport | None:
    """The agent path: filter to completed candles at `now`, compute, describe.

    Returns None when there is no completed candle at all.
    """
    done = completed(df, now, interval, asset_class)
    if done.empty:
        return None
    window = done.tail(p.lookback + 1)
    ind = add_indicators(window, p.fast, p.slow, p.atr_period)
    gaps = int(gap_flags(window, interval, asset_class).iloc[1:].sum())
    prev = ind.iloc[-2] if len(ind) > 1 else None
    return build_report(symbol, now, ind.iloc[-1], prev, len(ind), gaps, p)


def _ts(x) -> datetime:
    return x.to_pydatetime() if hasattr(x, "to_pydatetime") else x


def build_report(symbol: str, now: datetime, last, prev, bars_used: int,
                 gaps: int, p: StrategyParams) -> AnalystReport:
    """Shared by the agent path above and the backtester's precomputed fast path."""
    f, s = _f(last["sma_fast"]), _f(last["sma_slow"])
    if f is None or s is None or prev is None:
        structure, desc = "insufficient_data", f"Need {p.lookback + 1} completed bars; have {bars_used}."
    else:
        spread = (f - s) / s * 100
        if spread > 0.3:
            structure = "uptrend"
        elif spread < -0.3:
            structure = "downtrend"
        else:
            structure = "range"
        desc = (f"Close {last['close']:.4g}. Fast SMA({p.fast}) {f:.4g} vs slow SMA({p.slow}) {s:.4g} "
                f"({spread:+.2f}%). ATR({p.atr_period}) {_f(last['atr']) or 0:.4g}. "
                f"RSI(14) {_f(last['rsi']) or float('nan'):.1f}. Structure: {structure}.")
    if gaps:
        desc += f" WARNING: {gaps} missing candle(s) inside the lookback window."
    return AnalystReport(
        symbol=symbol, as_of_utc=now, last_completed_bar_utc=_ts(last["timestamp"]),
        last_close=float(last["close"]), sma_fast=f, sma_slow=s,
        sma_fast_prev=_f(prev["sma_fast"]) if prev is not None else None,
        sma_slow_prev=_f(prev["sma_slow"]) if prev is not None else None,
        atr=_f(last["atr"]), rsi=_f(last["rsi"]), structure=structure, bars_used=bars_used,
        gaps_in_lookback=gaps, description=desc)
