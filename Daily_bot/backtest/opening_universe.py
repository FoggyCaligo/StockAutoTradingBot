"""Apply the recorded opening-universe boundary before replaying orders."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta

from Daily_bot.strategy.session_universe import PHASE, candidates_from_payload, valid_snapshot


def filter_opening_universe(traces, settings):
    if settings is None:
        return [row for row in traces if row.phase != PHASE]
    start, deadline = settings["scan_time"], settings["deadline"]
    min_cap = settings["min_market_cap_krw"]
    min_value = settings["min_trading_value_krw"]
    by_day = defaultdict(list)
    for row in traces:
        by_day[row.session_date].append(row)

    result, missing = [], []
    for day, rows in sorted(by_day.items()):
        boundary = datetime.fromisoformat(f"{day}T{start}")
        eligible = None
        available_at = None
        for row in rows:
            if row.phase != PHASE:
                continue
            payload = json.loads(row.raw_json)
            if not valid_snapshot(payload, day, start, deadline):
                continue
            if (payload.get("min_market_cap_krw") != min_cap or
                    payload.get("min_trading_value_krw") != min_value):
                raise ValueError(f"Opening-universe thresholds differ from recorded scan: {day}")
            candidates = candidates_from_payload(payload)
            eligible = set(candidates)
            available_at = datetime.fromisoformat(payload["completed_at"])
            break

        if eligible is None:
            # Synthetic snapshots contain actual simulated turnover accumulated
            # up to this tick, and current simulated price * declared shares.
            # Older real traces do not supply this provenance.
            frames = defaultdict(list)
            for row in rows:
                if row.phase == PHASE:
                    continue
                stamp = datetime.fromisoformat(row.created_at)
                if boundary <= stamp < boundary + timedelta(minutes=1):
                    raw = json.loads(row.raw_json)
                    if raw.get("synthetic") is True and "opening_market_cap_krw" in raw and "opening_trading_value_krw" in raw:
                        frames[stamp].append((row, raw))
            if frames:
                available_at = min(frames)
                eligible = {row.ticker for row, raw in frames[available_at]
                            if raw["opening_market_cap_krw"] >= min_cap
                            and raw["opening_trading_value_krw"] >= min_value
                            and row.current_price > 0}

        if eligible is None:
            if settings.get("allow_legacy_fallback", False):
                # The old trace already used the previous-day prefiltered universe.
                # Preserve its recorded entry candidates, never invent unobserved prices.
                result.extend(row for row in rows if row.phase != PHASE)
                print(f"Opening universe {day}: previous-day / legacy recorded universe fallback (09:05 unavailable)")
                continue
            missing.append(day)
            continue
        # Preserve non-candidate traces (including open positions); only
        # suppress entry eligibility. No post-scan values determine membership.
        from dataclasses import replace
        for row in rows:
            if row.phase == PHASE:
                continue
            if row.phase == "scan_candidate" and (
                row.ticker not in eligible or datetime.fromisoformat(row.created_at) < available_at
            ):
                row = replace(row, phase="market_snapshot")
            result.append(row)
        print(f"Opening universe {day}: eligible={len(eligible)} available={available_at:%H:%M:%S}")
    if missing:
        raise ValueError(
            "Verified opening-universe data missing for: " + ", ".join(missing)
            + ". Use new recorded sessions or explicitly pass --legacy-universe for old-strategy replay."
        )
    return result
