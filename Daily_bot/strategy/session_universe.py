"""A single, recorded opening universe; never substitute yesterday's liquidity."""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timedelta, timezone

from Daily_bot.models import Candidate, HogaSnapshot

KST = timezone(timedelta(hours=9))
PHASE = "opening_universe"
TICKER = "__UNIVERSE__"
VERSION = 1


def now_kst():
    return datetime.now(KST).replace(tzinfo=None)


def scan_times(cfg):
    market = cfg["market"]
    return market["prewarm_start_time"], market.get("universe_scan_deadline", "09:10")


def _time_on_day(day, hhmm):
    return datetime.fromisoformat(f"{day}T{hhmm}")


def valid_snapshot(payload, day, start, deadline):
    """Only a completed snapshot started in the configured minute is usable."""
    try:
        began = datetime.fromisoformat(payload["started_at"])
        ended = datetime.fromisoformat(payload["completed_at"])
        boundary = _time_on_day(day, start)
        return (
            payload["version"] == VERSION
            and boundary <= began < boundary + timedelta(minutes=1)
            and began <= ended < _time_on_day(day, deadline)
            and isinstance(payload["candidates"], list)
        )
    except (TypeError, ValueError, KeyError):
        return False


def candidates_from_payload(payload):
    candidates = {}
    for row in payload["candidates"]:
        candidate = Candidate(**row)
        if not candidate.ticker or candidate.price <= 0 or candidate.market_cap is None or candidate.trading_value is None:
            raise ValueError("Invalid opening-universe candidate")
        if candidate.ticker in candidates:
            raise ValueError("Duplicate opening-universe candidate")
        candidates[candidate.ticker] = candidate
    return candidates


def get_session_universe(client, recorder, cfg):
    """Restore today's exact snapshot on restart or acquire it in the opening minute.

    Return None if unavailable. An empty dict means a successful scan with no
    eligible stocks, and must not trigger a fallback to a daily listing.
    """
    start, deadline = scan_times(cfg)
    now = now_kst()
    day = now.date().isoformat()
    if not recorder._db_enabled or not recorder._csv_enabled:
        raise RuntimeError("Opening universe requires working DB and CSV recording")
    if recorder.conn is not None:
        rows = recorder.conn.execute(
            "SELECT raw_json FROM market_traces WHERE session_date=? AND phase=? ORDER BY id DESC",
            (day, PHASE),
        ).fetchall()
        for row in rows:
            payload = json.loads(row["raw_json"])
            if valid_snapshot(payload, day, start, deadline):
                if (payload.get("min_market_cap_krw") != int(cfg["universe"]["min_market_cap_krw"])
                        or payload.get("min_trading_value_krw") != int(cfg["universe"]["min_trading_value_krw"])):
                    raise RuntimeError("Recorded opening universe has different thresholds")
                return candidates_from_payload(payload)
    boundary = _time_on_day(day, start)
    if not boundary <= now < boundary + timedelta(minutes=1):
        return None
    universe = cfg["universe"]
    if cfg.get("trend_filter", {}).get("enabled", False):
        raise RuntimeError("Opening universe does not support the optional historical trend filter")
    # The Kiwoom adapter supplies current KRX prices and actual accumulated
    # turnover. Other adapters must explicitly implement the same contract.
    if not callable(getattr(client, "get_opening_universe", None)):
        raise RuntimeError("Selected broker has no intraday universe provider; no stale fallback")
    candidates = client.get_opening_universe(
        universe["source"], int(universe["min_market_cap_krw"]),
        int(universe["min_trading_value_krw"]),
        deadline=_time_on_day(day, deadline),
    )
    completed = now_kst()
    payload = {
        "version": VERSION, "source": "broker_intraday",
        "started_at": now.isoformat(), "completed_at": completed.isoformat(),
        "min_market_cap_krw": int(universe["min_market_cap_krw"]),
        "min_trading_value_krw": int(universe["min_trading_value_krw"]),
        "candidates": [asdict(candidate) for candidate in candidates.values()],
    }
    if not valid_snapshot(payload, day, start, deadline):
        raise RuntimeError("Opening universe did not complete before its deadline")
    recorder.save_market_trace(
        Candidate(ticker=TICKER),
        HogaSnapshot(ticker=TICKER, current_price=0, raw=payload),
        phase=PHASE, reason="completed_opening_universe", scan_cycle_at=completed,
    )
    if not recorder._db_enabled or not recorder._csv_enabled:
        raise RuntimeError("Opening universe recording failed; no new buys")
    print(f"Opening universe complete: {len(candidates)} candidates; {now:%H:%M:%S}–{completed:%H:%M:%S}", flush=True)
    return candidates
