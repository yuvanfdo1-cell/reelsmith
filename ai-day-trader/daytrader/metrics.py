"""Performance metrics. Net of fees and slippage. Never annualised or extrapolated."""

from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd

from .schemas import ClosedTrade, SegmentMetrics


def max_drawdown_pct(equity: list[float]) -> float:
    if not equity:
        return 0.0
    e = np.asarray(equity, dtype=float)
    peak = np.maximum.accumulate(e)
    return float(((peak - e) / peak).max() * 100)


def segment_metrics(name: str, start: datetime | None, end: datetime | None, start_equity: float,
                    curve: list[tuple], trades: list[ClosedTrade], benchmark_pct: float) -> SegmentMetrics:
    eqs = [start_equity] + [c[1] for c in curve]
    pnl = [t.net_pnl for t in trades]
    wins = [x for x in pnl if x > 0]
    losses = [x for x in pnl if x <= 0]
    rs = [t.r_multiple for t in trades if t.r_multiple is not None]
    return SegmentMetrics(
        segment=name, start_utc=start, end_utc=end,
        net_return_pct=(eqs[-1] / start_equity - 1) * 100,
        benchmark_return_pct=benchmark_pct,
        max_drawdown_pct=max_drawdown_pct(eqs),
        trade_count=len(trades),
        win_rate_pct=(len(wins) / len(pnl) * 100) if pnl else None,
        expectancy=float(np.mean(pnl)) if pnl else None,
        expectancy_r=float(np.mean(rs)) if rs else None,
        profit_factor=(sum(wins) / -sum(losses)) if losses and sum(losses) < 0 else None,
        total_fees=float(sum(t.fees for t in trades)),
    )


def buy_and_hold_pct(frames: dict[str, pd.DataFrame], start, end, fee_bps: float, slip_bps: float) -> float:
    """Equal-weight buy-and-hold over the same bars, with one round trip of costs."""
    rets = []
    for df in frames.values():
        seg = df[(df["timestamp"] >= pd.Timestamp(start)) & (df["timestamp"] < pd.Timestamp(end))]
        if len(seg) < 2:
            continue
        buy = seg["open"].iloc[0] * (1 + slip_bps / 1e4)
        sell = seg["close"].iloc[-1] * (1 - slip_bps / 1e4)
        rets.append(sell * (1 - fee_bps / 1e4) / (buy * (1 + fee_bps / 1e4)) - 1)
    return float(np.mean(rets) * 100) if rets else 0.0
