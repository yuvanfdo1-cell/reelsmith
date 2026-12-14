"""Approval gate, rollback, reviewer bounds, holdout guard and model-output validation."""
from dataclasses import replace

import pytest

from daytrader.agents import backtester, reviewer
from daytrader.config import load_app, load_risk, load_strategy
from daytrader.schemas import DataOrigin, ProposedChange, validate_agent_output
from daytrader.synthetic import generate


def test_only_validated_versions_can_be_approved_by_a_named_human(store):
    store.add_version("v1", {"fast": 1}, "config")
    with pytest.raises(PermissionError, match="validated"):
        store.approve("v1", "Ana", confirm=True)
    store.record_validation("v1", "PASS", 1)
    with pytest.raises(PermissionError):
        store.approve("v1", "Ana", confirm=False)
    with pytest.raises(PermissionError):
        store.approve("v1", "reviewer", confirm=True)
    store.approve("v1", "Ana", confirm=True)
    assert store.active_version()["label"] == "v1"


def test_failed_validation_cannot_be_approved(store):
    store.add_version("v1", {}, "config")
    store.record_validation("v1", "FAIL", 1)
    assert store.version("v1")["status"] == "rejected"
    with pytest.raises(PermissionError):
        store.approve("v1", "Ana", confirm=True)


def test_rollback_restores_previous_approved_version(store):
    for v in ("v1", "v2"):
        store.add_version(v, {}, "config")
        store.record_validation(v, "PASS", 1)
        store.approve(v, "Ana", confirm=True)
    assert store.active_version()["label"] == "v2"
    with pytest.raises(PermissionError):
        store.rollback("Ana", confirm=False)
    assert store.rollback("Ana", confirm=True)["label"] == "v1"
    assert store.version("v2")["status"] == "retired"
    assert store.rollback("Ana", confirm=True) is None
    assert store.active_version() is None


def test_reviewer_proposals_must_stay_in_bounds():
    p, bounds = load_strategy()
    ok = reviewer.apply_proposals(p, [ProposedChange(param="slow", current=30, proposed=40, hypothesis="h")], bounds)
    assert ok.slow == 40 and isinstance(ok.slow, int)
    with pytest.raises(ValueError, match="bounds"):
        reviewer.apply_proposals(p, [ProposedChange(param="slow", current=30, proposed=500, hypothesis="h")], bounds)
    with pytest.raises(ValueError, match="tunable"):
        reviewer.apply_proposals(p, [ProposedChange(param="max_drawdown_pct", current=1, proposed=2,
                                                    hypothesis="h")], bounds)


def test_holdout_is_limited_per_dataset(store):
    app, risk = load_app(), load_risk()
    app = replace(app, validation=dict(app.validation) | {"walk_forward_folds": 2, "max_holdout_uses_per_dataset": 2})
    frames = {"SYNTH-BTC": generate("SYNTH-BTC", 900)}
    app = replace(app, watchlist={"SYNTH-BTC": "crypto"})
    base, _ = load_strategy()
    verdicts = []
    for slow in (30, 35, 40):
        p = replace(base, slow=slow)
        verdicts.append(backtester.validate(frames, app, risk, p, f"s{slow}", DataOrigin.SYNTHETIC, store).verdict)
    assert verdicts[2] == "BLOCKED" and "BLOCKED" not in verdicts[:2]
    # re-running an already-seen parameter set is allowed but flagged as a repeat
    again = backtester.validate(frames, app, risk, base, "s30", DataOrigin.SYNTHETIC, store)
    assert again.verdict != "BLOCKED" and any("repeat" in w for w in again.warnings)


def test_model_output_validation_rejects_bad_payloads():
    good = {"role": "sentiment", "symbol": "X", "as_of_utc": "2024-01-02T00:00:00Z", "status": "abstain",
            "summary": "none"}
    assert validate_agent_output("sentiment", good)
    with pytest.raises(ValueError):
        validate_agent_output("sentiment", good | {"extra": "field"})
    with pytest.raises(ValueError, match="citation"):
        validate_agent_output("sentiment", good | {"status": "ok", "label": "positive"})
    with pytest.raises(ValueError, match="look-ahead"):
        validate_agent_output("sentiment", good | {"status": "ok", "label": "positive", "citations": [
            {"source": "s", "url": "https://x", "published_utc": "2024-02-01T00:00:00Z", "title": "t"}]})
    with pytest.raises(ValueError, match="JSON"):
        validate_agent_output("strategist", "{not json")
    with pytest.raises(ValueError):
        validate_agent_output("strategist", {"role": "strategist", "symbol": "X", "as_of_utc": "2024-01-01T00:00:00",
                                             "action": "ABSTAIN", "rationale": "", "strategy_version": "v"})
