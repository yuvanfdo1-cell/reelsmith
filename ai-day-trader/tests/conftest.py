from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from daytrader.config import RiskConfig, StrategyParams, load_risk
from daytrader.store import Store

UTC = timezone.utc
T0 = datetime(2024, 3, 4, 0, 0, tzinfo=UTC)   # a Monday


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    monkeypatch.setenv("DAYTRADER_DB", str(tmp_path / "test.db"))


@pytest.fixture
def risk() -> RiskConfig:
    return load_risk()


@pytest.fixture
def params() -> StrategyParams:
    return StrategyParams(name="sma_crossover", version_label="t", fast=3, slow=6, atr_period=3,
                          stop_atr_mult=2.0, target_atr_mult=4.0)


@pytest.fixture
def store(tmp_path) -> Store:
    return Store(tmp_path / "s.db")


def bars(closes, start=T0, step=timedelta(hours=1), spread=0.01, volume=1000.0) -> pd.DataFrame:
    rows, prev = [], closes[0]
    for i, c in enumerate(closes):
        o = prev
        rows.append({"timestamp": start + i * step, "open": o, "high": max(o, c) * (1 + spread),
                     "low": min(o, c) * (1 - spread), "close": c, "volume": volume})
        prev = c
    df = pd.DataFrame(rows)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    return df


def rng_closes(n=200, seed=1):
    r = np.random.default_rng(seed)
    return list(100 * np.exp(np.cumsum(r.normal(0, 0.01, n))))
