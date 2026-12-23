from __future__ import annotations

import os
import re
import time
import json
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv

from Daily_bot.models import Candidate, Fill, HogaLevel, HogaSnapshot, OrderResult, Position
from Daily_bot.utils import RateLimiter


class KiwoomClient:
    """Kiwoom REST client aligned to official endpoint/field names."""

    TOKEN_PATH = "/oauth2/token"
    DOMESTIC_ORDER_PATH = "/api/dostk/ordr"
    DOMESTIC_ACCOUNT_PATH = "/api/dostk/acnt"
    DOMESTIC_MARKET_COND_PATH = "/api/dostk/mrkcond"

    TR_KA10004_HOGA = "ka10004"
    TR_KT10000_BUY = "kt10000"
    TR_KT10001_SELL = "kt10001"
    TR_KT10003_CANCEL = "kt10003"
    TR_KT00001_CASH = "kt00001"
    TR_KT00018_POSITIONS = "kt00018"
    TR_KA10075_OPEN_ORDERS = "ka10075"
    TR_KA10076_FILLS = "ka10076"
    REQUEST_MAX_ATTEMPTS = 4
    AUTH_MAX_ATTEMPTS = 3

    def __init__(self, base_url: str | None = None, *, is_real_trade: bool | None = None):
        load_dotenv()
        self.base_url = base_url or os.getenv("KIWOOM_BASE_URL", "https://api.kiwoom.com")
        self.app_key = os.environ.get("KIWOOM_APP_KEY", "")
        self.app_secret = os.environ.get("KIWOOM_APP_SECRET", "")
        self.account_no = os.environ.get("KIWOOM_ACCOUNT_NO", "")
        self.default_dmst_stex_tp = os.environ.get("KIWOOM_DMST_STEX_TP", "KRX")
        self.default_stex_tp = os.environ.get("KIWOOM_STEX_TP", "1")  # 0:통합, 1:KRX, 2:NXT
        self.default_qry_tp = os.environ.get("KIWOOM_QRY_TP", "1")  # 1:합산, 2:개별

        self.access_token: str | None = None
        self.session = requests.Session()
        self._limiter = RateLimiter(min(5, int(os.getenv("KIWOOM_RATE_LIMIT_PER_SECOND", "5"))))
        self._is_mock_server = urlparse(self.base_url).hostname == "mockapi.kiwoom.com"
        self._last_tr_request_at: dict[str, float] = {}
        self._last_market_request_at: float | None = None
        self._last_orderable_cash_log_signature = ""
        self.is_real_trade = (
            self._parse_bool_env("is_real_trade", default=True)
            if is_real_trade is None else is_real_trade
        )

    @staticmethod
    def _parse_bool_env(name: str, default: bool = False) -> bool:
        raw = os.getenv(name)
        if raw is None:
            return default
        normalized = raw.strip().lower()
        if normalized in {"1", "true", "yes", "y", "on"}:
            return True
        if normalized in {"0", "false", "no", "n", "off", ""}:
            return False
        print(f"Invalid {name}={raw!r}; disabling trade.")
        return False

    def _trade_blocked_order(self, ticker: str, side: str, quantity: int, price: int | None = None) -> OrderResult:
        order_id = f"BLOCKED-{side}-{ticker}-{int(time.time() * 1000)}"
        print(
            "Real trade API request blocked by is_real_trade=false: "
            f"side={side} ticker={ticker} quantity={quantity} price={price or 0}"
        )
        return OrderResult(
            order_id=order_id,
            ticker=ticker,
            side=side,
            quantity=quantity,
            price=price,
            status="BLOCKED_BY_IS_REAL_TRADE",
            raw={"is_real_trade": False, "blocked": True},
        )

    def auth(self) -> str:
        if not self.app_key or not self.app_secret:
            raise RuntimeError("Kiwoom credentials are not configured. Set KIWOOM_APP_KEY and KIWOOM_APP_SECRET.")

        url = self._build_url(self.TOKEN_PATH)
        payload = {
            "grant_type": "client_credentials",
            "appkey": self.app_key,
            "secretkey": self.app_secret,
        }
        headers = {"Content-Type": "application/json;charset=UTF-8"}

        last_exc: Exception | None = None
        for attempt in range(1, self.AUTH_MAX_ATTEMPTS + 1):
            try:
                response = self.session.post(url, json=payload, headers=headers, timeout=20)
                response.raise_for_status()
                body = response.json()
                token = self._extract_value(body, ["token", "access_token", "accessToken", "ACCESS_TOKEN"])
                if not token:
                    raise RuntimeError(f"Failed to obtain Kiwoom access token: {body}")

                self.access_token = token
                return token
            except requests.exceptions.RequestException as exc:
                last_exc = exc
                if attempt >= self.AUTH_MAX_ATTEMPTS:
                    raise
                time.sleep(min(2.0, 0.5 * attempt))
            except Exception as exc:
                last_exc = exc
                if attempt >= self.AUTH_MAX_ATTEMPTS:
                    raise
                time.sleep(min(2.0, 0.5 * attempt))

        if last_exc is not None:
            raise last_exc
        raise RuntimeError("Unknown Kiwoom authentication failure.")

    def _build_url(self, path: str) -> str:
        normalized = path if path.startswith("/") else f"/{path}"
        return f"{self.base_url.rstrip('/')}{normalized}"

    def _headers(self, api_id: str, cont_yn: str = "N", next_key: str = "") -> dict[str, str]:
        if not self.access_token:
            raise RuntimeError("Call auth() before API requests.")
        return {
            "authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json;charset=UTF-8",
            "api-id": api_id,
            "cont-yn": cont_yn,
            "next-key": next_key,
        }

    def _request(
        self,
        method: str,
        path: str,
        api_id: str,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        cont_yn: str = "N",
        next_key: str = "",
    ) -> dict[str, Any]:
        response = self._request_response(
            method=method,
            path=path,
            api_id=api_id,
            params=params,
            json=json,
            cont_yn=cont_yn,
            next_key=next_key,
        )
        return response.json()

    def _request_response(
        self,
        method: str,
        path: str,
        api_id: str,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        cont_yn: str = "N",
        next_key: str = "",
        *,
        timeout: float = 30.0,
        retry: bool = True,
    ) -> requests.Response:
        url = self._build_url(path)
        last_exc: Exception | None = None
        max_attempts = self.REQUEST_MAX_ATTEMPTS if retry else 1
        for attempt in range(1, max_attempts + 1):
            # Official TR-specific exceptions also apply to pagination/retries.
            # kt00018: 1/sec; mock server: each domestic TR is limited to 1/sec.
            interval = 1.0 if self._is_mock_server or api_id == self.TR_KT00018_POSITIONS else 0.0
            previous = self._last_tr_request_at.get(api_id)
            not_before = previous + interval if previous is not None and interval else None
            # Temporary Kiwoom domestic quote/chart cap (2026-12-09).
            market_request = path in {self.DOMESTIC_MARKET_COND_PATH, "/api/dostk/chart", "/api/dostk/rkinfo", "/api/dostk/stkinfo"} or api_id == self.TR_KA10004_HOGA
            if market_request and self._last_market_request_at is not None:
                market_ready = self._last_market_request_at + 0.35
                not_before = max(not_before or 0.0, market_ready)
            self._limiter.wait(not_before=not_before)
            requested_at = time.monotonic()
            self._last_tr_request_at[api_id] = requested_at
            if market_request:
                self._last_market_request_at = requested_at
            try:
                response = self.session.request(
                    method,
                    url,
                    headers=self._headers(api_id=api_id, cont_yn=cont_yn, next_key=next_key),
                    params=params,
                    json=json,
                    timeout=timeout,
                )
                if response.status_code in {401, 403} and attempt < max_attempts:
                    self.auth()
                    time.sleep(min(3.0, 0.5 * attempt))
                    continue
                if response.status_code in {429, 500, 502, 503, 504} and attempt < max_attempts:
                    time.sleep(min(3.0, 0.5 * attempt))
                    continue
                response.raise_for_status()
                return response
            except requests.exceptions.RequestException as exc:
                last_exc = exc
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                if status_code in {401, 403} and attempt < max_attempts:
                    self.auth()
                    time.sleep(min(3.0, 0.5 * attempt))
                    continue
                if attempt >= max_attempts:
                    raise
                time.sleep(min(3.0, 0.5 * attempt))
            except Exception as exc:
                last_exc = exc
                if attempt >= max_attempts:
                    raise
                time.sleep(min(3.0, 0.5 * attempt))
        if last_exc is not None:
            raise last_exc
        raise RuntimeError(f"Unknown request failure: {method} {url}")

    def get_opening_universe(self, sources, min_market_cap_krw, min_trading_value_krw, *, deadline):
        """KRX-only current trading-value rankings joined to listed share counts.

        ka10099 provides static share counts and actual previous close; ka10032
        provides live price and accumulated trading amount (million KRW).
        Pagination is mandatory unless the descending turnover falls below the
        threshold. Never use the previous-day ranking/price as a fallback.
        """
        from Daily_bot.strategy.session_universe import now_kst

        def integer(value):
            return int(str(value).replace(",", "").strip())

        def pages(path, tr, payload, key):
            cont, next_key = "N", ""
            seen = set()
            while True:
                if now_kst() >= deadline:
                    raise TimeoutError("Opening universe scan deadline exceeded")
                response = self._request_response(
                    "POST", path, tr, json=payload, cont_yn=cont,
                    next_key=next_key, timeout=5, retry=False,
                )
                raw = response.json()
                if str(raw.get("return_code")) != "0" or not isinstance(raw.get(key), list):
                    raise RuntimeError(f"Invalid opening-universe {tr} response")
                yield raw[key]
                if response.headers.get("cont-yn", "N").upper() != "Y":
                    break
                next_key = response.headers.get("next-key", "")
                if not next_key or next_key in seen:
                    raise RuntimeError(f"Incomplete pagination for {tr}")
                seen.add(next_key)
                cont = "Y"

        markets = {"KOSPI": ("0", "001"), "KOSDAQ": ("10", "101")}
        sources = [sources] if isinstance(sources, str) else sources
        metadata = {}
        for source in sources:
            listing_type, _ = markets[source.upper()]
            listings = {}
            for rows in pages("/api/dostk/stkinfo", "ka10099", {"mrkt_tp": listing_type}, "list"):
                for row in rows:
                    ticker = self._normalize_ticker(row["code"])
                    listings[ticker] = row
            if not listings:
                raise RuntimeError(f"Empty opening stock listing for {source}")
            metadata[source] = listings

        candidates = {}
        for source in sources:
            _, ranking_type = markets[source.upper()]
            last_amount = None
            for rows in pages("/api/dostk/rkinfo", "ka10032",
                              {"mrkt_tp": ranking_type, "mang_stk_incls": "1", "stex_tp": "1"},
                              "trde_prica_upper"):
                below_threshold = False
                for row in rows:
                    amount = integer(row["trde_prica"]) * 1_000_000
                    if amount < 0 or (last_amount is not None and amount > last_amount):
                        raise RuntimeError("Trading-value ranking is not descending; opening scan rejected")
                    last_amount = amount
                    if amount < min_trading_value_krw:
                        below_threshold = True
                        break
                    price = abs(integer(row["cur_prc"]))
                    ticker = self._normalize_ticker(row["stk_cd"])
                    info = metadata[source].get(ticker)
                    if info is None:
                        # Ranking may contain ETFs/other products outside the
                        # KOSPI/KOSDAQ ordinary listing; do not add them.
                        continue
                    shares = integer(info["listCount"])
                    if shares <= 0 or price <= 0:
                        continue
                    cap = shares * price
                    if cap < min_market_cap_krw:
                        continue
                    previous_close = abs(integer(info["lastPrice"]))
                    candidates[ticker] = Candidate(
                        ticker=ticker, name=row["stk_nm"], price=price,
                        prev_close_price=previous_close, market_cap=cap,
                        trading_value=amount, trend_ok=True,
                        prev_day_change_percent=(price / previous_close - 1) * 100 if previous_close else 0.0,
                    )
                if below_threshold:
                    break
        return candidates

    def get_20hoga(self, ticker: str, *, best_effort: bool = False) -> HogaSnapshot:
        payload = {"stk_cd": ticker}
        request_args = ("POST", self.DOMESTIC_MARKET_COND_PATH)
        request_kwargs = {"api_id": self.TR_KA10004_HOGA, "json": payload}
        if best_effort:
            raw = self._request_response(*request_args, **request_kwargs, timeout=0.5, retry=False).json()
        else:
            raw = self._request(*request_args, **request_kwargs)

        bids = self._extract_hoga_levels(raw, side="bid")
        asks = self._extract_hoga_levels(raw, side="ask")
        current_price = self._extract_number(raw, ["cur_prc", "close_pric", "pred_close_pric", "sel_fpr_bid", "buy_fpr_bid"])
        if current_price <= 0 and bids and asks:
            current_price = (bids[0].price + asks[0].price) // 2

        if not bids or not asks:
            raise RuntimeError(f"Unable to parse 20hoga snapshot for {ticker}. Raw response: {raw}")

        return HogaSnapshot(
            ticker=ticker,
            current_price=current_price,
            bids=bids,
            asks=asks,
            captured_at=datetime.now(),
            raw=raw,
        )

    def buy_limit(self, ticker: str, quantity: int, price: int) -> OrderResult:
        if not self.is_real_trade:
            return self._trade_blocked_order(ticker, "BUY", quantity, price)
        payload = {
            "dmst_stex_tp": self.default_dmst_stex_tp,
            "stk_cd": ticker,
            "ord_qty": str(quantity),
            "ord_uv": str(price),
            "trde_tp": "0",
            "cond_uv": "",
        }
        raw = self._request("POST", self.DOMESTIC_ORDER_PATH, api_id=self.TR_KT10000_BUY, json=payload)
        return self._parse_order_result(raw, ticker=ticker, side="BUY", quantity=quantity, price=price)

    def buy_market(self, ticker: str, quantity: int) -> OrderResult:
        if not self.is_real_trade:
            return self._trade_blocked_order(ticker, "BUY", quantity, 0)
        payload = {
            "dmst_stex_tp": self.default_dmst_stex_tp,
            "stk_cd": ticker,
            "ord_qty": str(quantity),
            "ord_uv": "",
            "trde_tp": "3",
            "cond_uv": "",
        }
        raw = self._request("POST", self.DOMESTIC_ORDER_PATH, api_id=self.TR_KT10000_BUY, json=payload)
        return self._parse_order_result(raw, ticker=ticker, side="BUY", quantity=quantity, price=0)

    def sell_limit(self, ticker: str, quantity: int, price: int) -> OrderResult:
        if not self.is_real_trade:
            return self._trade_blocked_order(ticker, "SELL", quantity, price)
        payload = {
            "dmst_stex_tp": self.default_dmst_stex_tp,
            "stk_cd": ticker,
            "ord_qty": str(quantity),
            "ord_uv": str(price),
            "trde_tp": "0",
            "cond_uv": "",
        }
        raw = self._request("POST", self.DOMESTIC_ORDER_PATH, api_id=self.TR_KT10001_SELL, json=payload)
        return self._parse_order_result(raw, ticker=ticker, side="SELL", quantity=quantity, price=price)

    def sell_market(self, ticker: str, quantity: int) -> OrderResult:
        if not self.is_real_trade:
            return self._trade_blocked_order(ticker, "SELL", quantity, 0)
        payload = {
            "dmst_stex_tp": self.default_dmst_stex_tp,
            "stk_cd": ticker,
            "ord_qty": str(quantity),
            "ord_uv": "",
            "trde_tp": "3",
            "cond_uv": "",
        }
        raw = self._request("POST", self.DOMESTIC_ORDER_PATH, api_id=self.TR_KT10001_SELL, json=payload)
        return self._parse_order_result(raw, ticker=ticker, side="SELL", quantity=quantity, price=0)

    def cancel_order(self, order_id: str, ticker: str = "", quantity: int = 0) -> None:
        if not order_id:
            return
        if not self.is_real_trade:
            print(
                "Real cancel API request blocked by is_real_trade=false: "
                f"order_id={order_id} ticker={ticker} quantity={quantity}"
            )
            return
        payload = {
            "dmst_stex_tp": self.default_dmst_stex_tp,
            "orig_ord_no": order_id,
            "stk_cd": ticker,
            "cncl_qty": str(quantity),
        }
        self._request("POST", self.DOMESTIC_ORDER_PATH, api_id=self.TR_KT10003_CANCEL, json=payload)

    def get_positions(self) -> list[Position]:
        payload = {
            "qry_tp": self.default_qry_tp,
            "dmst_stex_tp": self.default_dmst_stex_tp,
        }
        raw = self._request("POST", self.DOMESTIC_ACCOUNT_PATH, api_id=self.TR_KT00018_POSITIONS, json=payload)
        return self._parse_positions(raw)

    def get_orderable_cash(self) -> int:
        """Return conservative stock-buying power (KRW) from account endpoint."""
        payload = {
            "qry_tp": "2",  # 일반조회
        }
        raw = self._request("POST", self.DOMESTIC_ACCOUNT_PATH, api_id=self.TR_KT00001_CASH, json=payload)
        orderable_cash = self._extract_orderable_cash(raw)
        return orderable_cash

    def get_open_orders(self) -> list[dict[str, Any]]:
        payload = {
            "all_stk_tp": "0",
            "trde_tp": "0",
            "stk_cd": "",
            "stex_tp": self.default_stex_tp,
        }
        raw = self._request("POST", self.DOMESTIC_ACCOUNT_PATH, api_id=self.TR_KA10075_OPEN_ORDERS, json=payload)
        orders = self._extract_list(raw, ["oso"])
        return orders if isinstance(orders, list) else []

    def get_order_status(self, order_id: str, ticker: str = "", side: str = "") -> dict[str, Any]:
        rows = self.get_fills(
            ticker=ticker,
            sell_tp=self._resolve_sell_tp(side),
        )
        matching_rows = self._filter_rows_for_order(rows, order_id)
        return {"cntr": matching_rows}

    def get_fills(
        self,
        ticker: str = "",
        sell_tp: str = "0",
        limit_pages: int = 10,
    ) -> list[dict[str, Any]]:
        """
        Fetch today's fills from ka10076.

        Note: ka10076's `ord_no` is a cursor for older fills, not an exact order-id filter.
        We therefore query the recent fill list and search within the returned rows.
        """
        payload = {
            "stk_cd": self._normalize_ticker(ticker),
            "qry_tp": "1" if ticker else "0",
            "sell_tp": sell_tp,
            "ord_no": "",
            "stex_tp": self.default_stex_tp,
        }
        rows: list[dict[str, Any]] = []
        cont_yn = "N"
        next_key = ""

        for _ in range(max(1, limit_pages)):
            response = self._request_response(
                "POST",
                self.DOMESTIC_ACCOUNT_PATH,
                api_id=self.TR_KA10076_FILLS,
                json=payload,
                cont_yn=cont_yn,
                next_key=next_key,
            )
            body = response.json()
            page_rows = self._extract_list(body, ["cntr"]) or []
            if isinstance(page_rows, list):
                rows.extend(page_rows)

            cont_yn = str(response.headers.get("cont-yn") or "N").strip().upper()
            next_key = str(response.headers.get("next-key") or "").strip()
            if cont_yn != "Y" or not next_key:
                break

        return rows

    def get_buy_fill(self, order_id: str) -> Fill | None:
        rows = self.get_fills(sell_tp="2")
        return self._build_fill_from_rows(rows, order_id)

    def get_order_fill(self, order_id: str, ticker: str = "", side: str = "") -> Fill | None:
        rows = self.get_fills(
            ticker=ticker,
            sell_tp=self._resolve_sell_tp(side),
        )
        return self._build_fill_from_rows(rows, order_id)

    def get_grouped_fills(
        self,
        ticker: str = "",
        sell_tp: str = "0",
    ) -> list[tuple[Fill, str]]:
        rows = self.get_fills(ticker=ticker, sell_tp=sell_tp)
        grouped: OrderedDict[tuple[str, str], list[dict[str, Any]]] = OrderedDict()
        for row in rows:
            order_id = str(row.get("ord_no") or "").strip()
            side = self._resolve_side_from_row(row)
            if not order_id or side not in {"BUY", "SELL"}:
                continue
            grouped.setdefault((order_id, side), []).append(row)

        fills: list[tuple[Fill, str]] = []
        for (order_id, side), grouped_rows in grouped.items():
            fill = self._build_fill_from_rows(grouped_rows, order_id)
            if fill is not None:
                fills.append((fill, side))
        fills.sort(key=lambda item: (item[0].filled_at, item[0].order_id, item[1]))
        return fills

    def wait_buy_filled(
        self,
        order_id: str,
        expected_quantity: int | None = None,
        timeout_seconds: int = 30,
        *,
        on_pending: Callable[[], None] | None = None,
    ) -> Fill | None:
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            fill = self.get_buy_fill(order_id)
            if fill is not None and (expected_quantity is None or fill.quantity >= expected_quantity):
                return fill
            if on_pending is not None:
                next_poll = min(deadline, time.monotonic() + 2)
                if next_poll - time.monotonic() >= 1.5:
                    on_pending()
                time.sleep(max(0, next_poll - time.monotonic()))
                continue
            time.sleep(2)
        return None

    def wait_until_no_position(self, timeout_seconds: int = 60) -> bool:
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            if not self.get_positions():
                return True
            time.sleep(2)
        return False

    def _parse_order_result(
        self,
        raw: dict[str, Any],
        ticker: str,
        side: str,
        quantity: int,
        price: int,
    ) -> OrderResult:
        return OrderResult(
            order_id=self._extract_value(raw, ["ord_no"]) or "",
            ticker=ticker,
            side=side,
            quantity=quantity,
            price=price,
            status=self._extract_value(raw, ["return_msg"]) or "SUBMITTED",
            raw=raw,
        )

    def _parse_positions(self, raw: dict[str, Any]) -> list[Position]:
        position_list = self._extract_list(raw, ["acnt_evlt_remn_indv_tot"])
        if not isinstance(position_list, list):
            return []
        positions: list[Position] = []
        for item in position_list:
            ticker = self._normalize_ticker(self._extract_value(item, ["stk_cd"]) or "")
            quantity = self._extract_number(item, ["rmnd_qty"])
            avg_price = self._extract_number(item, ["pur_pric"])
            if ticker and quantity > 0:
                positions.append(Position(ticker=ticker, quantity=quantity, avg_price=avg_price, raw=item))
        return positions

    def _build_fill_from_rows(self, rows: list[dict[str, Any]], order_id: str) -> Fill | None:
        matching_rows = self._filter_rows_for_order(rows, order_id)
        if not matching_rows:
            return None
        matching_rows = sorted(matching_rows, key=self._fill_sort_key)

        total_quantity = sum(self._extract_number(row, ["cntr_qty"]) for row in matching_rows)
        latest_row = matching_rows[-1]
        total_amount = sum(
            self._extract_number(row, ["cntr_pric", "ord_pric"]) * self._extract_number(row, ["cntr_qty"])
            for row in matching_rows
        )
        price = int(round(total_amount / total_quantity)) if total_quantity > 0 and total_amount > 0 else 0
        ticker = self._normalize_ticker(self._extract_value(latest_row, ["stk_cd"]) or "")
        if total_quantity <= 0 or price <= 0:
            return None
        filled_at = self._parse_fill_time(latest_row)

        return Fill(
            order_id=order_id,
            ticker=ticker,
            quantity=total_quantity,
            price=price,
            filled_at=filled_at,
            raw={"rows": matching_rows, "latest_row": latest_row},
        )

    def _resolve_sell_tp(self, side: str) -> str:
        normalized = str(side or "").strip().upper()
        if normalized == "SELL":
            return "1"
        if normalized == "BUY":
            return "2"
        return "0"

    def _resolve_side_from_row(self, row: dict[str, Any]) -> str:
        side_text = str(row.get("io_tp_nm") or row.get("side") or "").strip().upper()
        if "SELL" in side_text or "매도" in side_text or side_text.startswith("-"):
            return "SELL"
        if "BUY" in side_text or "매수" in side_text or side_text.startswith("+"):
            return "BUY"
        return ""

    def _fill_sort_key(self, row: dict[str, Any]) -> tuple[str, str]:
        order_time = str(row.get("ord_tm") or row.get("tm") or "").strip()
        contract_no = str(row.get("cntr_no") or "").strip()
        return order_time, contract_no

    def _parse_fill_time(self, row: dict[str, Any]) -> datetime:
        raw_time = str(row.get("ord_tm") or row.get("tm") or "").strip()
        if re.fullmatch(r"\d{6}", raw_time):
            now = datetime.now()
            try:
                return datetime(
                    year=now.year,
                    month=now.month,
                    day=now.day,
                    hour=int(raw_time[0:2]),
                    minute=int(raw_time[2:4]),
                    second=int(raw_time[4:6]),
                )
            except ValueError:
                pass
        return datetime.now()

    def _filter_rows_for_order(self, rows: list[dict[str, Any]], order_id: str) -> list[dict[str, Any]]:
        normalized_order_id = str(order_id).strip()
        if not normalized_order_id:
            return rows

        direct_matches = [row for row in rows if str(row.get("ord_no") or "").strip() == normalized_order_id]
        if direct_matches:
            return direct_matches

        origin_matches = [row for row in rows if str(row.get("orig_ord_no") or "").strip() == normalized_order_id]
        if origin_matches:
            return origin_matches

        return []

    def _extract_hoga_levels(self, raw: dict[str, Any], side: str) -> list[HogaLevel]:
        levels: list[HogaLevel] = []

        if side == "ask":
            first_price_key = "sel_fpr_bid"
            first_volume_key = "sel_fpr_req"
            prefix = "sel"
        else:
            first_price_key = "buy_fpr_bid"
            first_volume_key = "buy_fpr_req"
            prefix = "buy"

        first_price = self._extract_number(raw, [first_price_key])
        first_volume = self._extract_number(raw, [first_volume_key])
        if first_price > 0 and first_volume >= 0:
            levels.append(HogaLevel(price=first_price, volume=first_volume))

        for level in range(2, 11):
            price_key = f"{prefix}_{level}th_pre_bid"
            volume_key = f"{prefix}_{level}th_pre_req"
            price = self._extract_number(raw, [price_key])
            volume = self._extract_number(raw, [volume_key])
            if price > 0 and volume >= 0:
                levels.append(HogaLevel(price=price, volume=volume))

        if side == "bid":
            levels.sort(key=lambda x: x.price, reverse=True)
        else:
            levels.sort(key=lambda x: x.price)
        return levels

    def _extract_value(self, raw: Any, keys: list[str]) -> str | None:
        if isinstance(raw, dict):
            for key in keys:
                if key in raw and raw[key] is not None:
                    return str(raw[key])
            for value in raw.values():
                result = self._extract_value(value, keys)
                if result is not None:
                    return result
        elif isinstance(raw, list):
            for item in raw:
                result = self._extract_value(item, keys)
                if result is not None:
                    return result
        return None

    def _extract_list(self, raw: Any, keys: list[str]) -> list[Any] | None:
        if isinstance(raw, dict):
            for key in keys:
                if key in raw and isinstance(raw[key], list):
                    return raw[key]
            for value in raw.values():
                result = self._extract_list(value, keys)
                if result is not None:
                    return result
        return None

    def _extract_number(self, raw: Any, keys: list[str]) -> int:
        text = self._extract_value(raw, keys)
        if text is None:
            return 0
        cleaned = str(text).replace(",", "").strip().replace("+", "")
        try:
            return abs(int(cleaned))
        except ValueError:
            try:
                return abs(int(float(cleaned)))
            except ValueError:
                return 0

    def _extract_orderable_cash(self, raw: Any) -> int:
        # Prefer the highest non-zero stock orderable amount among the margin buckets
        # exposed by kt00001. Using only the 100% bucket can understate buying power
        # materially when the actual candidate is a 20/30/40/50/60% margin stock.
        margin_bucket_keys = [
            "20stk_ord_alow_amt",
            "30stk_ord_alow_amt",
            "40stk_ord_alow_amt",
            "50stk_ord_alow_amt",
            "60stk_ord_alow_amt",
            "100stk_ord_alow_amt",
            "100_stk_ord_alow_amt",
            "stock_100_ord_alow_amt",
        ]
        margin_bucket_value = max((self._extract_number(raw, [key]) for key in margin_bucket_keys), default=0)
        if margin_bucket_value > 0:
            return margin_bucket_value

        preferred_keys = [
            "ord_psbl_cash",
            "ord_psbl_amt",
            "buy_psbl_cash",
            "buy_psbl_amt",
            "mgn100_ord_psbl_amt",
            "mgn_100_ord_psbl_amt",
            "stock_ord_psbl_amt",
            "cash_ord_psbl_amt",
        ]
        preferred_value = self._extract_number(raw, preferred_keys)
        if preferred_value > 0:
            return preferred_value

        generic_orderable = self._extract_number(
            raw,
            [
                "ord_alow_amt",
                "ord_alowa",
                "wthd_alowa",
                "pymn_alow_amt",
            ],
        )
        if generic_orderable > 0:
            return generic_orderable

        return self._extract_number(
            raw,
            [
                "elwdpst_evlta",
                "dnca_tot_amt",
                "deposit",
                "cash",
            ],
        )

    def _candidate_orderable_cash_values(self, raw: Any) -> dict[str, int]:
        candidate_keys = [
            "20stk_ord_alow_amt",
            "30stk_ord_alow_amt",
            "40stk_ord_alow_amt",
            "50stk_ord_alow_amt",
            "60stk_ord_alow_amt",
            "100stk_ord_alow_amt",
            "100_stk_ord_alow_amt",
            "stock_100_ord_alow_amt",
            "ord_psbl_cash",
            "ord_psbl_amt",
            "buy_psbl_cash",
            "buy_psbl_amt",
            "mgn100_ord_psbl_amt",
            "mgn_100_ord_psbl_amt",
            "stock_ord_psbl_amt",
            "cash_ord_psbl_amt",
            "ord_alow_amt",
            "ord_alowa",
            "wthd_alowa",
            "pymn_alow_amt",
            "elwdpst_evlta",
            "dnca_tot_amt",
            "deposit",
            "cash",
        ]
        return {key: self._extract_number(raw, [key]) for key in candidate_keys}

    def _orderable_cash_debug_log_path(self) -> Path:
        return Path(__file__).resolve().parent.parent / "logs" / f"kt00001_cash_debug_{datetime.now().strftime('%Y%m%d')}.jsonl"

    def _log_orderable_cash_debug(self, raw: Any, orderable_cash: int) -> None:
        try:
            candidate_values = self._candidate_orderable_cash_values(raw)
            signature = json.dumps(
                {
                    "resolved_orderable_cash": orderable_cash,
                    "nonzero_candidate_values": {key: value for key, value in candidate_values.items() if value > 0},
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            if signature == self._last_orderable_cash_log_signature:
                return
            self._last_orderable_cash_log_signature = signature

            payload = {
                "logged_at": datetime.now().isoformat(),
                "resolved_orderable_cash": orderable_cash,
                "candidate_values": candidate_values,
                "raw": raw,
            }
            log_path = self._orderable_cash_debug_log_path()
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as fp:
                fp.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception as exc:
            print(f"Failed to log kt00001 cash debug payload: {exc}")

    def _normalize_ticker(self, ticker: str) -> str:
        normalized = ticker.strip()
        if re.match(r"^[A-Z][0-9]{6}$", normalized):
            return normalized[1:]
        return normalized
