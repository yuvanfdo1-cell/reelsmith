"""01 SCANNER: filter the watchlist by liquidity, volume and price, using completed candles only."""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd

from ..market import candle_close, completed
from ..schemas import ScanItem, ScanResult


def scan(frames: dict[str, pd.DataFrame], watchlist: dict[str, str], intervals: dict[str, timedelta],
         now: datetime, settings: dict) -> ScanResult:
    items = []
    n = int(settings["lookback_bars"])
    for sym, ac in watchlist.items():
        df = frames.get(sym)
        if df is None or df.empty:
            items.append(ScanItem(symbol=sym, asset_class=ac, passed=False, last_close=None, avg_volume=None,
                                  avg_dollar_volume=None, last_candle_close_utc=None,
                                  reasons=["no data loaded (fail closed)"]))
            continue
        iv = intervals[sym]
        done = completed(df, now, iv, ac).tail(n)
        if len(done) < n:
            items.append(ScanItem(symbol=sym, asset_class=ac, passed=False, last_close=None, avg_volume=None,
                                  avg_dollar_volume=None, last_candle_close_utc=None,
                                  reasons=[f"only {len(done)} completed bars; need {n}"]))
            continue
        avg_v = float(done["volume"].mean())
        avg_dv = float((done["volume"] * done["close"]).mean())
        last = float(done["close"].iloc[-1])
        reasons = []
        if avg_v < settings["min_avg_volume"]:
            reasons.append(f"avg volume {avg_v:,.0f} < {settings['min_avg_volume']:,.0f}")
        if avg_dv < settings["min_avg_dollar_volume"]:
            reasons.append(f"avg $ volume {avg_dv:,.0f} < {settings['min_avg_dollar_volume']:,.0f}")
        if last < settings["min_price"]:
            reasons.append(f"price {last} < {settings['min_price']}")
        items.append(ScanItem(
            symbol=sym, asset_class=ac, passed=not reasons, last_close=last, avg_volume=avg_v,
            avg_dollar_volume=avg_dv,
            last_candle_close_utc=candle_close(done["timestamp"].iloc[-1].to_pydatetime(), iv, ac),
            reasons=reasons or ["passed liquidity, volume and price filters"]))
    return ScanResult(as_of_utc=now, items=items)
