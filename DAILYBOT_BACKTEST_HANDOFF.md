# Daily_bot 3-policy experiment — Codex handoff

## Goal
Run three actual backtests against exactly the same three months of synthetic market data, using the existing Korean-calibrated generator and canonical refill replay. Do not change live trading or merge to main. Base: 674ebb4d7c461cd5b7844c93e907f6b6530eada6. The root compare_dailybot_stops.py is an experimental adapter, not a verified result.

| Policy | Stop | Session slot behavior |
|---|---|---|
| A baseline | refreshed expected return <= -0.1%, three consecutive observations | close stopped slot for day |
| B entry anchor | expected sell price strictly below actual average buy fill price, three consecutive observations; replace A, not OR | same |
| C half slots | same as A | stop new entries when closed stop slots >= half initial session slots; continue managing existing positions |

For C, use 2*stopped >= initial slots; 3 slots means 2 stops. Count a slot once, including partial fills, reset next day. Clarify treatment of pending buy orders; cancel remaining pending entry orders if required to enforce no new entries. No immediate liquidation of existing positions.

## Data and execution
Check existing local/archive data first. If absent, generate 65 weekdays from 0001-01-01 through 0001-03-31, 10 stocks, Korean preset, seed 20261209, 2341 snapshots per stock/day, 09:00–15:30, auction/VI enabled, no HTML. Fixed daily capital 2M KRW, no compounding, sell tax 0.2%, standard fill model; conservative sensitivity if feasible. These are experiment assumptions, not user-specified parameters. Save manifest and hashes, use same data for all policies. Do not tune generator to profit. This Korean preset is not necessarily a strong bear market; report realized synthetic market direction and limitations.

Run from root:
```sh
python compare_dailybot_stops.py --days 1 --output Daily_bot/backtest/results/stop_smoke
python compare_dailybot_stops.py --capital 2000000
```
For completed market generation, rerun with --reuse-market and same parameters/output. Verify manifest config as well as hashes; adapter currently checks hashes and session count only. Do not commit generated bulk data.

## Required validation before treating numbers as results
- Review current settings.yaml, risk/stop_loss.py, main.py and session_slot_runner.py against replay_refill_threshold.py, replay_dynamic_expect_debounce_reserve_stopped_slots.py, replay_dynamic_expect_debounce.py, execution_replay.py, replay_market_traces.py, replay_synthetic_archives.py. Defaults previously checked: 09:30–11:30 entries, 15:15 forced exit, initial 0.71%, refill 0.90%, 3–10 slots, both depth weights 1→0, fixed intraday stop off, daily loss limit 10%. Verify actual replay parity; disclose discrepancies.
- Adapter uses in-memory source modification to reserve.main for C and CLI overrides for B. Replace with explicit narrow backtest-only hooks if necessary. No wholesale rewrites. B currently uses tiny negative threshold for strict inequality and -1e100 for disabling A; prefer direct price comparison and explicit disable, validate missing/zero expected prices and tick offsets.
- Execution replay has separate stop and order lifecycle: current reserve wrapper counts completed BacktestTrade, not necessarily stop submission. Validate partial fills, pending exits, VI and stop-trigger timing. C must use actual initial slot count, not top_n or current capacity. Confirm no new entries after threshold and existing exits still managed. Record threshold timestamp and blocked sessions. Ensure baseline slot behavior unchanged.
- Check fee/tax consistency in engine and report, and check daily loss limit implementation. Verify replay observation cadence against live cadence. No future leakage. Test exact equality for B, one tick below/above, three consecutive observations and reset, C 3-slot and 4-slot boundaries, next-day reset, partial fills, existing exit handling.
- Smoke test all three policies and run existing relevant tests. Fix failures locally and rerun, do not stop at first error. Add tests for any new policy hook. If interrupted, reuse verified data; implement replay resume if needed.
- Report net P&L, noncompounded return, daily average, winning/losing/no-trade days, completed trades and win rate, profit factor, mean win/loss, fees/taxes, stop counts by reason, force exits, daily-close MDD, worst day, unresolved inventory and marked P&L, C blocked-day count and first block times, monthly and stress-day comparison. Distinguish realized vs marked and daily-close vs intraday MDD. Export JSON and daily/trade CSV. Verify identical dates, cash basis, input hashes and costs, no B baseline exits, no A/C anchor exits, no C post-block entries. Report actual results in Korean, not hypothetical figures.

## Status
Remote branch contains only two newly added experiment files. Full generation/replay has not run in ChatGPT. The adapter is not validated against live/replay integration and may require fixes above. Keep main/live untouched. No PR or merge without further user request. Record exact HEAD, commands, test results, limitations and changed files. If execution is blocked, report exact blocker and remaining work; never fabricate results.
