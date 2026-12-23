"""Start four isolated backtests; no broker or trading process is started."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from Daily_bot.backtest.fake_market import generate_market, korean_config
from Daily_bot.backtest.replay_db_builder import build_replay_db_from_logs

ROOT = Path(__file__).resolve().parents[2]
BACKTEST = ROOT / "Daily_bot" / "backtest"


def run(out: Path, name: str, module: str, args: list[str]):
    log = out / (name + ".log")
    command = [sys.executable, "-u", "-m", module, *args]
    print(f"START {name}: {log}", flush=True)
    with log.open("w", encoding="utf-8") as stream:
        stream.write(json.dumps(command, ensure_ascii=False) + "\n")
        stream.flush()
        result = subprocess.run(command, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT)
    print(f"END {name}: exit={result.returncode}", flush=True)
    return result.returncode


def common_replay(db, out, offset, capital):
    return ["--db", str(db), "--refill-min-expected-return", "0.90",
            "--starting-capital-krw", str(capital), "--sell-tick-offset", str(offset),
            "--ignore-selected-signals", "--ignore-actual-fill-exits",
            "--out", str(out)]


def real_pair(out, capital):
    logs = ROOT / "Daily_bot" / "logs"
    db = build_replay_db_from_logs(logs, out / "real_input.sqlite3")
    return {f"real_{label}": run(out, f"real_{label}", "Daily_bot.backtest.replay_refill_threshold",
                                common_replay(db, out / f"real_{label}.csv", offset, capital))
            for label, offset in (("before", 1), ("after", 0))}


def fake_pair(out, capital, fake_days):
    archives = []
    for marker in BACKTEST.rglob("dailybot_korean_mixed_0001_01.zip"):
        if all((marker.parent / f"dailybot_korean_mixed_0001_{m:02d}.zip").is_file() for m in range(1, 7)):
            archives.append(marker)
    if archives:
        source = max(archives, key=lambda p: p.stat().st_mtime).parent
        print(f"Synthetic source: existing six-month archives: {source}", flush=True)
        (out / "fake_source.txt").write_text(str(source), encoding="utf-8")
        return {f"fake_{label}": run(out, f"fake_{label}", "Daily_bot.backtest.replay_synthetic_archives",
                                   ["--input", str(source), "--output", str(out / f"fake_{label}"),
                                    "--capital", str(capital), "--sell-tick-offset", str(offset)])
                for label, offset in (("before", 1), ("after", 0))}
    source = out / "fake_input"
    print(f"Synthetic source: generate {fake_days} sessions, Korean profile, seed=42", flush=True)
    generate_market(source, korean_config(seed=42, days=fake_days), viewer=False)
    db = build_replay_db_from_logs(source, out / "fake_input.sqlite3", market_pattern="fake_market_traces_*.csv")
    return {f"fake_{label}": run(out, f"fake_{label}", "Daily_bot.backtest.replay_refill_threshold",
                                common_replay(db, out / f"fake_{label}.csv", offset, capital))
            for label, offset in (("before", 1), ("after", 0))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--capital", type=int, default=1_000_000)
    parser.add_argument("--fake-days", type=int, default=5)
    args = parser.parse_args()
    out = (args.out_dir or BACKTEST / "results" / f"sell_target_ab_{datetime.now():%Y%m%d_%H%M%S}").resolve()
    out.mkdir(parents=True, exist_ok=False)
    print(f"RESULTS {out}", flush=True)
    result = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = {"real": pool.submit(real_pair, out, args.capital),
                "fake": pool.submit(fake_pair, out, args.capital, args.fake_days)}
        for name, job in jobs.items():
            try:
                result.update(job.result())
            except Exception as exc:
                print(f"ERROR {name}: {exc!r}", flush=True)
                result[name] = str(exc)
    (out / "status.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if len(result) == 4 and all(value == 0 for value in result.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
