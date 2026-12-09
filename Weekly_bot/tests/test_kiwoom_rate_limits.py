from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from bot.integrations import kiwoom_client as module


def test_market_requests_share_limit_across_request_methods(monkeypatch):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(module.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(module.time, "sleep", lambda duration: setattr(clock, "now", clock.now + duration))
    monkeypatch.setenv("KIWOOM_RATE_LIMIT_PER_SECOND", "5")
    client = module.KiwoomClient()
    client.access_token = "test-token"
    times = []

    def request(*args, **kwargs):
        times.append(clock.now)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {})

    monkeypatch.setattr(client.session, "request", request)
    client._request("POST", "/api/dostk/mrkcond", "ka10004")
    client._request_response("POST", "/api/dostk/chart", "ka10081")
    client._request("POST", "/api/dostk/ordr", "kt10000")
    client._request_response("POST", "/api/dostk/ordr", "kt10001")
    assert times == pytest.approx([100.0, 100.35, 100.55, 100.75])
