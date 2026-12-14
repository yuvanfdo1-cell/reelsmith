"""Offline startup: the dashboard and CLI run with no network and no keys."""
from pathlib import Path

from streamlit.testing.v1 import AppTest

from daytrader.__main__ import main

APP = str(Path(__file__).resolve().parent.parent / "app.py")


def test_dashboard_starts_offline_and_steps():
    at = AppTest.from_file(APP, default_timeout=120).run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("PAPER ONLY" in m.value for m in at.markdown)
    step = next(b for b in at.button if b.label == "Step 1 bar")
    step.click().run()
    assert not at.exception, [e.value for e in at.exception]


def test_kill_switch_button_persists():
    at = AppTest.from_file(APP, default_timeout=120).run()
    next(b for b in at.button if b.label == "ENGAGE KILL SWITCH").click().run()
    assert not at.exception
    assert any("Kill switch: ON" in m.value for m in at.markdown)


def test_validate_output_cli(tmp_path):
    f = tmp_path / "x.json"
    f.write_text('{"role": "strategist", "symbol": "A", "as_of_utc": "2024-01-01T00:00:00Z", "action": "ABSTAIN",'
                 ' "rationale": "none", "strategy_version": "v1", "hypothetical": true}')
    assert main(["validate-output", "strategist", str(f)]) == 0
    f.write_text('{"role": "strategist", "action": "BUY_EVERYTHING"}')
    assert main(["validate-output", "strategist", str(f)]) == 1
