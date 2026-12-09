"""Toss Securities domestic-stock REST adapter (official OpenAPI v1)."""
from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import quote
from uuid import uuid4

import requests

from Daily_bot.models import Fill, HogaLevel, HogaSnapshot, OrderResult, Position
from Daily_bot.utils import RateLimiter

KST = timezone(timedelta(hours=9))
BASE_URL = "https://openapi.tossinvest.com"


def _integer(value):
    return int(Decimal(str(value)))


def _price(value):
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _timestamp(value):
    return datetime.fromisoformat(value).astimezone(KST).replace(tzinfo=None)


class TossClient:
    def __init__(self, *, is_real_trade: bool | None = None):
        self.client_id = os.getenv("TOSS_CLIENT_ID", "")
        self.client_secret = os.getenv("TOSS_CLIENT_SECRET", "")
        self.account_seq = os.getenv("TOSS_ACCOUNT_SEQ", "")
        self.is_real_trade = (os.getenv("is_real_trade", "true").lower().strip() in
                              {"1", "true", "yes", "y", "on"} if is_real_trade is None else is_real_trade)
        self.session = requests.Session()
        self.access_token = None
        self._expires_at = 0.0
        self._limiter = RateLimiter(3)

    def auth(self) -> str:
        if self.access_token and time.monotonic() < self._expires_at:
            return self.access_token
        if not self.client_id or not self.client_secret:
            raise RuntimeError("TOSS_CLIENT_ID and TOSS_CLIENT_SECRET are required")
        if self.is_real_trade and not self.account_seq.isdigit():
            raise RuntimeError("TOSS_ACCOUNT_SEQ is required for order execution")
        response = self.session.post(BASE_URL + "/oauth2/token", data={
            "grant_type": "client_credentials", "client_id": self.client_id,
            "client_secret": self.client_secret,
        }, timeout=10)
        response.raise_for_status()
        token = response.json()
        self.access_token = token["access_token"]
        self._expires_at = time.monotonic() + max(0, int(token["expires_in"]) - 60)
        return self.access_token

    def _request(self, method, path, *, account=False, **kwargs):
        headers = {"Authorization": "Bearer " + self.auth()}
        if account:
            if not self.account_seq.isdigit():
                raise RuntimeError("TOSS_ACCOUNT_SEQ is required for account requests")
            headers["X-Tossinvest-Account"] = self.account_seq
        self._limiter.wait()
        # Never automatically retry POST: an ambiguous timeout may already have placed an order.
        response = self.session.request(method, BASE_URL + path, headers=headers, timeout=10, **kwargs)
        if response.status_code == 401:
            self.access_token = None
        response.raise_for_status()
        return response.json()["result"]

    def get_20hoga(self, ticker, *, best_effort=False):
        book = self._request("GET", "/api/v1/orderbook", params={"symbol": ticker})
        prices = self._request("GET", "/api/v1/prices", params={"symbols": ticker})
        price = next(p for p in prices if p["symbol"] == ticker)
        if not book.get("timestamp") or price.get("lastPrice") is None:
            raise ValueError("Toss quote has no market data")
        if book["currency"] != "KRW" or price["currency"] != "KRW":
            raise ValueError("Toss adapter supports KRW stocks only")
        def levels(side, reverse):
            return sorted([HogaLevel(_integer(r["price"]), _integer(r["volume"]))
                           for r in book[side] if _integer(r["price"]) > 0],
                          key=lambda x: x.price, reverse=reverse)
        return HogaSnapshot(ticker, _integer(price["lastPrice"]), levels("bids", True),
                            levels("asks", False), _timestamp(book["timestamp"]), book)

    def _submit(self, ticker, side, quantity, price=None):
        if not self.is_real_trade:
            return OrderResult("", ticker, side, quantity, price, "BLOCKED_BY_IS_REAL_TRADE")
        if len(ticker) != 6 or not ticker.isalnum() or quantity <= 0 or (price is not None and price <= 0):
            raise ValueError("Invalid domestic stock order")
        payload = {"symbol": ticker, "side": side, "quantity": str(quantity),
                   "orderType": "MARKET" if price is None else "LIMIT", "clientOrderId": uuid4().hex}
        if price is not None:
            payload["price"] = str(price)
        result = self._request("POST", "/api/v1/orders", account=True, json=payload)
        order_id = result["orderId"]
        if not order_id:
            raise RuntimeError("Toss order response missing orderId")
        return OrderResult(order_id, ticker, side, quantity, price, raw=result)

    def buy_limit(self, ticker, quantity, price):
        return self._submit(ticker, "BUY", quantity, price)

    def buy_market(self, ticker, quantity):
        return self._submit(ticker, "BUY", quantity)

    def sell_limit(self, ticker, quantity, price):
        return self._submit(ticker, "SELL", quantity, price)

    def sell_market(self, ticker, quantity):
        return self._submit(ticker, "SELL", quantity)

    def cancel_order(self, order_id, ticker="", quantity=0):
        if self.is_real_trade:
            self._request("POST", "/api/v1/orders/" + quote(order_id, safe="") + "/cancel",
                          account=True, json={})

    def get_positions(self):
        result = self._request("GET", "/api/v1/holdings", account=True)
        return [Position(r["symbol"], _integer(r["quantity"]), _price(r["averagePurchasePrice"]), r)
                for r in result["items"] if r["currency"] == "KRW" and _integer(r["quantity"]) > 0]

    def get_orderable_cash(self):
        result = self._request("GET", "/api/v1/buying-power", account=True, params={"currency": "KRW"})
        if result["currency"] != "KRW":
            raise ValueError("Unexpected buying-power currency")
        return _integer(result["cashBuyingPower"])

    def _orders(self, status, ticker="", *, today=False):
        params = {"status": status, "limit": 100}
        if ticker:
            params["symbol"] = ticker
        if today:
            params["from"] = params["to"] = datetime.now(KST).date().isoformat()
        seen = set()
        while True:
            page = self._request("GET", "/api/v1/orders", account=True, params=params.copy())
            yield from (r for r in page["orders"] if r["currency"] == "KRW")
            if not page["hasNext"]:
                return
            cursor = page["nextCursor"]
            if not cursor or cursor in seen:
                raise RuntimeError("Invalid Toss order history cursor")
            seen.add(cursor)
            params["cursor"] = cursor

    def get_open_orders(self):
        return [{"order_id": r["orderId"], "ticker": r["symbol"], "side": r["side"],
                 "remaining_qty": max(0, _integer(r["quantity"]) - _integer(r["execution"]["filledQuantity"])),
                 "price": _integer(r["price"]) if r.get("price") else 0, "raw": r}
                for r in self._orders("OPEN")]

    def get_order_status(self, order_id, ticker="", side=""):
        return self._request("GET", "/api/v1/orders/" + quote(order_id, safe=""), account=True)

    @staticmethod
    def _fill(row):
        execution = row["execution"]
        qty = _integer(execution["filledQuantity"])
        if qty <= 0:
            return None
        return Fill(row["orderId"], row["symbol"], qty, _price(execution["averageFilledPrice"]),
                    _timestamp(execution["filledAt"]), row)

    def get_order_fill(self, order_id, ticker="", side=""):
        if not order_id:
            return None
        row = self.get_order_status(order_id)
        if row["currency"] != "KRW" or (ticker and row["symbol"] != ticker) or (side and row["side"] != side):
            raise ValueError("Toss order identity mismatch")
        return self._fill(row)

    def get_buy_fill(self, order_id):
        return self.get_order_fill(order_id, side="BUY")

    def get_grouped_fills(self, ticker="", sell_tp="0"):
        result = {}
        for status in ("OPEN", "CLOSED"):
            for row in self._orders(status, ticker, today=(status == "CLOSED")):
                if sell_tp == "1" and row["side"] != "SELL" or sell_tp == "2" and row["side"] != "BUY":
                    continue
                fill = self._fill(row)
                if fill and fill.filled_at.date() == datetime.now(KST).date():
                    old = result.get(fill.order_id)
                    if old is None or fill.quantity >= old[0].quantity:
                        result[fill.order_id] = (fill, row["side"])
        return sorted(result.values(), key=lambda item: (item[0].filled_at, item[0].order_id))

    def wait_buy_filled(self, order_id, expected_quantity=None, timeout_seconds=30, *, on_pending=None):
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            fill = self.get_buy_fill(order_id)
            if fill and (expected_quantity is None or fill.quantity >= expected_quantity):
                return fill
            if on_pending:
                on_pending()
            time.sleep(min(2, max(0, deadline - time.monotonic())))
        return None

    def wait_until_no_position(self, timeout_seconds=60):
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            if not self.get_positions():
                return True
            time.sleep(2)
        return False
