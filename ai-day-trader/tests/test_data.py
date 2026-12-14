"""Timestamp and OHLCV validation."""
from datetime import timedelta

import pandas as pd
import pytest

from daytrader.data import DataError, validate_ohlcv

H = timedelta(hours=1)


def raw(ts, closes=None):
    closes = closes or [100 + i for i in range(len(ts))]
    return pd.DataFrame({"timestamp": ts, "open": closes, "high": [c + 1 for c in closes],
                         "low": [c - 1 for c in closes], "close": closes, "volume": [10] * len(ts)})


def test_utc_accepted_and_offsets_converted():
    df, q = validate_ohlcv(raw(["2024-01-01T00:00:00Z", "2024-01-01T02:00:00+01:00"]), H)
    assert str(df["timestamp"].dt.tz) == "UTC"
    assert df["timestamp"].iloc[1].hour == 1 and q.missing_candles == 0


def test_naive_timestamps_rejected_unless_assumed():
    r = raw(["2024-01-01 00:00", "2024-01-01 01:00"])
    with pytest.raises(DataError, match="timezone"):
        validate_ohlcv(r, H)
    _, q = validate_ohlcv(r, H, assume_utc=True)
    assert any("assumed" in w for w in q.warnings)


def test_exact_duplicates_dropped_conflicting_rejected():
    ts = ["2024-01-01T00:00:00Z", "2024-01-01T01:00:00Z", "2024-01-01T01:00:00Z"]
    df, q = validate_ohlcv(raw(ts, [100, 101, 101]), H)
    assert len(df) == 2 and q.duplicates_dropped == 1
    with pytest.raises(DataError, match="conflicting"):
        validate_ohlcv(raw(ts, [100, 101, 102]), H)


def test_unsorted_rows_sorted_with_warning():
    df, q = validate_ohlcv(raw(["2024-01-01T01:00:00Z", "2024-01-01T00:00:00Z"]), H)
    assert q.was_unsorted and df["timestamp"].is_monotonic_increasing


def test_missing_candles_reported_not_filled():
    df, q = validate_ohlcv(raw(["2024-01-01T00:00:00Z", "2024-01-01T01:00:00Z", "2024-01-01T04:00:00Z"]), H)
    assert len(df) == 3 and q.missing_candles == 2


def test_bad_ohlc_and_nan_rejected():
    r = raw(["2024-01-01T00:00:00Z"])
    r.loc[0, "high"] = 50
    with pytest.raises(DataError, match="inconsistent"):
        validate_ohlcv(r, H)
    r = raw(["2024-01-01T00:00:00Z"])
    r["close"] = r["close"].astype(object)
    r.loc[0, "close"] = "abc"
    with pytest.raises(DataError):
        validate_ohlcv(r, H)


def test_equity_overnight_and_weekend_not_gaps_and_off_session_dropped():
    m30 = timedelta(minutes=30)
    # Fri 15:30 NY (20:30 UTC in March before DST) then Mon 09:30 NY; plus a Saturday row
    ts = ["2024-03-01T20:30:00Z", "2024-03-02T15:00:00Z", "2024-03-04T14:30:00Z"]
    df, q = validate_ohlcv(raw(ts), m30, "equity")
    assert q.off_session_rows == 1 and q.missing_candles == 0 and len(df) == 2
