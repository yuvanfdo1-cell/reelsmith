"""Optional PUBLIC market data (read-only). Never used for orders.

CCXT public OHLCV needs no API key. It is disabled by default
(config/app.toml [feeds] ccxt_enabled). Calls are capped per UTC day and
retried a bounded number of times. Anything unexpected raises FeedError and
the caller pauses for that symbol (fail closed).

Stocks: there is deliberately no built-in broker or data client. To add an
authorized provider such as Alpaca *market data*, implement `fetch_ohlcv`
with keys read from environment variables (see .env.example) and never
touch trading endpoints.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pandas as pd

from .data import validate_ohlcv


class FeedError(RuntimeError):
    pass


def ccxt_ohlcv(symbol: str, timeframe: str, interval: timedelta, settings: dict, store, limit: int = 200) -> pd.DataFrame:
    if not settings.get("ccxt_enabled"):
        raise FeedError("CCXT feed disabled in config/app.toml")
    try:
        import ccxt  # optional dependency
    except ImportError as e:
        raise FeedError("ccxt not installed: python -m pip install ccxt") from e
    ex_cls = getattr(ccxt, str(settings.get("ccxt_exchange", "")), None)
    if ex_cls is None:
        raise FeedError(f"unknown exchange {settings.get('ccxt_exchange')!r}")
    ex = ex_cls({"enableRateLimit": True, "timeout": int(settings.get("timeout_seconds", 10)) * 1000})
    last = None
    for attempt in range(int(settings.get("max_retries", 2)) + 1):
        if not store.take_api_call(int(settings.get("max_api_calls_per_day", 500))):
            raise FeedError("daily API call budget used up")
        try:
            rows = ex.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit)   # public endpoint
            break
        except Exception as e:  # network or exchange error
            last = e
            time.sleep(min(2 ** attempt, 8))
    else:
        raise FeedError(f"fetch failed: {last!r}")
    df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True).map(lambda t: t.isoformat())
    out, _ = validate_ohlcv(df, interval, "crypto")
    return out
