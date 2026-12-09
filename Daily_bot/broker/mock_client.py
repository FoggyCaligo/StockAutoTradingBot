from __future__ import annotations

from uuid import uuid4
import random
from datetime import datetime

from Daily_bot.models import Fill, HogaLevel, HogaSnapshot, OrderResult, Position
from Daily_bot.utils import get_tick_size


class MockKiwoomClient:
    """Dry-run mock broker for development without real orders."""

    is_real_trade = False

    def __init__(self):
        self.positions: dict[str, Position] = {}
        self.open_orders: dict[str, OrderResult] = {}
        self.sell_fills: dict[str, Fill] = {}
        self.buy_fills: dict[str, Fill] = {}
        self.orderable_cash: int = 10_000_000
        self.last_buy_order: OrderResult | None = None

    def auth(self) -> str:
        return "mock-token"

    def get_20hoga(self, ticker: str, *, best_effort: bool = False) -> HogaSnapshot:
        base = random.randrange(5000, 100000, 50)
        tick = get_tick_size(base)
        bids = [HogaLevel(base - tick * i, random.randint(100, 3000)) for i in range(1, 21)]
        asks = [HogaLevel(base + tick * i, random.randint(100, 3000)) for i in range(1, 21)]
        return HogaSnapshot(ticker=ticker, current_price=base, bids=bids, asks=asks, captured_at=datetime.now())

    def buy_limit(self, ticker: str, quantity: int, price: int) -> OrderResult:
        oid = f"MOCK-BUY-{uuid4().hex}"
        if quantity <= 0 or price <= 0 or quantity * price > self.orderable_cash:
            raise ValueError("Invalid mock buy or insufficient cash")
        previous = self.positions.get(ticker)
        old_qty = previous.quantity if previous else 0
        old_amount = old_qty * previous.avg_price if previous else 0
        self.positions[ticker] = Position(ticker, old_qty + quantity, (old_amount + quantity * price) // (old_qty + quantity))
        self.orderable_cash -= quantity * price
        self.buy_fills[oid] = Fill(oid, ticker, quantity, price)
        order = OrderResult(order_id=oid, ticker=ticker, side="BUY", quantity=quantity, price=price, status="FILLED")
        self.last_buy_order = order
        return order

    def buy_market(self, ticker: str, quantity: int) -> OrderResult:
        return self.buy_limit(ticker, quantity, self.get_20hoga(ticker).current_price)

    def sell_limit(self, ticker: str, quantity: int, price: int) -> OrderResult:
        oid = f"MOCK-SELL-{uuid4().hex}"
        return self._sell(oid, ticker, quantity, price)

    def sell_market(self, ticker: str, quantity: int) -> OrderResult:
        oid = f"MOCK-MARKET-SELL-{uuid4().hex}"
        return self._sell(oid, ticker, quantity, self.get_20hoga(ticker).current_price)

    def _sell(self, oid, ticker, quantity, price):
        position = self.positions.get(ticker)
        if not position or quantity <= 0 or quantity > position.quantity or price <= 0:
            raise ValueError("Invalid mock sell")
        position.quantity -= quantity
        if not position.quantity:
            self.positions.pop(ticker)
        self.orderable_cash += quantity * price
        self.sell_fills[oid] = Fill(oid, ticker, quantity, price)
        return OrderResult(oid, ticker, "SELL", quantity, price, "FILLED")

    def cancel_order(self, order_id: str, ticker: str = "", quantity: int = 0) -> None:
        self.open_orders.pop(order_id, None)

    def wait_until_order_cancelled(self, order_id: str, timeout_seconds: int = 30) -> bool:
        return order_id not in self.open_orders

    def wait_until_no_position(self, timeout_seconds: int = 60) -> bool:
        return not self.positions

    def get_positions(self) -> list[Position]:
        return list(self.positions.values())

    def get_orderable_cash(self) -> int:
        return self.orderable_cash

    def get_open_orders(self) -> list[dict]:
        return [o.__dict__ for o in self.open_orders.values()]

    def wait_buy_filled(
        self,
        order_id: str,
        expected_quantity: int | None = None,
        timeout_seconds: int = 30,
        *, on_pending=None,
    ) -> Fill | None:
        fill = self.buy_fills.get(order_id)
        return fill if fill and (expected_quantity is None or fill.quantity >= expected_quantity) else None

    def get_buy_fill(self, order_id: str) -> Fill | None:
        return self.buy_fills.get(order_id)

    def get_order_fill(self, order_id: str, ticker: str = "", side: str = "") -> Fill | None:
        return self.buy_fills.get(order_id) or self.sell_fills.get(order_id)

    def get_grouped_fills(self, ticker="", sell_tp="0"):
        return sorted(
            [(f, side) for side, fills in (("BUY", self.buy_fills), ("SELL", self.sell_fills))
             for f in fills.values() if (not ticker or ticker == f.ticker)
             and (sell_tp == "0" or sell_tp == ("2" if side == "BUY" else "1"))],
            key=lambda item: item[0].filled_at,
        )
