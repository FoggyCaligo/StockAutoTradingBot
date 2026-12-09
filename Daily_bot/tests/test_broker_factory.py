from datetime import datetime
from unittest.mock import Mock

import pytest

from Daily_bot.broker.factory import build_broker, storage_paths
from Daily_bot.broker.kiwoom_client import KiwoomClient
from Daily_bot.broker.mock_client import MockKiwoomClient
from Daily_bot.broker.toss_client import TossClient


def test_selection_and_isolation(monkeypatch, tmp_path):
    monkeypatch.setenv("BROKER_PROVIDER", "kiwoom")
    assert isinstance(build_broker(False), KiwoomClient)
    monkeypatch.setenv("BROKER_PROVIDER", "toss")
    assert isinstance(build_broker(False), TossClient)
    assert isinstance(build_broker(True, enable_trading=True), MockKiwoomClient)
    monkeypatch.setenv("BROKER_PROVIDER", "mock")
    assert isinstance(build_broker(False, enable_trading=True), MockKiwoomClient)
    assert storage_paths("toss", tmp_path / "bot.sqlite3", tmp_path / "logs") != storage_paths("mock", tmp_path / "bot.sqlite3", tmp_path / "logs")
    monkeypatch.setenv("BROKER_PROVIDER", "typo")
    with pytest.raises(ValueError):
        build_broker(False)


def test_toss_quote_uses_actual_price_and_sorts():
    client = TossClient(is_real_trade=False)
    client._request = Mock(side_effect=[
        {"currency": "KRW", "timestamp": "2026-12-09T10:00:00+09:00",
         "asks": [{"price": "72000", "volume": "8"}, {"price": "71000", "volume": "5"}],
         "bids": [{"price": "69000", "volume": "7"}, {"price": "70000", "volume": "9"}]},
        [{"symbol": "005930", "currency": "KRW", "lastPrice": "70000"}],
    ])
    snapshot = client.get_20hoga("005930")
    assert snapshot.current_price == 70000
    assert [x.price for x in snapshot.asks] == [71000, 72000]
    assert [x.price for x in snapshot.bids] == [70000, 69000]
    assert snapshot.captured_at == datetime(2026, 12, 9, 10)


def test_toss_order_guard_and_payload():
    client = TossClient(is_real_trade=False)
    client._request = Mock(return_value={"orderId": "abc"})
    assert client.buy_limit("005930", 2, 70000).status == "BLOCKED_BY_IS_REAL_TRADE"
    client.cancel_order("abc")
    client._request.assert_not_called()
    client.is_real_trade = True
    assert client.buy_limit("005930", 2, 70000).order_id == "abc"
    payload = client._request.call_args.kwargs["json"]
    assert payload["quantity"] == "2" and payload["price"] == "70000"
    assert payload["orderType"] == "LIMIT" and payload["side"] == "BUY"
    assert payload["clientOrderId"]
    client.sell_market("005930", 2)
    assert "price" not in client._request.call_args.kwargs["json"]
    client.cancel_order("abc")
    assert client._request.call_args.args == ("POST", "/api/v1/orders/abc/cancel")


def test_toss_account_and_partial_fill():
    client = TossClient(is_real_trade=False)
    row = {"orderId": "abc", "symbol": "005930", "side": "BUY", "currency": "KRW",
           "quantity": "10", "price": "70000", "execution": {
               "filledQuantity": "3", "averageFilledPrice": "69900", "filledAt": "2026-12-09T10:00:00+09:00"}}
    client._request = Mock(side_effect=[
        {"currency": "KRW", "cashBuyingPower": "250000"},
        {"items": [{"symbol": "005930", "quantity": "3", "currency": "KRW", "averagePurchasePrice": "69900"}]},
        {"orders": [row], "hasNext": False},
        row,
    ])
    assert client.get_orderable_cash() == 250000
    assert client.get_positions()[0].quantity == 3
    assert client.get_open_orders()[0]["remaining_qty"] == 7
    fill = client.get_buy_fill("abc")
    assert (fill.quantity, fill.price) == (3, 69900)


def test_mock_cash_position_and_fill():
    client = MockKiwoomClient()
    start = client.get_orderable_cash()
    buy = client.buy_limit("005930", 10, 10000)
    sell = client.sell_limit("005930", 4, 11000)
    assert client.get_positions()[0].quantity == 6
    assert client.get_orderable_cash() == start - 100000 + 44000
    assert client.get_order_fill(buy.order_id).quantity == 10
    assert client.get_order_fill(sell.order_id).quantity == 4
    assert not client.get_open_orders()


def test_toss_auth_and_account_header(monkeypatch):
    monkeypatch.setenv("TOSS_CLIENT_ID", "fake")
    monkeypatch.setenv("TOSS_CLIENT_SECRET", "fake-secret")
    monkeypatch.setenv("TOSS_ACCOUNT_SEQ", "1")
    client = TossClient(is_real_trade=False)
    client.session = Mock()
    token = client.session.post.return_value
    token.json.return_value = {"access_token": "fake-token", "expires_in": 3600}
    response = client.session.request.return_value
    response.status_code = 200
    response.json.return_value = {"result": {"currency": "KRW", "cashBuyingPower": "123"}}
    assert client.get_orderable_cash() == 123
    assert client.get_orderable_cash() == 123
    client.session.post.assert_called_once()
    assert client.session.request.call_args.kwargs["headers"] == {
        "Authorization": "Bearer fake-token", "X-Tossinvest-Account": "1"}
