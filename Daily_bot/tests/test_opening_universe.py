from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from Daily_bot.backtest.opening_universe import filter_opening_universe
from Daily_bot.backtest.replay_market_traces import TraceRow
from Daily_bot.broker.kiwoom_client import KiwoomClient
from Daily_bot.models import Candidate
from Daily_bot.strategy import session_universe as opening

DAY = "2026-12-23"
START = datetime.fromisoformat(DAY + "T09:05:00")
SETTINGS = dict(scan_time="09:05", deadline="09:10", min_market_cap_krw=250_000_000_000,
                min_trading_value_krw=3_000_000_000)


def response(key, rows, next_key=""):
    return SimpleNamespace(json=lambda: {"return_code": 0, key: rows},
                           headers={"cont-yn": "Y" if next_key else "N", "next-key": next_key})


def test_kiwoom_filters_on_current_price_turnover_and_paginates(monkeypatch):
    monkeypatch.setattr(opening, "now_kst", lambda: START)
    client = KiwoomClient(is_real_trade=False)
    def metadata(code, shares, yesterday):
        return {"code": code, "listCount": str(shares), "lastPrice": str(yesterday)}
    def rank(code, price, amount):
        return {"stk_cd": code, "stk_nm": code, "cur_prc": str(price),
                "trde_prica": str(amount)}
    client._request_response = Mock(side_effect=[
        response("list", [metadata("000001", 10_000_000, 20_000),
                          metadata("000002", 10_000_000, 50_000),
                          metadata("000003", 10_000_000, 50_000)]),
        response("list", [metadata("000004", 10_000_000, 40_000)]),
        response("trde_prica_upper", [rank("000001", "-30000", 4000)], "p2"),
        response("trde_prica_upper", [rank("000002", 24000, 3500), rank("000003", 50000, 2999)]),
        response("trde_prica_upper", [rank("000004", 26000, 3000)]),
    ])
    result = client.get_opening_universe(["KOSPI", "KOSDAQ"],
        SETTINGS["min_market_cap_krw"], SETTINGS["min_trading_value_krw"],
        deadline=datetime.fromisoformat(DAY + "T09:10"))
    assert set(result) == {"000001", "000004"}
    assert result["000001"].price == 30000
    assert result["000001"].prev_close_price == 20000  # never overwrite actual previous close
    assert result["000001"].market_cap == 300_000_000_000
    assert result["000001"].trading_value == 4_000_000_000
    assert client._request_response.call_args_list[3].kwargs["next_key"] == "p2"


def test_opening_snapshot_no_late_or_previous_day_fallback(monkeypatch):
    cfg = {"market":{"prewarm_start_time":"09:05","universe_scan_deadline":"09:10"},
           "universe":{"source":["KOSPI","KOSDAQ"], **SETTINGS}}
    client = Mock()
    recorder = Mock(_db_enabled=True, _csv_enabled=True, conn=None)
    for stamp in (DAY + "T08:59:00", DAY + "T09:06:00"):
        monkeypatch.setattr(opening, "now_kst", lambda: datetime.fromisoformat(stamp))
        assert opening.get_session_universe(client, recorder, cfg) is None
    client.get_opening_universe.assert_not_called()
    monkeypatch.setattr(opening, "now_kst", lambda: START)
    client.get_opening_universe.return_value = {}
    assert opening.get_session_universe(client, recorder, cfg) == {}
    assert recorder.save_market_trace.call_args.kwargs["phase"] == opening.PHASE
    assert recorder.save_market_trace.call_args.args[1].raw["candidates"] == []


def trace(ticker, phase, clock, raw=None):
    import json
    return TraceRow(DAY, ticker, DAY + " " + clock, phase, 0, 30000, 20000,
                    30000, 30500, 1.0, 0.1, 1000, 50.0, json.dumps(raw or {}))


def test_replay_uses_only_completed_opening_snapshot():
    from dataclasses import asdict
    candidate = Candidate(ticker="A", price=30000, market_cap=300_000_000_000,
                          trading_value=3_000_000_000, trend_ok=True)
    payload = {"version":1, "started_at": DAY+"T09:05:00", "completed_at": DAY+"T09:05:30",
               "candidates":[asdict(candidate)], **SETTINGS}
    rows = [trace(opening.TICKER, opening.PHASE, "09:05:30", payload),
            trace("A", "scan_candidate", "09:05:10"), trace("A", "scan_candidate", "09:30:00"),
            trace("B", "scan_candidate", "09:30:00")]
    result = filter_opening_universe(rows, SETTINGS)
    assert [(r.ticker, r.phase) for r in result] == [
        ("A", "market_snapshot"), ("A", "scan_candidate"), ("B", "market_snapshot")]
    with pytest.raises(ValueError, match="data missing"):
        filter_opening_universe(rows[1:], SETTINGS)
    assert filter_opening_universe(rows[1:], {**SETTINGS, "allow_legacy_fallback": True}) == rows[1:]


def test_synthetic_replay_does_not_use_future_turnover():
    def raw(value):
        return {"synthetic":True, "opening_market_cap_krw":300_000_000_000,
                "opening_trading_value_krw":value}
    rows = [trace("A", "scan_candidate", "09:05:00", raw(3_000_000_000)),
            trace("B", "scan_candidate", "09:05:00", raw(2_999_000_000)),
            trace("A", "scan_candidate", "09:30:00", raw(9_000_000_000)),
            trace("B", "scan_candidate", "09:30:00", raw(9_000_000_000))]
    assert [r.ticker for r in filter_opening_universe(rows, SETTINGS)
            if r.phase == "scan_candidate"] == ["A", "A"]


def test_snapshot_survives_csv_rebuild_and_restart(monkeypatch, tmp_path):
    from Daily_bot.storage.db import Recorder
    from Daily_bot.backtest.replay_db_builder import build_replay_db_from_logs
    from Daily_bot.backtest.replay_market_traces import load_traces
    day = datetime.now().date().isoformat()
    monkeypatch.setattr(opening, "now_kst", lambda: datetime.fromisoformat(day+"T09:05:00"))
    cfg = {"market":{"prewarm_start_time":"09:05","universe_scan_deadline":"09:10"},
           "universe":{"source":["KOSPI","KOSDAQ"], **SETTINGS}}
    candidate = Candidate(ticker="005930", price=30000, prev_close_price=20000, market_cap=300_000_000_000,
                          trading_value=3_000_000_000, trend_ok=True)
    client = Mock()
    client.get_opening_universe.return_value = {"005930":candidate}
    recorder = Recorder(tmp_path/"live.sqlite3", log_dir=tmp_path/"logs")
    try:
        assert opening.get_session_universe(client, recorder, cfg)["005930"] == candidate
        monkeypatch.setattr(opening, "now_kst", lambda: datetime.fromisoformat(day+"T09:30:00"))
        assert opening.get_session_universe(client, recorder, cfg)["005930"] == candidate
        client.get_opening_universe.assert_called_once()
        from Daily_bot.models import HogaSnapshot
        recorder.save_market_trace(candidate, HogaSnapshot("005930",30000), phase="scan_candidate",
                                   scan_cycle_at=datetime.fromisoformat(day+"T09:30:00"))
        path = build_replay_db_from_logs(recorder.log_dir, tmp_path/"replay.sqlite3")
        rows = load_traces(path, SETTINGS)
        assert len(rows) == 1 and rows[0].ticker == "005930" and rows[0].phase == "scan_candidate"
    finally:
        recorder.conn.close()
