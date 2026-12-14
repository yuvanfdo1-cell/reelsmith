"""Executor: next-bar fills, fee and slippage accounting, stops not guaranteed, rejected trades."""
from datetime import datetime, timedelta, timezone

import pytest

from daytrader.agents.executor import Executor, Order, Portfolio
from daytrader.schemas import DataOrigin

T = datetime(2024, 3, 5, 10, tzinfo=timezone.utc)
H = timedelta(hours=1)


def setup(cash=10000.0, fee=10.0, slip=5.0):
    pf = Portfolio(cash=cash, origin=DataOrigin.SYNTHETIC)
    return pf, Executor(pf, fee, slip)


def buy(ex, qty=10, stop=95.0, target=110.0):
    ex.queue(Order("X", "BUY", qty, T, "entry", stop=stop, target=target, strategy_version="v"))


def bar(ex, t, o, h, l, c):
    ex.on_bar("X", t, o, h, l, c, t + H, False, True)


def test_fee_and_slippage_accounting_round_trip():
    pf, ex = setup()
    buy(ex)
    bar(ex, T + H, 100, 101, 99, 100)          # entry at next open 100 * 1.0005
    entry = 100 * 1.0005
    assert pf.fills[0].price == pytest.approx(entry)
    assert pf.fills[0].fee == pytest.approx(10 * entry * 0.001)
    assert pf.cash == pytest.approx(10000 - 10 * entry - 10 * entry * 0.001)
    bar(ex, T + 2 * H, 105, 111, 104, 110)     # target 110 hit, limit fill, no slippage
    tr = pf.trades[0]
    exit_fee = 10 * 110 * 0.001
    assert tr.exit_price == 110 and tr.exit_reason == "target"
    assert tr.fees == pytest.approx(10 * entry * 0.001 + exit_fee)
    assert tr.net_pnl == pytest.approx((110 - entry) * 10 - tr.fees)
    assert pf.cash == pytest.approx(10000 + tr.net_pnl)


def test_order_fills_at_next_open_not_signal_close():
    pf, ex = setup(slip=0, fee=0)
    buy(ex)
    bar(ex, T + H, 102.5, 103, 102, 102.8)
    assert pf.fills[0].price == 102.5 and pf.fills[0].time_utc == T + H


def test_stop_gap_fills_at_open_not_stop():
    pf, ex = setup(slip=0, fee=0)
    buy(ex)
    bar(ex, T + H, 100, 101, 99, 100)
    bar(ex, T + 2 * H, 90, 91, 89, 90)         # gaps through the 95 stop
    assert pf.trades[0].exit_reason == "stop_gap" and pf.trades[0].exit_price == 90


def test_stop_and_target_same_bar_assumes_stop():
    pf, ex = setup(slip=0, fee=0)
    buy(ex)
    bar(ex, T + H, 100, 101, 99, 100)
    bar(ex, T + 2 * H, 100, 112, 94, 100)
    assert pf.trades[0].exit_reason == "stop" and pf.trades[0].exit_price == 95


def test_entry_rejected_when_open_below_stop_or_cash_short():
    pf, ex = setup()
    buy(ex)
    bar(ex, T + H, 94, 95, 93, 94)
    assert not pf.positions and pf.rejections[-1].stage == "execution"
    pf, ex = setup(cash=500)
    buy(ex, qty=10)
    bar(ex, T + H, 100, 101, 99, 100)
    assert not pf.positions and "cash" in pf.rejections[-1].reason


def test_kill_switch_cancels_pending_entries_only():
    pf, ex = setup()
    buy(ex)
    ex.queue(Order("Y", "SELL", 1, T, "exit_signal"))
    ex.cancel_entries(T, "kill switch engaged")
    assert [o.side for o in pf.pending] == ["SELL"] and "kill switch" in pf.rejections[-1].reason


def test_equity_flattened_at_session_close():
    pf, ex = setup(slip=0, fee=0)
    ex.queue(Order("X", "BUY", 1, T, "entry", stop=90, target=120, asset_class="equity"))
    ex.on_bar("X", T + H, 100, 101, 99, 100.5, T + 2 * H, True, True)
    assert pf.trades[0].exit_reason == "session_close" and pf.trades[0].exit_price == 100.5
