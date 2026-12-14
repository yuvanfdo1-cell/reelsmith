"""OHLCV loading and validation.

Rules (fail closed):
- Columns: timestamp, open, high, low, close, volume.
- Timestamps must be UTC. Naive timestamps are rejected unless assume_utc=True,
  in which case a warning is recorded.
- Exact duplicate rows are dropped with a warning. Two rows with the same
  timestamp but different values are an error: we cannot know which is right.
- Out-of-order rows are sorted, with a warning.
- OHLC must be consistent (low <= open/close <= high, volume >= 0, no NaN).
- Missing candles are reported, never filled with invented prices.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from .market import expected_gap, in_session

REQUIRED = ["timestamp", "open", "high", "low", "close", "volume"]


class DataError(ValueError):
    pass


@dataclass
class DataQuality:
    rows: int = 0
    duplicates_dropped: int = 0
    was_unsorted: bool = False
    missing_candles: int = 0
    gap_locations: list[str] = field(default_factory=list)
    off_session_rows: int = 0
    warnings: list[str] = field(default_factory=list)


def validate_ohlcv(raw: pd.DataFrame, interval: timedelta, asset_class: str = "crypto",
                   assume_utc: bool = False) -> tuple[pd.DataFrame, DataQuality]:
    q = DataQuality()
    missing_cols = [c for c in REQUIRED if c not in raw.columns]
    if missing_cols:
        raise DataError(f"missing columns: {missing_cols}")
    df = raw[REQUIRED].copy()
    if df.empty:
        raise DataError("no rows")

    ts_raw = df["timestamp"].astype(str).str.strip()
    aware = ts_raw.str.contains(r"(?:Z|[+-]\d{2}:?\d{2})$", regex=True)
    if aware.any() and not aware.all():
        raise DataError("some timestamps have a timezone and some do not")
    try:
        if aware.all():
            parsed = pd.to_datetime(ts_raw, format="ISO8601", utc=True)
        else:
            if not assume_utc:
                raise DataError("timestamps have no timezone; write them as UTC (e.g. 2024-01-01T00:00:00Z)")
            parsed = pd.to_datetime(ts_raw, format="ISO8601").dt.tz_localize("UTC")
            q.warnings.append("naive timestamps were assumed to be UTC")
    except (ValueError, TypeError) as e:
        if isinstance(e, DataError):
            raise
        raise DataError(f"unparseable timestamp: {e}") from e
    df["timestamp"] = parsed

    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    if df[REQUIRED[1:]].isna().any().any():
        raise DataError("non-numeric or missing OHLCV values")
    if not np.isfinite(df[REQUIRED[1:]].to_numpy()).all():
        raise DataError("infinite OHLCV values")

    if not df["timestamp"].is_monotonic_increasing:
        q.was_unsorted = True
        q.warnings.append("rows were out of order and have been sorted")
        df = df.sort_values("timestamp", kind="stable")

    exact = df.duplicated(keep="first")
    if exact.any():
        q.duplicates_dropped = int(exact.sum())
        q.warnings.append(f"dropped {q.duplicates_dropped} exact duplicate row(s)")
        df = df[~exact]
    if df["timestamp"].duplicated().any():
        bad = df.loc[df["timestamp"].duplicated(keep=False), "timestamp"].iloc[0]
        raise DataError(f"conflicting rows share timestamp {bad.isoformat()}")

    bad_ohlc = (
        (df["low"] > df[["open", "close"]].min(axis=1))
        | (df["high"] < df[["open", "close"]].max(axis=1))
        | (df["low"] <= 0)
        | (df["volume"] < 0)
    )
    if bad_ohlc.any():
        raise DataError(f"inconsistent OHLC at {df.loc[bad_ohlc, 'timestamp'].iloc[0].isoformat()}")

    off = ~df["timestamp"].map(lambda t: in_session(t.to_pydatetime(), asset_class))
    if off.any():
        q.off_session_rows = int(off.sum())
        q.warnings.append(f"dropped {q.off_session_rows} row(s) outside regular session hours")
        df = df[~off]

    ts = df["timestamp"].tolist()
    for a, b in zip(ts, ts[1:]):
        n = expected_gap(a.to_pydatetime(), b.to_pydatetime(), interval, asset_class)
        if n:
            q.missing_candles += n
            q.gap_locations.append(f"{n} missing after {a.isoformat()}")
    if q.missing_candles:
        q.warnings.append(f"{q.missing_candles} missing candle(s); not filled")

    df = df.reset_index(drop=True)
    q.rows = len(df)
    return df, q


def load_csv(path: Path, interval: timedelta, asset_class: str = "crypto",
             assume_utc: bool = False) -> tuple[pd.DataFrame, DataQuality]:
    try:
        raw = pd.read_csv(path, dtype={"timestamp": str})
    except Exception as e:
        raise DataError(f"cannot read {path}: {e}") from e
    return validate_ohlcv(raw, interval, asset_class, assume_utc)


def gap_flags(df: pd.DataFrame, interval: timedelta, asset_class: str) -> pd.Series:
    """Per row: number of candles missing immediately before this row."""
    ts = df["timestamp"].tolist()
    out = [0]
    for a, b in zip(ts, ts[1:]):
        out.append(expected_gap(a.to_pydatetime(), b.to_pydatetime(), interval, asset_class))
    return pd.Series(out, index=df.index)


def fingerprint(frames: dict[str, pd.DataFrame]) -> str:
    h = hashlib.sha256()
    for sym in sorted(frames):
        h.update(sym.encode())
        h.update(pd.util.hash_pandas_object(frames[sym], index=False).values.tobytes())
    return h.hexdigest()[:16]
