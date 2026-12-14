"""06 EXECUTOR: simulated fills only. There is no live order code anywhere.

Assumptions (all configurable through fee_bps / slippage_bps):
- Orders approved at a candle's close fill at the NEXT candle's open, plus
  adverse slippage, plus fees on notional.
- Stops are NOT guaranteed: if the bar opens below the stop we fill at the open
  (gap), otherwise at the stop; both minus slippage.
- Targets fill at the target (or a better open). If one bar touches both stop
  and target we assume the stop came first (conservative).
- An entry is cancelled if the next open is already at/below the stop, at/above
  the target, or the
  cash no longer covers it (gap); both are recorded as rejections.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime

from ..schemas import ClosedTrade, DataOrigin, Fill


@dataclass
class Position:
    symbol: str
    qty: float
    entry_price: float
    entry_time: datetime
    entry_fee: float
    stop: float
    target: float
    risk_per_unit: float
    strategy_version: str
    asset_class: str
    entered_bar: datetime


@dataclass
class Order:
    symbol: str
    side: str            # BUY or SELL
    qty: float
    created_utc: datetime
    reason: str
    stop: float | None = None
    target: float | None = None
    strategy_version: str = ""
    asset_class: str = "crypto"


@dataclass
class Rejection:
    time_utc: datetime
    symbol: str
    stage: str            # risk | execution
    reason: str


@dataclass
class Portfolio:
    cash: float
    origin: DataOrigin
    positions: dict = field(default_factory=dict)
    pending: list = field(default_factory=list)
    last_price: dict = field(default_factory=dict)
    peak_equity: float = 0.0
    day: str | None = None
    day_start_equity: float = 0.0
    halted_drawdown: bool = False
    halted_daily: bool = False
    fills: list = field(default_factory=list)
    trades: list = field(default_factory=list)
    rejections: list = field(default_factory=list)
    equity_curve: list = field(default_factory=list)   # (time, equity, cash, gross)

    def __post_init__(self) -> None:
        self.peak_equity = self.peak_equity or self.cash
        self.day_start_equity = self.day_start_equity or self.cash

    # -- valuation
    def gross(self) -> float:
        return sum(p.qty * self.last_price.get(s, p.entry_price) for s, p in self.positions.items())

    def equity(self) -> float:
        return self.cash + self.gross()


class Executor:
    def __init__(self, pf: Portfolio, fee_bps: float, slip_bps: float):
        self.pf, self.fee, self.slip = pf, fee_bps / 1e4, slip_bps / 1e4

    # -- orders
    def queue(self, order: Order) -> None:
        self.pf.pending.append(order)

    def cancel_entries(self, now: datetime, why: str) -> None:
        keep = []
        for o in self.pf.pending:
            if o.side == "BUY":
                self.pf.rejections.append(Rejection(now, o.symbol, "execution", f"entry cancelled: {why}"))
            else:
                keep.append(o)
        self.pf.pending = keep

    def _fill(self, sym, t, side, qty, price, reason) -> Fill:
        f = Fill(symbol=sym, time_utc=t, side=side, quantity=qty, price=price, fee=qty * price * self.fee,
                 reason=reason)
        self.pf.fills.append(f)
        return f

    def _close(self, pos: Position, t: datetime, raw_price: float, reason: str, apply_slip: bool) -> None:
        price = raw_price * (1 - self.slip) if apply_slip else raw_price
        f = self._fill(pos.symbol, t, "SELL", pos.qty, price, reason)
        self.pf.cash += pos.qty * price - f.fee
        gross = (price - pos.entry_price) * pos.qty
        fees = pos.entry_fee + f.fee
        net = gross - fees
        r = net / (pos.risk_per_unit * pos.qty) if pos.risk_per_unit > 0 else None
        self.pf.trades.append(ClosedTrade(
            symbol=pos.symbol, entry_time_utc=pos.entry_time, exit_time_utc=t, quantity=pos.qty,
            entry_price=pos.entry_price, exit_price=price, fees=fees, gross_pnl=gross, net_pnl=net, r_multiple=r,
            exit_reason=reason, strategy_version=pos.strategy_version, origin=self.pf.origin))
        del self.pf.positions[pos.symbol]

    # -- bar processing
    def on_bar(self, sym: str, ts: datetime, o: float, h: float, lo: float, c: float,
               close_time: datetime, is_session_last: bool, flatten_at_close: bool) -> None:
        pf = self.pf
        # 1) pending orders fill at this bar's open
        still = []
        for od in pf.pending:
            if od.symbol != sym:
                still.append(od)
                continue
            if od.side == "SELL":
                pos = pf.positions.get(sym)
                if pos:
                    self._close(pos, ts, o, od.reason, apply_slip=True)
                continue
            px = o * (1 + self.slip)
            cost = od.qty * px * (1 + self.fee)
            if o <= od.stop:
                pf.rejections.append(Rejection(ts, sym, "execution", f"opened at {o:.6g}, at/below stop {od.stop:.6g}"))
            elif o >= od.target:
                pf.rejections.append(Rejection(ts, sym, "execution", f"opened at {o:.6g}, at/above target {od.target:.6g}"))
            elif cost > pf.cash + 1e-9:
                pf.rejections.append(Rejection(ts, sym, "execution", f"cash {pf.cash:,.2f} < cost {cost:,.2f} after gap"))
            else:
                f = self._fill(sym, ts, "BUY", od.qty, px, "entry")
                pf.cash -= od.qty * px + f.fee
                rpu = (px - od.stop) + px * self.fee + od.stop * (self.fee + self.slip)
                pf.positions[sym] = Position(sym, od.qty, px, ts, f.fee, od.stop, od.target, rpu,
                                             od.strategy_version, od.asset_class, entered_bar=ts)
        pf.pending = still

        # 2) intrabar stop / target (stop first if both touched)
        pos = pf.positions.get(sym)
        if pos:
            first_bar = pos.entered_bar == ts
            ref_open = pos.entry_price if first_bar else o
            if lo <= pos.stop:
                gap = (not first_bar) and o < pos.stop
                self._close(pos, ts, o if gap else pos.stop, "stop_gap" if gap else "stop", apply_slip=True)
            elif h >= pos.target:
                px = max(ref_open, pos.target) if not first_bar else pos.target
                self._close(pos, ts, px, "target", apply_slip=False)
        # 3) equities: flatten at the session's last bar
        pos = pf.positions.get(sym)
        if pos and pos.asset_class == "equity" and is_session_last and flatten_at_close:
            self._close(pos, close_time, c, "session_close", apply_slip=True)
        pf.last_price[sym] = c

    def force_close_all(self, t: datetime, reason: str) -> None:
        for pos in list(self.pf.positions.values()):
            self._close(pos, t, self.pf.last_price.get(pos.symbol, pos.entry_price), reason, apply_slip=True)


def portfolio_to_dict(pf: Portfolio) -> dict:
    """JSON-friendly snapshot (for paper sessions persisted in SQLite)."""
    def conv(x):
        if isinstance(x, datetime):
            return {"__dt__": x.isoformat()}
        if hasattr(x, "model_dump"):
            return {"__model__": type(x).__name__, "v": x.model_dump(mode="json")}
        if hasattr(x, "__dataclass_fields__"):
            return {"__dc__": type(x).__name__, "v": {k: conv(v) for k, v in asdict(x).items()}}
        if isinstance(x, dict):
            return {k: conv(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [conv(v) for v in x]
        if isinstance(x, DataOrigin):
            return x.value
        return x
    return {
        "cash": pf.cash, "origin": pf.origin.value,
        "positions": {k: conv(v) for k, v in pf.positions.items()},
        "pending": [conv(o) for o in pf.pending], "last_price": dict(pf.last_price),
        "peak_equity": pf.peak_equity, "day": pf.day, "day_start_equity": pf.day_start_equity,
        "halted_drawdown": pf.halted_drawdown, "halted_daily": pf.halted_daily,
    }


def portfolio_from_dict(d: dict) -> Portfolio:
    from datetime import datetime as _dt

    def dt(v):
        return _dt.fromisoformat(v["__dt__"]) if isinstance(v, dict) and "__dt__" in v else v

    def dc(cls, v):
        return cls(**{k: dt(x) for k, x in v["v"].items()})
    pf = Portfolio(cash=d["cash"], origin=DataOrigin(d["origin"]))
    pf.positions = {k: dc(Position, v) for k, v in d["positions"].items()}
    pf.pending = [dc(Order, v) for v in d["pending"]]
    pf.last_price = dict(d["last_price"])
    pf.peak_equity, pf.day, pf.day_start_equity = d["peak_equity"], d["day"], d["day_start_equity"]
    pf.halted_drawdown, pf.halted_daily = d["halted_drawdown"], d["halted_daily"]
    return pf
