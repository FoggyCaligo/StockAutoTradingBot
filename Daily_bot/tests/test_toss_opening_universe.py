from datetime import timedelta
import pytest
from Daily_bot.broker.toss_client import TossClient
from Daily_bot.strategy.session_universe import now_kst

def setup_client(monkeypatch, amounts):
    client = TossClient(is_real_trade=False)
    now = now_kst()
    rows = [{"symbol": f"{i:06d}", "currency":"KRW", "tradingAmount":str(amount),
             "price":{"lastPrice":"10000","basePrice":"9500"}}
            for i, amount in enumerate(amounts, 1)]
    data = {"rankedAt": now.isoformat()+"+09:00", "rankings":rows}
    def request(method,path,**kw):
        if path == "/api/v1/rankings":
            return data
        assert path == "/api/v1/stocks"
        return [{"symbol": symbol, "name":"test", "currency":"KRW",
                 "market":"KOSPI", "status":"ACTIVE", "securityType":"STOCK",
                 "sharesOutstanding":"30000000"}
                for symbol in kw["params"]["symbols"].split(",")]
    monkeypatch.setattr(client, "_request", request)
    return client, now+timedelta(minutes=5)

def test_toss_universe_complete_cutoff(monkeypatch):
    monkeypatch.delenv("TOSS_ALLOW_TOP100_UNIVERSE", raising=False)
    client, deadline = setup_client(monkeypatch, [4_000_000_000]+[1_000_000]*99)
    selected = client.get_ranked_opening_universe(["KOSPI","KOSDAQ"],250_000_000_000,3_000_000_000,deadline=deadline)
    assert list(selected) == ["000001"]
    assert selected["000001"].market_cap == 300_000_000_000

def test_toss_universe_requires_explicit_partial_opt_in(monkeypatch):
    monkeypatch.delenv("TOSS_ALLOW_TOP100_UNIVERSE", raising=False)
    client, deadline = setup_client(monkeypatch, [4_000_000_000]*100)
    with pytest.raises(RuntimeError,match="coverage"):
        client.get_ranked_opening_universe(["KOSPI"],250_000_000_000,3_000_000_000,deadline=deadline)
    monkeypatch.setenv("TOSS_ALLOW_TOP100_UNIVERSE", "true")
    assert len(client.get_ranked_opening_universe(["KOSPI"],250_000_000_000,3_000_000_000,deadline=deadline))==100

def test_toss_full_sector_selection_can_include_non_top100(monkeypatch):
    from datetime import datetime
    from Daily_bot.broker import toss_client
    client=TossClient(is_real_trade=False)
    now=now_kst()
    monkeypatch.setattr(toss_client.time,"sleep",lambda _:None)
    timestamp=now.isoformat()+"+09:00"
    symbols=["000001","000002","000003"]
    ranked={"symbol":"000001","currency":"KRW","tradingAmount":"4000000000",
            "price":{"lastPrice":"10000","basePrice":"9500"}}
    def request(method,path,**kw):
        params=kw.get("params",{})
        if path=="/api/v1/stocks/all":
            return [{"symbol":s,"securityType":"STOCK"} for s in symbols]
        if path=="/api/v1/stocks":
            return [{"symbol":s,"name":s,"status":"ACTIVE","currency":"KRW","sharesOutstanding":"30000000" if s!="000003" else "100"}
                    for s in params["symbols"].split(",")]
        if path=="/api/v1/prices":
            return [{"symbol":s,"currency":"KRW","timestamp":timestamp,"lastPrice":"10000"} for s in params["symbols"].split(",")]
        if path=="/api/v1/rankings":
            return {"rankedAt":timestamp,"rankings":[ranked]}
        if path=="/api/v1/sectors":
            return {"sectors":[{"sectorId":"1","depth":0}]}
        if path=="/api/v1/sectors/1/stocks":
            return {"stocks":[{"symbol":"000001","currency":"KRW","tradingAmount":"4000000000"},
                {"symbol":"000002","currency":"KRW","tradingAmount":"3500000000"}]}
        if path=="/api/v1/candles":
            return {"candles":[{"timestamp":(now-timedelta(days=1)).isoformat()+"+09:00","closePrice":"9500"}]}
        raise AssertionError(path)
    monkeypatch.setattr(client,"_request",request)
    result=client.get_opening_universe(["KOSPI"],250_000_000_000,3_000_000_000,deadline=now+timedelta(minutes=5))
    assert set(result)=={"000001","000002"}
    assert result["000002"].trading_value==3_500_000_000

def test_toss_cumulative_fees_only_for_matching_quantity():
    from Daily_bot.models import Fill
    from Daily_bot.storage.audit_csv import extract_fill_costs
    raw={"orderId":"abc","execution":{"filledQuantity":"3","commission":"19","tax":"105"}}
    assert extract_fill_costs(Fill("abc","005930",3,10000,raw=raw),"SELL")==(19.0,105.0)
    assert extract_fill_costs(Fill("abc","005930",1,10000,raw=raw),"SELL")==(None,None)
