"""Engine-level behaviour: drawdown halt, rejected trades are recorded, paper replay."""
from dataclasses import replace
from datetime import timedelta

from daytrader.agents.risk import Controls
from daytrader.engine import Engine, prepare, run_engine
from daytrader.schemas import DataOrigin

from .conftest import bars

H = timedelta(hours=1)
SCAN = {"lookback_bars": 3, "min_avg_volume": 0, "min_avg_dollar_volume": 0, "min_price": 0}


def zigzag():
    # flat, a sharp rise (cross up) then a crash through the stop, repeated
    seq = [100.0] * 10
    for _ in range(6):
        seq += [100, 101, 103, 106, 110, 80, 80, 80, 80, 80, 80, 80, 100, 100, 100, 100]
    return seq


def test_drawdown_halt_blocks_new_entries(risk, params):
    cfg = replace(risk, max_drawdown_pct=1.0, max_risk_per_trade_pct=2.0, max_position_pct=100,
                  max_gross_exposure_pct=100, min_reward_risk=0.1)
    sd = prepare("X", bars(zigzag()), "crypto", H, params, SCAN)
    eng = run_engine({"X": sd}, Engine(cfg, params, "t", 10, 5, DataOrigin.SYNTHETIC))
    assert eng.pf.halted_drawdown
    vetoes = [d for s, d in eng.events if d and not d.approved]
    assert any("drawdown_ok" in " ".join(d.reasons) for d in vetoes)
    # after halting, no BUY fill follows any drawdown veto
    first_veto = min(d.as_of_utc for d in vetoes if "drawdown_ok" in " ".join(d.reasons))
    assert not [f for f in eng.pf.fills if f.side == "BUY" and f.time_utc > first_veto]


def test_rejected_trades_are_recorded_with_reasons(risk, params):
    sd = prepare("X", bars(zigzag()), "crypto", H, params, SCAN)
    eng = run_engine({"X": sd}, Engine(risk, params, "t", 10, 5, DataOrigin.SYNTHETIC,
                                       controls_fn=lambda: Controls(paused=True)))
    assert not [f for f in eng.pf.fills if f.side == "BUY"]
    assert eng.pf.rejections and all(r.stage == "risk" and "not_paused" in r.reason for r in eng.pf.rejections)


def test_unapproved_version_cannot_enter(risk, params):
    sd = prepare("X", bars(zigzag()), "crypto", H, params, SCAN)
    eng = run_engine({"X": sd}, Engine(risk, params, "t", 10, 5, DataOrigin.SYNTHETIC, version_approved=False))
    assert not eng.pf.fills and any("strategy_approved" in r.reason for r in eng.pf.rejections)


def test_paper_replay_without_approval_vetoes_entries(store):
    from daytrader.config import load_app, load_risk
    from daytrader.loader import load_dir
    from daytrader.paper import PaperSession
    app, risk = load_app(), load_risk()
    hist, _, _ = load_dir(app, app.history_dir)
    fwd, _, _ = load_dir(app, app.forward_dir)
    ps = PaperSession(app, risk, store, hist, fwd)
    for _ in range(60):
        ps.step(None)
    assert not store.journal(ps.session, "fill")
    assert len(store.journal(ps.session, "equity")) == 60
    # state survives a reload
    ps2 = PaperSession(app, risk, store, hist, fwd)
    assert ps2.clock == ps.clock
