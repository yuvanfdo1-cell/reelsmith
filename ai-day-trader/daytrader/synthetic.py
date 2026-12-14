"""Deterministic SYNTHETIC OHLCV for the offline demo.

The generator switches between trending and choppy regimes. The trending
regimes are deliberate, so a trend-following baseline has something to find.
Results on this data say NOTHING about real markets.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from .market import in_session

SYMBOLS = {
    # symbol: (seed, start price, base volume, asset class, interval)
    "SYNTH-BTC": (11, 40000.0, 120.0, "crypto", timedelta(hours=1)),
    "SYNTH-ETH": (22, 2500.0, 900.0, "crypto", timedelta(hours=1)),
    "SYNTH-ILLQ": (33, 3.0, 20.0, "crypto", timedelta(hours=1)),
    "SYNTH-EQ": (44, 180.0, 40000.0, "equity", timedelta(minutes=30)),
}


def _timestamps(start: datetime, n: int, interval: timedelta, asset_class: str) -> list[datetime]:
    out, t = [], start
    while len(out) < n:
        if in_session(t, asset_class):
            out.append(t)
        t += interval
    return out


def generate(symbol: str, n_bars: int, start: datetime | None = None) -> pd.DataFrame:
    seed, p0, vol0, ac, iv = SYMBOLS[symbol]
    rng = np.random.default_rng(seed)
    start = start or datetime(2024, 1, 1, tzinfo=timezone.utc)
    ts = _timestamps(start, n_bars, iv, ac)
    sigma = 0.006 if ac == "crypto" else 0.003
    price, rows, drift, left = p0, [], 0.0, 0
    for t in ts:
        if left <= 0:   # new regime
            left = int(rng.integers(60, 240))
            drift = float(rng.choice([0.0, 0.0, 1.0, -1.0])) * sigma * rng.uniform(0.15, 0.35)
        left -= 1
        o = price * (1 + rng.normal(0, sigma * 0.15))
        c = o * np.exp(drift + rng.normal(0, sigma))
        h = max(o, c) * (1 + abs(rng.normal(0, sigma * 0.5)))
        lo = min(o, c) * (1 - abs(rng.normal(0, sigma * 0.5)))
        v = vol0 * rng.lognormal(0, 0.4)
        rows.append((t, o, h, lo, c, v))
        price = c
    df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
    for col in ["open", "high", "low", "close"]:
        df[col] = df[col].round(4 if p0 < 10 else 2)
    df["high"] = df[["open", "high", "close"]].max(axis=1)
    df["low"] = df[["open", "low", "close"]].min(axis=1)
    df["volume"] = df["volume"].round(3)
    return df


def to_csv_frame(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["timestamp"] = out["timestamp"].map(lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ"))
    return out


def write_samples(history_dir, forward_dir, history_bars: int = 2400, forward_bars: int = 400) -> None:
    """History and forward files come from ONE continuous series, split by time."""
    for sym, (_, _, _, ac, iv) in SYMBOLS.items():
        n_h = history_bars if ac == "crypto" else history_bars // 2
        n_f = forward_bars if ac == "crypto" else forward_bars // 2
        full = generate(sym, n_h + n_f)
        hist, fwd = full.iloc[:n_h], full.iloc[n_h:]
        if sym == "SYNTH-EQ":   # one deliberately missing candle, to show gap handling
            hist = hist.drop(index=hist.index[n_h // 2])
        to_csv_frame(hist).to_csv(history_dir / f"{sym}.csv", index=False)
        to_csv_frame(fwd).to_csv(forward_dir / f"{sym}.csv", index=False)
