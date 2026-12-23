"""Quote-only market trace recorder. Never submits, cancels or reconciles orders."""
from __future__ import annotations

import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from Daily_bot import main as bot_main
from Daily_bot.storage.db import Recorder
from Daily_bot.strategy.signal import calc_expected_return
from Daily_bot.strategy.universe import get_candidates
from Daily_bot.strategy.session_universe import get_session_universe
from Daily_bot.utils import RateLimiter, load_yaml


def collect_cycle(client, recorder, candidates, cfg, kospi_change_percent=None) -> tuple[int, int]:
    """Capture each eligible ticker once; preserve the existing market_traces schema."""
    limiter = RateLimiter(int(cfg["api"]["quote_rate_limit_per_second"]))
    scan_cycle_at = datetime.now()
    successful = 0
    failed = 0
    for ticker, candidate in candidates.items():
        try:
            limiter.wait()
            snapshot = client.get_20hoga(ticker)
            traced = calc_expected_return(
                candidate, snapshot,
                cfg["strategy"]["sell_tick_offset"], cfg["strategy"],
            )
            recorder.save_market_trace(
                traced, snapshot, phase="scan_candidate", selected=False,
                reason="quote_only_collection", scan_cycle_at=scan_cycle_at,
                kospi_change_percent=kospi_change_percent,
            )
            if not recorder._db_enabled or not recorder._csv_enabled:
                raise RuntimeError("market trace DB or CSV sink has been disabled")
            successful += 1
        except Exception as exc:
            failed += 1
            print(f"Market trace collection failed ticker={ticker}: {exc}", flush=True)
            if not recorder._db_enabled or not recorder._csv_enabled:
                raise RuntimeError("Market trace recording stopped: DB/CSV write failure") from exc
    return successful, failed


def run(cfg_path: str, *, dry_run: bool = False) -> None:
    cfg = load_yaml(cfg_path)
    # Explicitly read-only, including when the account environment enables trading.
    client = bot_main.build_client(dry_run, enable_trading=False)
    if getattr(client, "is_real_trade", False):
        raise RuntimeError("Quote-only collector requires is_real_trade=false")
    db_path, log_dir = bot_main.storage_paths(bot_main.resolve_provider(dry_run), bot_main.BOT_DB_PATH, bot_main.BOT_LOG_DIR)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    recorder = Recorder(db_path, log_dir=log_dir)
    if not recorder._db_enabled or not recorder._csv_enabled:
        raise RuntimeError("Market trace recorder initialization failed")
    print("Quote-only market trace mode: trade/order/cancel/force-sell APIs disabled", flush=True)
    print(f"Market trace output: db={recorder.path} csv_dir={recorder.log_dir}", flush=True)
    try:
        while not bot_main._authenticate_client_safely(client):
            time.sleep(5)
        print("Quote-only authentication completed", flush=True)
        opening_snapshot = bool(cfg.get("universe", {}).get("opening_snapshot")) and not dry_run
        start = cfg.get("market_trace_collection", {}).get("start_time", cfg["market"]["start_buy_time"])
        universe_start = cfg["market"]["prewarm_start_time"] if opening_snapshot else start
        end = cfg.get("market_trace_collection", {}).get("end_time", cfg["market"].get("end_time", "15:25"))
        interval = max(1, int(cfg.get("market_trace_collection", {}).get("interval_seconds", cfg["strategy"]["scan_interval_seconds"])))
        # A single universe refresh for the session avoids repeated remote universe calls.
        candidates = None
        while not bot_main.is_after_now(end):
            if not bot_main.is_after_now(universe_start):
                time.sleep(5)
                continue
            try:
                if candidates is None:
                    candidates = (get_session_universe(client, recorder, cfg) if opening_snapshot else get_candidates(
                        bot_main.build_universe_config(cfg),
                        cfg["trend_filter"]["enabled"],
                    ))
                    if candidates is None:
                        if bot_main.is_after_now(cfg["market"].get("universe_scan_deadline", "09:10")):
                            raise RuntimeError("Opening universe missing; no stale fallback")
                        time.sleep(5)
                        continue
                    print(f"Quote-only universe initialized: {len(candidates)} tickers", flush=True)
                if not candidates:
                    if opening_snapshot:
                        print("Opening universe contains no eligible tickers", flush=True)
                        break
                    raise RuntimeError("No eligible tickers in the market universe")
                if opening_snapshot and not bot_main.is_after_now(start):
                    time.sleep(5)
                    continue
                count, failures = collect_cycle(client, recorder, candidates, cfg)
                print(f"Market trace cycle completed: saved={count} errors={failures}", flush=True)
                if count == 0:
                    print("WARNING: no market traces saved; retrying universe and quotes next cycle", flush=True)
                    if not opening_snapshot:
                        candidates = None
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception as exc:
                if not recorder._db_enabled or not recorder._csv_enabled:
                    raise RuntimeError("Market trace recording stopped: DB/CSV write failure") from exc
                print(f"Market trace cycle error: {exc}", flush=True)
                if opening_snapshot and candidates is None and bot_main.is_after_now(cfg["market"].get("universe_scan_deadline", "09:10")):
                    raise RuntimeError("Opening universe unavailable; collection stopped") from exc
                if not opening_snapshot:
                    candidates = None
            time.sleep(interval)
        print("Quote-only collection window ended; exiting normally", flush=True)
    finally:
        if recorder.conn is not None:
            recorder.conn.close()


if __name__ == "__main__":
    args = bot_main.parse_args()
    if args.enable_trading:
        raise SystemExit("The market trace collector cannot enable trading")
    run(args.config, dry_run=args.dry_run)
