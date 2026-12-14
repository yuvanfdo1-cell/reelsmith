"""Risk veto: independent checks, sizing, controls and fail-closed behaviour."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from daytrader.agents.risk import Controls, PortfolioView, evaluate
from daytrader.schemas import AnalystReport, Signal

H = timedelta(hours=1)
BAR = datetime(2024, 3, 5, 10, tzinfo=timezone.utc)
NOW = BAR + H


def rep(**kw):
    d = dict(symbol="X", as_of_utc=NOW, last_completed_bar_utc=BAR, last_close=100.0, sma_fast=101, sma_slow=100,
             sma_fast_prev=99, sma_slow_prev=100, atr=1.0, rsi=55, structure="uptrend", bars_used=40,
             gaps_in_lookback=0, description="")
    d.update(kw)
    return AnalystReport(**d)


def sig(**kw):
    d = dict(symbol="X", as_of_utc=NOW, action="ENTER_LONG", entry_ref=100.0, stop=98.0, target=104.0,
             rationale="t", strategy_version="v")
    d.update(kw)
    return Signal(**d)


def view(**kw):
    d = dict(equity=10000, cash=10000, gross_exposure=0, open_symbols=frozenset(), pending_symbols=frozenset(),
             halted_drawdown=False, halted_daily=False, drawdown_pct=0, daily_loss_pct=0)
    d.update(kw)
    return PortfolioView(**d)


def run(risk, s=None, r=None, v=None, c=Controls(), now=NOW, ac="crypto", approved=True):
    return evaluate(s or sig(), r or rep(), v or view(), risk, c, now, H, ac, 10, 5, approved)


def failed(d):
    return {c.name for c in d.checks if not c.passed}


def test_valid_signal_is_approved_and_sized_by_risk(risk):
    d = run(risk)
    assert d.approved, d.reasons
    # 0.5% of 10k = 50 at risk; ~2.1 per unit incl. costs -> ~23 units, capped by 20% position (~20 units)
    assert 0 < d.quantity * 100 <= 10000 * risk.max_position_pct / 100 + 1e-6


@pytest.mark.parametrize("change, check", [
    (dict(now=NOW + 3 * H), "fresh_data"),
    (dict(r=rep(gaps_in_lookback=1)), "no_gaps"),
    (dict(c=Controls(kill_switch=True)), "kill_switch_off"),
    (dict(c=Controls(paused=True)), "not_paused"),
    (dict(approved=False), "strategy_approved"),
    (dict(v=view(halted_drawdown=True, drawdown_pct=11)), "drawdown_ok"),
    (dict(v=view(halted_daily=True)), "daily_loss_ok"),
    (dict(v=view(open_symbols=frozenset({"A", "B", "C"}))), "max_open_positions"),
    (dict(v=view(open_symbols=frozenset({"X"}))), "one_position_per_symbol"),
    (dict(v=view(gross_exposure=6000)), "exposure_room"),
    (dict(s=sig(target=101.0)), "reward_risk"),
    (dict(s=sig(entry_ref=100.5)), "entry_matches_close"),
])
def test_veto(risk, change, check):
    d = run(risk, **change)
    assert not d.approved and check in failed(d), (d.reasons, failed(d))


def test_inverted_levels_rejected(risk):
    d = run(risk, s=sig(stop=101.0))
    assert not d.approved and "levels_valid" in failed(d)


def test_no_leverage_size_limited_by_cash(risk):
    d = run(risk, v=view(cash=500))
    assert d.approved and d.quantity * 100 * 1.001 <= 500


def test_equity_last_half_hour_and_closed_market_vetoed(risk):
    eq_bar = datetime(2024, 3, 5, 20, 30, tzinfo=timezone.utc)   # 15:30 NY
    m30 = timedelta(minutes=30)
    r = rep(as_of_utc=eq_bar + m30, last_completed_bar_utc=eq_bar)
    d = evaluate(sig(as_of_utc=eq_bar + m30), r, view(), risk, Controls(), eq_bar + m30, m30, "equity", 10, 5, True)
    assert not d.approved and "market_hours" in failed(d)


def test_exit_allowed_under_kill_switch(risk):
    d = run(risk, s=sig(action="EXIT", entry_ref=None, stop=None, target=None),
            v=view(open_symbols=frozenset({"X"})), c=Controls(paused=True, kill_switch=True))
    assert d.approved


def test_internal_error_fails_closed(risk):
    d = evaluate(sig(), rep(), None, risk, Controls(), NOW, H, "crypto", 10, 5, True)   # view=None -> crash
    assert not d.approved and "internal_error" in failed(d)


def test_risk_config_is_immutable_and_rejects_leverage(risk):
    from dataclasses import FrozenInstanceError
    from daytrader.config import ConfigError
    with pytest.raises(FrozenInstanceError):
        risk.max_drawdown_pct = 99
    with pytest.raises(ConfigError):
        replace(risk, leverage_allowed=True)


def test_store_controls_fail_closed(tmp_path):
    from daytrader.store import Store
    s = Store(tmp_path / "c.db")
    s.path = str(tmp_path / "missing_dir" / "x.db")   # unreadable
    assert s.read_controls() == Controls(paused=True, kill_switch=True)


AFFIRMATIVE = ("is approved", "covered by cash", "equals the last completed close", "not in the future",
               "refer to the same symbol", "no open or pending", "can be exited")


def test_failed_checks_never_read_as_passes(risk):
    """A veto reason must describe the failure, not the passing condition."""
    cases = [
        run(risk, approved=False),
        run(risk, v=view(open_symbols=frozenset({"X"}))),
        run(risk, s=sig(entry_ref=100.5)),
        run(risk, s=sig(stop=101.0)),
        run(risk, s=sig(as_of_utc=NOW + H), r=rep(as_of_utc=NOW + H)),
        run(risk, s=sig(symbol="Y")),
        run(risk, s=sig(action="EXIT", entry_ref=None, stop=None, target=None)),
    ]
    for d in cases:
        assert not d.approved
        for c in d.checks:
            if not c.passed:
                assert not any(a in c.detail for a in AFFIRMATIVE), (c.name, c.detail)
    assert "NOT approved" in " ".join(cases[0].reasons)

