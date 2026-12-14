"""Market hours, intervals and candle completion.

Crypto trades 24/7. Equities use regular NYSE hours (09:30-16:00
America/New_York, Mon-Fri). Exchange holidays and half days are NOT modelled:
that is a known limitation, documented in the README.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

NY = ZoneInfo("America/New_York")
OPEN, CLOSE = time(9, 30), time(16, 0)

_UNITS = {"m": "minutes", "h": "hours", "d": "days"}


def parse_interval(s: str) -> timedelta:
    s = s.strip().lower()
    if len(s) < 2 or s[-1] not in _UNITS or not s[:-1].isdigit():
        raise ValueError(f"bad interval {s!r}; use e.g. 30m, 1h, 1d")
    return timedelta(**{_UNITS[s[-1]]: int(s[:-1])})


def session_bounds_utc(ts: datetime) -> tuple[datetime, datetime] | None:
    """Regular-session open/close (UTC) for the NY trading day containing ts, or None on weekends."""
    local = ts.astimezone(NY)
    if local.weekday() >= 5:
        return None
    o = datetime.combine(local.date(), OPEN, NY).astimezone(timezone.utc)
    c = datetime.combine(local.date(), CLOSE, NY).astimezone(timezone.utc)
    return o, c


def in_session(ts: datetime, asset_class: str) -> bool:
    if asset_class == "crypto":
        return True
    b = session_bounds_utc(ts)
    return b is not None and b[0] <= ts < b[1]


def candle_close(open_ts: datetime, interval: timedelta, asset_class: str) -> datetime:
    end = open_ts + interval
    if asset_class == "equity":
        b = session_bounds_utc(open_ts)
        if b is not None:
            end = min(end, b[1])
    return end


def completed(df: pd.DataFrame, now: datetime, interval: timedelta, asset_class: str) -> pd.DataFrame:
    """Only candles whose close time <= now. The forming candle is never used."""
    if df.empty:
        return df
    closes = df["timestamp"].map(lambda t: candle_close(t.to_pydatetime(), interval, asset_class))
    return df[closes <= now]


def minutes_to_session_close(ts: datetime) -> float | None:
    b = session_bounds_utc(ts)
    if b is None:
        return None
    return (b[1] - ts).total_seconds() / 60.0


def expected_gap(prev: datetime, nxt: datetime, interval: timedelta, asset_class: str) -> int:
    """Number of candles missing between prev and nxt, ignoring closed-market time."""
    if asset_class == "crypto":
        return max(0, round((nxt - prev) / interval) - 1)
    missing, t = 0, prev + interval
    while t < nxt:
        if in_session(t, asset_class):
            missing += 1
        t += interval
    return missing
