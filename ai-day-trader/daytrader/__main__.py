"""Command line: python -m daytrader <command>

  sample            regenerate the SYNTHETIC sample CSVs
  backtest          validate the baseline (or --version LABEL) and record the report
  validate-output   check a subagent's JSON:  validate-output ROLE FILE
  demo              headless end-to-end demo: backtest, then 50 paper replay steps (if approved)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .agents.backtester import validate
from .config import ROOT, StrategyParams, load_app, load_risk, load_strategy
from .loader import load_dir
from .schemas import DataOrigin, validate_agent_output
from .store import Store


def ensure_baseline(store: Store) -> str:
    p, _ = load_strategy()
    if store.version(p.version_label) is None:
        store.add_version(p.version_label, p.as_dict(), created_by="config", notes="educational baseline")
    return p.version_label


def cmd_backtest(args) -> int:
    app, risk = load_app(), load_risk()
    store = Store(app.db_path)
    label = args.version or ensure_baseline(store)
    v = store.version(label)
    if v is None:
        print(f"unknown version {label}")
        return 2
    p = StrategyParams(name="sma_crossover", version_label=label, **v["params"])
    frames, _, errors = load_dir(app, app.history_dir)
    for s, e in errors.items():
        print(f"[data] {s}: {e} (excluded)")
    origin = DataOrigin.SYNTHETIC if all(s.startswith("SYNTH") for s in frames) else DataOrigin.HISTORICAL
    rep = validate(frames, app, risk, p, label, origin, store)
    rid = store.save_report(rep)
    if rep.verdict != "BLOCKED":
        store.record_validation(label, rep.verdict, rid)
    print(f"report #{rid}  [{rep.origin.value}]  verdict: {rep.verdict}")
    for r in rep.verdict_reasons:
        print("  -", r)
    for s in rep.segments:
        print(f"  {s.segment:12s} net {s.net_return_pct:+7.2f}%  bench {s.benchmark_return_pct:+7.2f}%  "
              f"maxDD {s.max_drawdown_pct:5.2f}%  trades {s.trade_count:3d}  "
              f"win {s.win_rate_pct if s.win_rate_pct is None else round(s.win_rate_pct, 1)}%  "
              f"exp {None if s.expectancy is None else round(s.expectancy, 2)}")
    for w in rep.warnings:
        print("  ! ", w)
    return 0


def cmd_validate_output(args) -> int:
    try:
        obj = validate_agent_output(args.role, Path(args.file).read_text(encoding="utf-8"))
    except (ValueError, OSError) as e:
        print(f"INVALID -> treat as abstain. {e}")
        return 1
    print("VALID", type(obj).__name__)
    return 0


def cmd_sample(_args) -> int:
    from .synthetic import write_samples
    app = load_app()
    write_samples(app.history_dir, app.forward_dir)
    print(f"wrote SYNTHETIC samples to {app.history_dir} and {app.forward_dir}")
    return 0


def cmd_demo(args) -> int:
    from .paper import PaperSession
    cmd_backtest(argparse.Namespace(version=None))
    app, risk = load_app(), load_risk()
    store = Store(app.db_path)
    active = store.active_version()
    print("active approved version:", active["label"] if active else "none (entries will be vetoed)")
    hist, _, _ = load_dir(app, app.history_dir)
    fwd, _, _ = load_dir(app, app.forward_dir)
    ps = PaperSession(app, risk, store, hist, fwd)
    for _ in range(args.steps):
        out = ps.step(active)
        if out.get("done"):
            break
    trades = store.journal(ps.session, "trade")
    rej = store.journal(ps.session, "rejection")
    print(f"[SYNTHETIC paper replay] clock {ps.clock}  closed trades {len(trades)}  rejections {len(rej)}  "
          f"cash {ps.pf.cash:,.2f}  open {list(ps.pf.positions)}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="daytrader", description="AI Day Trader (paper only)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backtest")
    b.add_argument("--version")
    v = sub.add_parser("validate-output")
    v.add_argument("role")
    v.add_argument("file")
    sub.add_parser("sample")
    d = sub.add_parser("demo")
    d.add_argument("--steps", type=int, default=50)
    args = ap.parse_args(argv)
    return {"backtest": cmd_backtest, "validate-output": cmd_validate_output, "sample": cmd_sample,
            "demo": cmd_demo}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
