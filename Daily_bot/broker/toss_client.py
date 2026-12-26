"""Toss Securities domestic-stock REST adapter (official OpenAPI v1)."""
from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import quote
from uuid import uuid4

import requests

from Daily_bot.models import Candidate, Fill, HogaLevel, HogaSnapshot, OrderResult, Position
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

    def get_ranked_opening_universe(self, sources, min_market_cap_krw, min_trading_value_krw, *, deadline):
        """Toss market turnover ranking cannot be filtered by symbols or paginated.

        Reject an unproven full-market result by default. Explicit opt-in permits
        the narrower top-100 universe; it never uses yesterday's turnover.
        """
        from Daily_bot.strategy.session_universe import now_kst

        def check_deadline():
            if now_kst() >= deadline:
                raise TimeoutError("Toss opening universe deadline exceeded")

        check_deadline()
        allowed = {sources.upper()} if isinstance(sources, str) else {s.upper() for s in sources}
        if not allowed or not allowed <= {"KOSPI", "KOSDAQ"}:
            raise ValueError("Toss opening universe supports KOSPI/KOSDAQ only")
        ranking = self._request("GET", "/api/v1/rankings", params={
            "type": "MARKET_TRADING_AMOUNT", "marketCountry": "KR",
            "duration": "realtime", "count": 100})
        ranked_at = ranking.get("rankedAt")
        now = now_kst()
        if not ranked_at or not timedelta(0) <= now - _timestamp(ranked_at) <= timedelta(minutes=2):
            raise RuntimeError("Toss turnover ranking missing or stale")
        rows = ranking["rankings"]
        if not rows or len(rows) > 100:
            raise RuntimeError("Toss ranking empty or malformed")
        amounts = [_integer(row["tradingAmount"]) for row in rows]
        if any(amount < 0 for amount in amounts) or amounts != sorted(amounts, reverse=True):
            raise RuntimeError("Toss turnover ranking is not descending")
        # The API may omit rows when quotes fail. Only an explicit opt-in allows
        # trading on an unproven subset. Even 100 results may omit tied stocks.
        partial_allowed = os.getenv("TOSS_ALLOW_TOP100_UNIVERSE", "false").strip().lower() == "true"
        if len(rows) < 100 or amounts[-1] >= min_trading_value_krw:
            if not partial_allowed:
                raise RuntimeError("Toss top-100 ranking cannot establish full threshold coverage")
            print("Toss opening universe: explicitly permitted incomplete top-100 ranking", flush=True)
        eligible = [row for row, amount in zip(rows, amounts) if amount >= min_trading_value_krw]
        if not eligible:
            return {}
        symbols = [row["symbol"] for row in eligible]
        if len(set(symbols)) != len(symbols):
            raise RuntimeError("Duplicate Toss ranking symbol")
        check_deadline()
        metadata = self._request("GET", "/api/v1/stocks", params={"symbols": ",".join(symbols)})
        infos = {info["symbol"]: info for info in metadata}
        if set(infos) != set(symbols):
            raise RuntimeError("Incomplete Toss stock metadata")
        candidates = {}
        for row in eligible:
            ticker = row["symbol"]
            info = infos[ticker]
            if row["currency"] != "KRW" or info["currency"] != "KRW" or info["market"] not in allowed:
                continue
            if info["status"] != "ACTIVE" or info["securityType"] not in {"STOCK", "FOREIGN_STOCK", "DEPOSITARY_RECEIPT"}:
                continue
            detail = info.get("koreanMarketDetail") or {}
            if detail.get("krxTradingSuspended") or detail.get("liquidationTrading"):
                continue
            price = _integer(row["price"]["lastPrice"])
            prev_close = _integer(row["price"]["basePrice"])
            shares = _integer(info["sharesOutstanding"])
            if price <= 0 or prev_close <= 0 or shares <= 0:
                raise RuntimeError("Invalid Toss price/share count")
            market_cap = price * shares
            if market_cap >= min_market_cap_krw:
                candidates[ticker] = Candidate(ticker=ticker, name=info["name"], price=price,
                    prev_close_price=prev_close, market_cap=market_cap,
                    trading_value=_integer(row["tradingAmount"]), trend_ok=True,
                    prev_day_change_percent=(price / prev_close - 1) * 100)
        check_deadline()
        return candidates

    def get_opening_universe(self, sources, min_market_cap_krw, min_trading_value_krw, *, deadline):
        """Cap-first selection with sector-wide daily turnover, not a top-100 cutoff.

        Sector results contain ordinary shares only and no per-row timestamp.
        Compare them with fresh market rankings and reject unresolved coverage.
        Explicit top-100 permission can use the narrower ranking adapter instead.
        """
        from Daily_bot.strategy.session_universe import now_kst

        def check():
            if now_kst() >= deadline:
                raise TimeoutError("Toss opening universe deadline exceeded")

        def call(path, params=None):
            check()
            return self._request("GET", path, params=params or {})

        def batches(items):
            for start in range(0, len(items), 200):
                yield items[start:start+200]

        def fresh_rank():
            result = call("/api/v1/rankings", {"type":"MARKET_TRADING_AMOUNT",
                "marketCountry":"KR", "duration":"realtime", "count":100})
            at = result.get("rankedAt")
            if not at or not timedelta(0) <= now_kst()-_timestamp(at) <= timedelta(minutes=2):
                raise RuntimeError("Toss market ranking missing or stale")
            rows = result["rankings"]
            values = [_integer(row["tradingAmount"]) for row in rows]
            if not values or len(values)>100 or values != sorted(values,reverse=True):
                raise RuntimeError("Invalid market ranking")
            return {row["symbol"]:row for row in rows}, values

        sources = [sources] if isinstance(sources,str) else list(sources)
        if not sources or any(m.upper() not in {"KOSPI","KOSDAQ"} for m in sources):
            raise ValueError("Toss opening universe supports KOSPI/KOSDAQ only")
        listed = {}
        for i, market in enumerate(sources):
            if i: time.sleep(1.05)  # STOCK_ALL has a one-request-per-second limit.
            rows = call("/api/v1/stocks/all", {"market":market.upper(),"status":"ACTIVE"})
            if not rows:
                raise RuntimeError("Empty Toss market listing")
            for row in rows:
                if row["securityType"] in {"STOCK","FOREIGN_STOCK","DEPOSITARY_RECEIPT","REIT"}:
                    listed[row["symbol"]] = row
        eligible = {}
        today = now_kst().date()
        for symbols in batches(sorted(listed)):
            infos = {r["symbol"]:r for r in call("/api/v1/stocks", {"symbols":",".join(symbols)})}
            if set(infos) != set(symbols):
                raise RuntimeError("Incomplete stock metadata")
            valid = {}
            for ticker, info in infos.items():
                detail = info.get("koreanMarketDetail") or {}
                if info["currency"] != "KRW" or info["status"] != "ACTIVE" or detail.get("krxTradingSuspended") or detail.get("liquidationTrading"):
                    continue
                shares = _integer(info["sharesOutstanding"])
                if shares<=0:
                    raise RuntimeError("Missing listed share count")
                valid[ticker] = (info, shares)
            if not valid: continue
            quotes = {r["symbol"]:r for r in call("/api/v1/prices", {"symbols":",".join(valid)})}
            if set(quotes) != set(valid):
                raise RuntimeError("Incomplete market price batch")
            for ticker,(info,shares) in valid.items():
                row = quotes[ticker]
                if row["currency"]!="KRW":
                    raise RuntimeError("Invalid currency")
                price = _integer(row["lastPrice"])
                at = _timestamp(row["timestamp"])
                if at.date()!=today:
                    continue  # No same-day price update; do not substitute previous-day quote.
                if at>now_kst() or price<=0:
                    raise RuntimeError("Invalid current price")
                if price*shares>=min_market_cap_krw:
                    eligible[ticker]=(info,price,shares)
        if not eligible:
            return {}

        before, _ = fresh_rank()
        roots = [str(r["sectorId"]) for r in call("/api/v1/sectors")["sectors"] if r["depth"]==0]
        if not roots:
            raise RuntimeError("Empty Toss sector catalog")
        amounts={}
        for sector_id in roots:
            for row in call("/api/v1/sectors/"+quote(sector_id,safe="")+"/stocks", {"marketCountry":"KR"})["stocks"]:
                ticker=row["symbol"]
                if ticker not in eligible or row["currency"]!="KRW" or row.get("tradingAmount") is None:
                    continue
                value=_integer(row["tradingAmount"])
                if value<0:
                    raise RuntimeError("Negative sector turnover")
                amounts[ticker]=max(value,amounts.get(ticker,0))
        after, rank_values=fresh_rank()
        overlap=set(before)&set(after)&set(amounts)
        if not overlap:
            raise RuntimeError("Cannot verify sector turnover against fresh market ranking")
        for ticker in overlap:
            low=_integer(before[ticker]["tradingAmount"])
            high=_integer(after[ticker]["tradingAmount"])
            if not low<=amounts[ticker]<=high:
                raise RuntimeError("Sector turnover not consistent with fresh ranking; no new buys")
        # Rank also supplies exact turnover for omitted sector constituents.
        full_cutoff=len(rank_values)==100 and rank_values[-1]<min_trading_value_krw
        unresolved=[]
        for ticker in eligible:
            if ticker in after:
                amounts[ticker]=_integer(after[ticker]["tradingAmount"])
            elif ticker not in amounts and not full_cutoff:
                unresolved.append(ticker)
        if unresolved:
            if os.getenv("TOSS_ALLOW_TOP100_UNIVERSE","false").strip().lower()=="true":
                return self.get_ranked_opening_universe(sources,min_market_cap_krw,min_trading_value_krw,deadline=deadline)
            raise RuntimeError(f"Toss sector coverage unresolved for {len(unresolved)} cap-qualified stocks")

        candidates={}
        for ticker,(info,price,shares) in eligible.items():
            amount=amounts.get(ticker,0)
            if amount<min_trading_value_krw:
                continue
            if ticker in after:
                price=_integer(after[ticker]["price"]["lastPrice"])
                previous=_integer(after[ticker]["price"]["basePrice"])
            else:
                # Previous close is for reference only, never the cap/turnover filter.
                boundary=datetime.combine(today,datetime.min.time(),tzinfo=KST)-timedelta(seconds=1)
                candles=call("/api/v1/candles", {"symbol":ticker,"interval":"1d","count":1,
                    "before":boundary.isoformat(),"adjusted":"false"})["candles"]
                if not candles or _timestamp(candles[0]["timestamp"]).date()>=today:
                    raise RuntimeError("Missing actual previous close")
                previous=_integer(candles[0]["closePrice"])
            cap=price*shares
            if cap<min_market_cap_krw or previous<=0:
                continue
            candidates[ticker]=Candidate(ticker=ticker,name=info["name"],price=price,
                prev_close_price=previous,market_cap=cap,trading_value=amount,trend_ok=True,
                prev_day_change_percent=(price/previous-1)*100)
        check()
        return candidates

    def get_accounts(self):
        return self._request("GET", "/api/v1/accounts")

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
        return [Position(r["symbol"], _integer(r["quantity"]), _price(r["averagePurchasePrice"]), {**r, "cur_prc": r.get("lastPrice")})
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
        if row["orderId"] != order_id or row["currency"] != "KRW" or (ticker and row["symbol"] != ticker) or (side and row["side"] != side):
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
