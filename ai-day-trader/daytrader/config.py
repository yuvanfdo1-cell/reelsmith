"""Load human-edited TOML settings into frozen objects.

Risk settings are immutable at runtime: `RiskConfig` is a frozen dataclass, and
no code path writes config/risk.toml. If a file is missing or invalid we raise,
and the app refuses to trade (fail closed).
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class RiskConfig:
    starting_equity: float
    max_risk_per_trade_pct: float
    max_position_pct: float
    max_gross_exposure_pct: float
    max_open_positions: int
    max_drawdown_pct: float
    daily_loss_limit_pct: float
    leverage_allowed: bool
    allow_short: bool
    min_reward_risk: float
    max_stale_bars: float
    max_gaps_in_lookback: int
    no_entries_last_minutes: int
    flatten_equities_at_close: bool

    def __post_init__(self) -> None:
        if self.starting_equity <= 0:
            raise ConfigError("starting_equity must be > 0")
        for name in ("max_risk_per_trade_pct", "max_position_pct", "max_gross_exposure_pct",
                     "max_drawdown_pct", "daily_loss_limit_pct"):
            v = getattr(self, name)
            if not (0 < v <= 100):
                raise ConfigError(f"{name} must be in (0, 100], got {v}")
        if self.leverage_allowed:
            raise ConfigError("leverage_allowed=true is not supported in this build")
        if self.allow_short:
            raise ConfigError("allow_short=true is not supported in this build")
        if self.max_open_positions < 1:
            raise ConfigError("max_open_positions must be >= 1")


@dataclass(frozen=True)
class StrategyParams:
    name: str
    version_label: str
    fast: int
    slow: int
    atr_period: int
    stop_atr_mult: float
    target_atr_mult: float

    def __post_init__(self) -> None:
        if not (1 < self.fast < self.slow):
            raise ConfigError("need 1 < fast < slow")
        if self.atr_period < 2 or self.stop_atr_mult <= 0 or self.target_atr_mult <= 0:
            raise ConfigError("invalid ATR settings")

    def as_dict(self) -> dict:
        return {"fast": self.fast, "slow": self.slow, "atr_period": self.atr_period,
                "stop_atr_mult": self.stop_atr_mult, "target_atr_mult": self.target_atr_mult}

    @property
    def lookback(self) -> int:
        return max(self.slow, self.atr_period) + 1


@dataclass(frozen=True)
class AppConfig:
    interval: str
    history_dir: Path
    forward_dir: Path
    news_dir: Path
    db_path: Path
    watchlist: MappingProxyType
    intervals: MappingProxyType
    scanner: MappingProxyType
    fee_bps: float
    slippage_bps: float
    validation: MappingProxyType
    feeds: MappingProxyType
    bounds: MappingProxyType = field(default_factory=lambda: MappingProxyType({}))

    def interval_for(self, symbol: str) -> str:
        return self.intervals.get(symbol, self.interval)


def _read(path: Path) -> dict:
    if not path.exists():
        raise ConfigError(f"missing config file: {path}")
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"invalid TOML in {path}: {e}") from e


def load_risk(path: Path | None = None) -> RiskConfig:
    raw = _read(path or CONFIG_DIR / "risk.toml")
    try:
        return RiskConfig(**raw)
    except TypeError as e:
        raise ConfigError(f"risk.toml fields wrong: {e}") from e


def load_strategy(path: Path | None = None) -> tuple[StrategyParams, dict]:
    raw = _read(path or CONFIG_DIR / "strategy_baseline.toml")
    bounds = raw.pop("bounds", {})
    try:
        return StrategyParams(**raw), bounds
    except TypeError as e:
        raise ConfigError(f"strategy file fields wrong: {e}") from e


def load_app(path: Path | None = None, root: Path = ROOT) -> AppConfig:
    raw = _read(path or CONFIG_DIR / "app.toml")
    try:
        d, ex = raw["data"], raw["execution"]
        _, bounds = load_strategy()
        return AppConfig(
            interval=d["interval"],
            history_dir=root / d["history_dir"],
            forward_dir=root / d["forward_dir"],
            news_dir=root / d["news_dir"],
            db_path=Path(os.environ["DAYTRADER_DB"]) if os.environ.get("DAYTRADER_DB") else root / d["db_path"],
            watchlist=MappingProxyType(dict(raw["watchlist"])),
            intervals=MappingProxyType(dict(raw.get("intervals", {}))),
            scanner=MappingProxyType(dict(raw["scanner"])),
            fee_bps=float(ex["fee_bps"]),
            slippage_bps=float(ex["slippage_bps"]),
            validation=MappingProxyType(dict(raw["validation"])),
            feeds=MappingProxyType(dict(raw.get("feeds", {}))),
            bounds=MappingProxyType(bounds),
        )
    except KeyError as e:
        raise ConfigError(f"app.toml missing key {e}") from e
