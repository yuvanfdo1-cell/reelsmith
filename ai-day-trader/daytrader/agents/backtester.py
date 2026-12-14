"""07 BACKTESTER: validate a frozen strategy version before any paper deployment.

- Chronological split by time: development | validation | holdout (last).
- Walk-forward on development+validation: pick from a small bounded grid on an
  expanding train window, then test on the next unseen window.
- Cost sensitivity on validation (fee and slippage multipliers).
- Holdout: evaluated once per (dataset, params). A dataset's holdout may be
  touched by at most N distinct parameter sets; after that it is "burned" and
  the verdict is BLOCKED until fresh data is used. This limits tuning on holdout.
- Verdict is mechanical; a PASS still needs human approval to go to paper mode.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timezone

import pandas as pd

from ..config import AppConfig, RiskConfig, StrategyParams
from ..data import fingerprint
from ..engine import Engine, SymbolData, prepare, run_engine
from ..market import parse_interval
from ..metrics import buy_and_hold_pct, segment_metrics
from ..schemas import BacktestReport, DataOrigin


def params_hash(p: StrategyParams) -> str:
    return hashlib.sha256(json.dumps(p.as_dict(), sort_keys=True).encode()).hexdigest()[:12]


def split_times(frames: dict[str, pd.DataFrame], dev: float, val: float) -> tuple:
    allts = sorted(set().union(*[set(df["timestamp"]) for df in frames.values()]))
    t0, t1 = allts[0], allts[-1]
    a = allts[int(len(allts) * dev)]
    b = allts[int(len(allts) * (dev + val))]
    return t0.to_pydatetime(), a.to_pydatetime(), b.to_pydatetime(), (t1 + pd.Timedelta(seconds=1)).to_pydatetime()


def _prep(frames, app: AppConfig, p: StrategyParams) -> dict[str, SymbolData]:
    return {s: prepare(s, df, app.watchlist[s], parse_interval(app.interval_for(s)), p, dict(app.scanner))
            for s, df in frames.items()}


def evaluate(frames, app: AppConfig, risk: RiskConfig, p: StrategyParams, version: str, origin: DataOrigin,
             start, end, cost_mult: float = 1.0, data=None, name: str = "segment"):
    data = data or _prep(frames, app, p)
    eng = Engine(risk, p, version, app.fee_bps * cost_mult, app.slippage_bps * cost_mult, origin,
                 record_signals=False)
    run_engine(data, eng, start, end)
    bench = buy_and_hold_pct(frames, start, end, app.fee_bps * cost_mult, app.slippage_bps * cost_mult)
    m = segment_metrics(name, start, end, risk.starting_equity, eng.pf.equity_curve, eng.pf.trades, bench)
    return m, eng


def _grid(p: StrategyParams, bounds: dict) -> list[StrategyParams]:
    out = []
    lo_f, hi_f = bounds.get("fast", [2, 1000])
    lo_s, hi_s = bounds.get("slow", [3, 1000])
    for f in (p.fast - 2, p.fast, p.fast + 2):
        for s in (p.slow - 5, p.slow, p.slow + 5):
            if lo_f <= f <= hi_f and lo_s <= s <= hi_s and f < s:
                out.append(replace(p, fast=f, slow=s))
    return out


def _curve(eng, n: int = 300) -> list[tuple[datetime, float]]:
    c = eng.pf.equity_curve
    step = max(1, len(c) // n)
    pts = c[::step] + ([c[-1]] if c and (len(c) - 1) % step else [])
    return [(t, round(e, 2)) for t, e, *_ in pts]


def walk_forward(frames, app, risk, p, version, origin, start, end, folds: int) -> list[dict]:
    allts = sorted(t for t in set().union(*[set(df["timestamp"]) for df in frames.values()])
                   if pd.Timestamp(start) <= t < pd.Timestamp(end))
    edges = [allts[int(len(allts) * k / (folds + 1))].to_pydatetime() for k in range(folds + 1)] + [end]
    grid = _grid(p, dict(app.bounds))
    prepared = {params_hash(g): _prep(frames, app, g) for g in grid}
    rows = []
    for k in range(1, folds + 1):
        tr_s, tr_e, te_s, te_e = edges[0], edges[k], edges[k], edges[k + 1]
        best, best_score = None, None
        for g in grid:
            m, _ = evaluate(frames, app, risk, g, version, origin, tr_s, tr_e, data=prepared[params_hash(g)])
            score = (m.expectancy or 0.0) if m.trade_count >= 3 else float("-inf")
            if best_score is None or score > best_score:
                best, best_score = g, score
        m, _ = evaluate(frames, app, risk, best, version, origin, te_s, te_e, data=prepared[params_hash(best)])
        rows.append({"fold": k, "train": f"{tr_s:%Y-%m-%d} to {tr_e:%Y-%m-%d}",
                     "test": f"{te_s:%Y-%m-%d} to {te_e:%Y-%m-%d}", "chosen_fast": best.fast,
                     "chosen_slow": best.slow, "chosen_equals_frozen": best.fast == p.fast and best.slow == p.slow,
                     "test_net_return_pct": round(m.net_return_pct, 3), "test_trades": m.trade_count,
                     "test_benchmark_pct": round(m.benchmark_return_pct, 3)})
    return rows


def validate(frames: dict[str, pd.DataFrame], app: AppConfig, risk: RiskConfig, p: StrategyParams, version: str,
             origin: DataOrigin, store=None, run_holdout: bool = True) -> BacktestReport:
    v = dict(app.validation)
    fp = fingerprint(frames)
    t0, a, b, t1 = split_times(frames, v["dev_fraction"], v["validation_fraction"])
    data = _prep(frames, app, p)
    warnings = ["Universe is the configured watchlist: survivorship bias is possible if delisted symbols are missing.",
                "Equity holidays and half days are not modelled."]
    if origin == DataOrigin.SYNTHETIC:
        warnings.insert(0, "SYNTHETIC data with deliberate trend regimes: results say nothing about real markets.")

    dev_m, dev_e = evaluate(frames, app, risk, p, version, origin, t0, a, data=data, name="development")
    val_m, val_e = evaluate(frames, app, risk, p, version, origin, a, b, data=data, name="validation")
    curves = {"development": _curve(dev_e), "validation": _curve(val_e)}
    segments = [dev_m, val_m]
    wf = walk_forward(frames, app, risk, p, version, origin, t0, b, int(v["walk_forward_folds"]))
    costs = []
    for mult in v["cost_multipliers"]:
        m, _ = evaluate(frames, app, risk, p, version, origin, a, b, cost_mult=mult, data=data)
        costs.append({"cost_multiplier": mult, "fee_bps": app.fee_bps * mult, "slippage_bps": app.slippage_bps * mult,
                      "net_return_pct": round(m.net_return_pct, 3), "trades": m.trade_count,
                      "expectancy": None if m.expectancy is None else round(m.expectancy, 3)})

    reasons, verdict, hold_m = [], "PASS", None
    ph = params_hash(p)
    holdout_done = False
    if run_holdout:
        uses = store.holdout_uses(fp) if store else []
        already = any(u["params_hash"] == ph for u in uses)
        if not already and len({u["params_hash"] for u in uses}) >= int(v["max_holdout_uses_per_dataset"]):
            verdict = "BLOCKED"
            reasons.append(f"holdout of dataset {fp} already used by {len(uses)} parameter sets; "
                           "get fresh data instead of tuning on it")
        else:
            if already:
                warnings.append("this exact parameter set already saw this holdout; result is a repeat, not new evidence")
            if store:
                store.register_holdout(fp, version, ph)
            hold_m, hold_e = evaluate(frames, app, risk, p, version, origin, b, t1, data=data, name="holdout")
            curves["holdout"] = _curve(hold_e)
            segments.append(hold_m)
            holdout_done = True
    else:
        verdict = "INCONCLUSIVE"
        reasons.append("holdout not evaluated")

    if verdict == "PASS":
        n = val_m.trade_count + (hold_m.trade_count if hold_m else 0)
        two_x = next((c for c in costs if c["cost_multiplier"] == 2.0), None)
        if n < int(v["min_trades"]):
            verdict = "INCONCLUSIVE"
            reasons.append(f"only {n} trades in validation+holdout (need {v['min_trades']})")
        else:
            if (val_m.expectancy or 0) <= 0:
                reasons.append(f"validation expectancy {val_m.expectancy or 0:.2f} <= 0")
            if val_m.net_return_pct <= 0:
                reasons.append(f"validation net return {val_m.net_return_pct:.2f}% <= 0")
            if two_x and two_x["net_return_pct"] <= 0:
                reasons.append(f"not robust to 2x costs ({two_x['net_return_pct']:.2f}%)")
            if hold_m and (hold_m.expectancy or 0) <= 0:
                reasons.append(f"holdout expectancy {hold_m.expectancy or 0:.2f} <= 0")
            if hold_m and hold_m.max_drawdown_pct > v["max_holdout_drawdown_pct"]:
                reasons.append(f"holdout drawdown {hold_m.max_drawdown_pct:.2f}% > {v['max_holdout_drawdown_pct']}%")
            if reasons:
                verdict = "FAIL"
        if verdict == "PASS":
            reasons.append("all mechanical checks passed; human review still required before paper trading")
    if hold_m and hold_m.net_return_pct < hold_m.benchmark_return_pct:
        warnings.append(f"holdout underperformed buy-and-hold ({hold_m.net_return_pct:.2f}% vs "
                        f"{hold_m.benchmark_return_pct:.2f}%)")

    return BacktestReport(strategy_version=version, params=p.as_dict(), origin=origin, dataset_fingerprint=fp,
                          created_utc=datetime.now(timezone.utc), segments=segments, walk_forward=wf,
                          cost_sensitivity=costs, holdout_evaluated=holdout_done,
                          equity_curves=curves, verdict=verdict,
                          verdict_reasons=reasons, warnings=warnings)
