"""05 RISK: independent, deterministic veto. Does not trust the Strategist's numbers.

Every ENTER_LONG is re-checked from scratch: schema, levels, reward:risk, data
freshness, gaps, market hours, controls (pause / kill switch), drawdown and
daily-loss halts, exposure, position count, cash (no leverage). Size comes from
this module, never from the Strategist. Any exception becomes a rejection
(fail closed). Exits that reduce risk are always allowed if a position exists.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..config import RiskConfig
from ..market import candle_close, minutes_to_session_close
from ..schemas import AnalystReport, RiskCheck, RiskDecision, Signal

MIN_NOTIONAL = 10.0


@dataclass(frozen=True)
class Controls:
    paused: bool = False
    kill_switch: bool = False


@dataclass(frozen=True)
class PortfolioView:
    equity: float
    cash: float
    gross_exposure: float
    open_symbols: frozenset
    pending_symbols: frozenset
    halted_drawdown: bool
    halted_daily: bool
    drawdown_pct: float
    daily_loss_pct: float


def evaluate(sig: Signal, rep: AnalystReport, pf: PortfolioView, cfg: RiskConfig, controls: Controls,
             now: datetime, interval: timedelta, asset_class: str, fee_bps: float, slip_bps: float,
             version_approved: bool) -> RiskDecision:
    try:
        return _evaluate(sig, rep, pf, cfg, controls, now, interval, asset_class, fee_bps, slip_bps,
                         version_approved)
    except Exception as e:  # fail closed
        return RiskDecision(symbol=sig.symbol, as_of_utc=now, action=sig.action, approved=False,
                            checks=[RiskCheck(name="internal_error", passed=False, detail=repr(e)[:300])],
                            reasons=[f"risk engine error: {e!r}"[:300]])


def _evaluate(sig, rep, pf, cfg, controls, now, interval, asset_class, fee_bps, slip_bps, version_approved):
    checks: list[RiskCheck] = []

    def chk(name: str, ok: bool, detail: str, fail: str | None = None) -> None:
        """`detail` describes a pass; `fail` (if given) is shown instead when the check fails."""
        checks.append(RiskCheck(name=name, passed=bool(ok), detail=detail if ok or fail is None else fail))

    if sig.action == "ABSTAIN":
        return RiskDecision(symbol=sig.symbol, as_of_utc=now, action=sig.action, approved=False,
                            checks=[], reasons=["nothing to approve (abstain)"])

    if sig.action == "EXIT":
        chk("position_exists", sig.symbol in pf.open_symbols, f"open {sig.symbol} position can be exited",
            f"no open {sig.symbol} position to exit")
        ok = all(c.passed for c in checks)
        return RiskDecision(symbol=sig.symbol, as_of_utc=now, action=sig.action, approved=ok, checks=checks,
                            reasons=[] if ok else ["no open position to exit"])

    # ---- ENTER_LONG
    chk("signal_matches_data", sig.symbol == rep.symbol and sig.as_of_utc == rep.as_of_utc,
        "signal and analyst report refer to the same symbol and time",
        f"signal ({sig.symbol} {sig.as_of_utc:%Y-%m-%d %H:%M}) does not match the analyst report "
        f"({rep.symbol} {rep.as_of_utc:%Y-%m-%d %H:%M})")
    chk("not_from_future", sig.as_of_utc <= now, f"signal time {sig.as_of_utc:%Y-%m-%d %H:%M} is not in the future",
        f"signal time {sig.as_of_utc:%Y-%m-%d %H:%M} is after now ({now:%Y-%m-%d %H:%M})")
    last_close_t = candle_close(rep.last_completed_bar_utc, interval, asset_class)
    age = (now - last_close_t) / interval
    chk("fresh_data", 0 <= age <= cfg.max_stale_bars,
        f"newest completed candle is {age:.2f} intervals old (max {cfg.max_stale_bars})")
    chk("no_gaps", rep.gaps_in_lookback <= cfg.max_gaps_in_lookback,
        f"{rep.gaps_in_lookback} missing candle(s) in lookback (max {cfg.max_gaps_in_lookback})")

    e, s, t = sig.entry_ref, sig.stop, sig.target
    finite = all(isinstance(x, (int, float)) and math.isfinite(x) and x > 0 for x in (e, s, t))
    chk("levels_valid", finite and s < e < t, f"stop {s} < entry {e} < target {t}",
        f"invalid levels: need stop < entry < target and all positive; got stop {s}, entry {e}, target {t}")
    if not finite or not (s < e < t):
        return _reject(sig, now, checks)
    chk("entry_matches_close", abs(e - rep.last_close) <= 1e-9 * max(1.0, abs(e)),
        "entry reference equals the last completed close",
        f"entry reference {e} differs from the last completed close {rep.last_close}")
    rr = (t - e) / (e - s)
    chk("reward_risk", rr >= cfg.min_reward_risk, f"reward:risk {rr:.2f} (min {cfg.min_reward_risk})")

    if asset_class == "equity":
        mins = minutes_to_session_close(now)
        chk("market_hours", mins is not None and mins >= cfg.no_entries_last_minutes,
            f"{'closed' if mins is None else f'{mins:.0f} min'} to session close "
            f"(need >= {cfg.no_entries_last_minutes}); next-bar fill must be in session")
    else:
        chk("market_hours", True, "24/7 market")

    chk("strategy_approved", version_approved, f"strategy {sig.strategy_version} is approved for this mode",
        f"strategy {sig.strategy_version} is NOT approved; a validated version needs a named human's "
        "approval before paper entries")
    chk("not_paused", not controls.paused, "new entries paused by human" if controls.paused else "running")
    chk("kill_switch_off", not controls.kill_switch, "KILL SWITCH engaged" if controls.kill_switch else "off")
    chk("drawdown_ok", not pf.halted_drawdown,
        f"drawdown {pf.drawdown_pct:.2f}% (halt at {cfg.max_drawdown_pct}%)")
    chk("daily_loss_ok", not pf.halted_daily,
        f"today's loss {pf.daily_loss_pct:.2f}% (halt at {cfg.daily_loss_limit_pct}%)")
    chk("one_position_per_symbol", sig.symbol not in pf.open_symbols and sig.symbol not in pf.pending_symbols,
        f"no open or pending {sig.symbol} position", f"already have an open or pending {sig.symbol} position")
    n_open = len(pf.open_symbols | pf.pending_symbols)
    chk("max_open_positions", n_open < cfg.max_open_positions, f"{n_open} open/pending (max {cfg.max_open_positions})")

    # ---- sizing (independent of the Strategist)
    fee, slip = fee_bps / 1e4, slip_bps / 1e4
    est_fill = e * (1 + slip)
    per_unit_risk = (est_fill - s) + est_fill * fee + s * (fee + slip)   # stop may fill worse: not guaranteed
    q_risk = pf.equity * cfg.max_risk_per_trade_pct / 100 / per_unit_risk
    q_pos = pf.equity * cfg.max_position_pct / 100 / est_fill
    room = pf.equity * cfg.max_gross_exposure_pct / 100 - pf.gross_exposure
    q_exp = max(0.0, room) / est_fill
    q_cash = max(0.0, pf.cash) / (est_fill * (1 + fee)) * 0.98     # 2% buffer for a gap at the open
    q = min(q_risk, q_pos, q_exp, q_cash)
    if asset_class == "equity":
        q = math.floor(q)
    chk("exposure_room", q_exp > 0, f"gross exposure {pf.gross_exposure:,.0f} of "
        f"{pf.equity * cfg.max_gross_exposure_pct / 100:,.0f} allowed")
    chk("no_leverage", q * est_fill * (1 + fee) <= pf.cash + 1e-9, "notional + fees covered by cash",
        f"notional + fees {q * est_fill * (1 + fee):,.2f} exceed cash {pf.cash:,.2f}")
    chk("min_size", q * est_fill >= MIN_NOTIONAL, f"size {q:.6g} units (~{q * est_fill:,.2f} notional)")

    if not all(c.passed for c in checks):
        return _reject(sig, now, checks)
    return RiskDecision(symbol=sig.symbol, as_of_utc=now, action=sig.action, approved=True, quantity=q,
                        checks=checks, reasons=[f"approved {q:.6g} units; max loss at stop "
                                                f"~{q * per_unit_risk:,.2f} (gaps can make it worse)"])


def _reject(sig, now, checks):
    return RiskDecision(symbol=sig.symbol, as_of_utc=now, action=sig.action, approved=False, checks=checks,
                        reasons=[f"{c.name}: {c.detail}" for c in checks if not c.passed])
