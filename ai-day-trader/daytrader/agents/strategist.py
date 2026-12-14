"""04 STRATEGIST: educational SMA crossover baseline, long only. Proposes or abstains.

ENTER_LONG when the fast SMA crosses above the slow SMA on the last completed
candle. EXIT when it crosses below while a position is open. Stop and target
are set from ATR. Every signal is hypothetical; Risk decides, Executor simulates.
"""

from __future__ import annotations

from ..config import StrategyParams
from ..schemas import AnalystReport, Signal


def propose(rep: AnalystReport, p: StrategyParams, version: str, has_position: bool) -> Signal:
    base = dict(symbol=rep.symbol, as_of_utc=rep.as_of_utc, strategy_version=version)
    vals = (rep.sma_fast, rep.sma_slow, rep.sma_fast_prev, rep.sma_slow_prev, rep.atr)
    if rep.structure == "insufficient_data" or any(v is None for v in vals):
        return Signal(action="ABSTAIN", rationale="Not enough completed candles for the indicators.", **base)
    crossed_up = rep.sma_fast_prev <= rep.sma_slow_prev and rep.sma_fast > rep.sma_slow
    crossed_down = rep.sma_fast_prev >= rep.sma_slow_prev and rep.sma_fast < rep.sma_slow
    if has_position:
        if crossed_down:
            return Signal(action="EXIT", rationale="Fast SMA crossed below slow SMA; exit at next bar open.", **base)
        return Signal(action="ABSTAIN", rationale="Holding; no exit cross.", **base)
    if not crossed_up:
        return Signal(action="ABSTAIN", rationale=f"No bullish cross ({rep.structure}).", **base)
    if rep.atr <= 0:
        return Signal(action="ABSTAIN", rationale="ATR is zero; cannot size a stop.", **base)
    e = rep.last_close
    return Signal(action="ENTER_LONG", entry_ref=e, stop=e - p.stop_atr_mult * rep.atr,
                  target=e + p.target_atr_mult * rep.atr,
                  rationale=(f"Fast SMA({p.fast}) crossed above slow SMA({p.slow}). Stop {p.stop_atr_mult}xATR, "
                             f"target {p.target_atr_mult}xATR. Hypothetical; a valid setup can still lose."), **base)
