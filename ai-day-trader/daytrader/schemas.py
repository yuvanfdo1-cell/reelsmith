"""Strict input/output schemas for the eight roles.

Every role returns one of these models. Unknown fields are rejected
(extra="forbid") and models are frozen, so a role cannot quietly add or change
data after the fact. JSON written by a Claude Code subagent (manual workflow)
is checked against the same models by `validate_agent_output`.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _require_utc(v: datetime) -> datetime:
    if v.tzinfo is None or v.utcoffset() is None or v.utcoffset().total_seconds() != 0:
        raise ValueError("timestamp must be timezone-aware UTC")
    return v


class DataOrigin(str, Enum):
    SYNTHETIC = "SYNTHETIC"          # generated data, demo only
    HISTORICAL = "HISTORICAL"        # backtest on recorded market data
    FORWARD_PAPER = "FORWARD_PAPER"  # simulated trading on data arriving in real time


# ---------------------------------------------------------------- 01 SCANNER
class ScanItem(Strict):
    symbol: str
    asset_class: Literal["crypto", "equity"]
    passed: bool
    last_close: float | None
    avg_volume: float | None
    avg_dollar_volume: float | None
    last_candle_close_utc: datetime | None
    reasons: list[str] = Field(default_factory=list)


class ScanResult(Strict):
    role: Literal["scanner"] = "scanner"
    as_of_utc: datetime
    items: list[ScanItem]

    _utc = field_validator("as_of_utc")(_require_utc)

    @property
    def passed_symbols(self) -> list[str]:
        return [i.symbol for i in self.items if i.passed]


# ---------------------------------------------------------------- 02 ANALYST
class AnalystReport(Strict):
    role: Literal["analyst"] = "analyst"
    symbol: str
    as_of_utc: datetime
    last_completed_bar_utc: datetime   # open time of the newest completed candle
    last_close: float
    sma_fast: float | None
    sma_fast_prev: float | None
    sma_slow: float | None
    sma_slow_prev: float | None
    atr: float | None
    rsi: float | None
    structure: Literal["uptrend", "downtrend", "range", "insufficient_data"]
    bars_used: int
    gaps_in_lookback: int
    description: str

    _utc = field_validator("as_of_utc", "last_completed_bar_utc")(_require_utc)


# ---------------------------------------------------------------- 03 SENTIMENT
class Citation(Strict):
    source: str
    url: str
    published_utc: datetime
    title: str


class SentimentReport(Strict):
    role: Literal["sentiment"] = "sentiment"
    symbol: str
    as_of_utc: datetime
    status: Literal["ok", "abstain"]
    label: Literal["positive", "negative", "neutral", "mixed"] | None = None
    summary: str
    citations: list[Citation] = Field(default_factory=list)
    synthetic_sources: bool = False

    @model_validator(mode="after")
    def _cite_or_abstain(self) -> "SentimentReport":
        if self.status == "ok" and not self.citations:
            raise ValueError("a sentiment summary needs at least one citation; otherwise abstain")
        if self.status == "ok" and self.label is None:
            raise ValueError("status ok requires a label")
        for c in self.citations:
            if c.published_utc > self.as_of_utc:
                raise ValueError("citation published after as_of (look-ahead)")
        return self


# ---------------------------------------------------------------- 04 STRATEGIST
class Signal(Strict):
    role: Literal["strategist"] = "strategist"
    symbol: str
    as_of_utc: datetime                # decision time = close of the signal candle
    action: Literal["ENTER_LONG", "EXIT", "ABSTAIN"]
    entry_ref: float | None = None     # reference only; the fill is the NEXT bar's open
    stop: float | None = None
    target: float | None = None
    rationale: str
    strategy_version: str
    hypothetical: Literal[True] = True

    _utc = field_validator("as_of_utc")(_require_utc)

    @model_validator(mode="after")
    def _levels(self) -> "Signal":
        if self.action == "ENTER_LONG":
            if None in (self.entry_ref, self.stop, self.target):
                raise ValueError("ENTER_LONG needs entry_ref, stop and target")
        return self


# ---------------------------------------------------------------- 05 RISK
class RiskCheck(Strict):
    name: str
    passed: bool
    detail: str


class RiskDecision(Strict):
    role: Literal["risk"] = "risk"
    symbol: str
    as_of_utc: datetime
    action: str
    approved: bool
    quantity: float = 0.0
    checks: list[RiskCheck]
    reasons: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- 06 EXECUTOR
class Fill(Strict):
    symbol: str
    time_utc: datetime
    side: Literal["BUY", "SELL"]
    quantity: float
    price: float
    fee: float
    reason: str          # entry | stop | target | exit_signal | session_close | kill_switch
    simulated: Literal[True] = True


class ClosedTrade(Strict):
    symbol: str
    entry_time_utc: datetime
    exit_time_utc: datetime
    quantity: float
    entry_price: float
    exit_price: float
    fees: float
    gross_pnl: float
    net_pnl: float
    r_multiple: float | None
    exit_reason: str
    strategy_version: str
    origin: DataOrigin


# ---------------------------------------------------------------- 07 BACKTESTER
class SegmentMetrics(Strict):
    segment: str
    start_utc: datetime | None
    end_utc: datetime | None
    net_return_pct: float
    benchmark_return_pct: float
    max_drawdown_pct: float
    trade_count: int
    win_rate_pct: float | None
    expectancy: float | None          # mean net P&L per trade, account currency
    expectancy_r: float | None        # mean R multiple per trade
    profit_factor: float | None
    total_fees: float


class BacktestReport(Strict):
    role: Literal["backtester"] = "backtester"
    strategy_version: str
    params: dict
    origin: DataOrigin
    dataset_fingerprint: str
    created_utc: datetime
    segments: list[SegmentMetrics]
    walk_forward: list[dict]
    cost_sensitivity: list[dict]
    holdout_evaluated: bool
    equity_curves: dict[str, list[tuple[datetime, float]]] = Field(default_factory=dict)
    verdict: Literal["PASS", "FAIL", "INCONCLUSIVE", "BLOCKED"]
    verdict_reasons: list[str]
    warnings: list[str]


# ---------------------------------------------------------------- 08 REVIEWER
class ProposedChange(Strict):
    param: str
    current: float
    proposed: float
    hypothesis: str


class ReviewReport(Strict):
    role: Literal["reviewer"] = "reviewer"
    created_utc: datetime
    strategy_version: str
    trades_reviewed: int
    findings: list[str]
    weaknesses: list[str]
    proposals: list[ProposedChange]
    requires: list[str] = Field(
        default_factory=lambda: ["fresh backtest validation", "human approval"]
    )


ROLE_MODELS: dict[str, type[Strict]] = {
    "scanner": ScanResult,
    "analyst": AnalystReport,
    "sentiment": SentimentReport,
    "strategist": Signal,
    "risk": RiskDecision,
    "backtester": BacktestReport,
    "reviewer": ReviewReport,
}


def validate_agent_output(role: str, payload: dict | str) -> Strict:
    """Validate JSON produced by a model/subagent. Raises ValueError on anything off.

    Model output is untrusted: it must parse, match the role's schema exactly,
    and carry no extra fields. Callers should treat a ValueError as 'abstain'.
    """
    import json

    model = ROLE_MODELS.get(role)
    if model is None:
        raise ValueError(f"unknown role {role!r}; known: {sorted(ROLE_MODELS)}")
    if isinstance(payload, str):
        if len(payload) > 200_000:
            raise ValueError("payload too large")
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError as e:
            raise ValueError(f"not valid JSON: {e}") from e
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")
    try:
        return model.model_validate(payload)
    except Exception as e:  # pydantic.ValidationError
        raise ValueError(str(e)) from e
