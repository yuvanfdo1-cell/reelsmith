"""08 REVIEWER: examine closed trades, record weaknesses, propose bounded, testable changes.

Proposals become DRAFT strategy versions only. They need a fresh backtest
validation and a named human's approval before they can trade on paper.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone

import numpy as np

from ..config import StrategyParams
from ..schemas import ClosedTrade, ProposedChange, ReviewReport


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def review(trades: list[ClosedTrade], p: StrategyParams, version: str, bounds: dict) -> ReviewReport:
    findings, weak, props = [], [], []
    n = len(trades)
    now = datetime.now(timezone.utc)
    if n == 0:
        return ReviewReport(created_utc=now, strategy_version=version, trades_reviewed=0,
                            findings=["No closed trades to review."], weaknesses=[], proposals=[])
    pnl = np.array([t.net_pnl for t in trades])
    wins, losses = pnl[pnl > 0], pnl[pnl <= 0]
    findings.append(f"{n} trades, win rate {len(wins) / n * 100:.1f}%, net expectancy {pnl.mean():+.2f} per trade.")
    if len(wins) and len(losses):
        findings.append(f"Average win {wins.mean():+.2f}, average loss {losses.mean():+.2f}.")
    reasons = Counter(t.exit_reason for t in trades)
    findings.append("Exits: " + ", ".join(f"{k} {v}" for k, v in reasons.most_common()))
    fees = sum(t.fees for t in trades)
    gross = sum(t.gross_pnl for t in trades)
    findings.append(f"Fees {fees:,.2f} vs gross P&L {gross:+,.2f}.")
    by_sym = Counter()
    for t in trades:
        by_sym[t.symbol] += t.net_pnl
    findings.append("Net by symbol: " + ", ".join(f"{k} {v:+,.2f}" for k, v in by_sym.most_common()))
    if n < 30:
        weak.append(f"Only {n} trades: too few to tell skill from luck.")

    stop_share = (reasons.get("stop", 0) + reasons.get("stop_gap", 0)) / n
    if gross > 0 and fees > 0.5 * gross:
        weak.append("Fees eat more than half of gross profit; trades may be too frequent or too small.")
        lo, hi = bounds.get("slow", [p.slow, p.slow])
        new = _clamp(p.slow + 10, lo, hi)
        if new != p.slow:
            props.append(ProposedChange(param="slow", current=p.slow, proposed=new,
                                        hypothesis="A slower trend filter trades less, cutting fee drag."))
    if stop_share > 0.5:
        weak.append(f"{stop_share:.0%} of exits are stop-outs; stops may sit inside normal noise.")
        lo, hi = bounds.get("stop_atr_mult", [p.stop_atr_mult, p.stop_atr_mult])
        new = _clamp(round(p.stop_atr_mult + 0.5, 2), lo, hi)
        if new != p.stop_atr_mult:
            props.append(ProposedChange(param="stop_atr_mult", current=p.stop_atr_mult, proposed=new,
                                        hypothesis="A wider ATR stop is hit less by noise (risk per trade is "
                                                   "unchanged because Risk sizes from the stop)."))
    if reasons.get("target", 0) / n < 0.15 and reasons.get("exit_signal", 0) / n > 0.4:
        weak.append("Most trades end on the exit cross, few reach the target.")
        lo, hi = bounds.get("target_atr_mult", [p.target_atr_mult, p.target_atr_mult])
        new = _clamp(round(p.target_atr_mult - 1.0, 2), lo, hi)
        if new != p.target_atr_mult:
            props.append(ProposedChange(param="target_atr_mult", current=p.target_atr_mult, proposed=new,
                                        hypothesis="A nearer target may lock in more of the move before the cross."))
    if not weak:
        weak.append("No dominant weakness found by these rules; do not change a strategy without evidence.")
    return ReviewReport(created_utc=now, strategy_version=version, trades_reviewed=n, findings=findings,
                        weaknesses=weak, proposals=props[:2])


def apply_proposals(p: StrategyParams, proposals: list[ProposedChange], bounds: dict) -> StrategyParams:
    """Apply proposals, refusing anything outside the human-set bounds."""
    changes = {}
    for pr in proposals:
        if pr.param not in bounds:
            raise ValueError(f"{pr.param} is not a tunable parameter")
        lo, hi = bounds[pr.param]
        if not lo <= pr.proposed <= hi:
            raise ValueError(f"{pr.param}={pr.proposed} outside bounds [{lo}, {hi}]")
        changes[pr.param] = type(getattr(p, pr.param))(pr.proposed)
    return replace(p, **changes)
