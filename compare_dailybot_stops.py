"""Isolated three-policy experiment using existing Korean generator and replay.
Run from repository root: python compare_dailybot_stops.py
No live orders or production source modifications.
"""
import argparse
import hashlib
import inspect
import json
import subprocess
import sys
from collections import Counter
from dataclasses import asdict
from datetime import date, timedelta
from pathlib import Path
from zipfile import ZipFile
from Daily_bot.backtest import fake_market, replay_synthetic_archives as archive
from Daily_bot.backtest import replay_refill_threshold as runner
from Daily_bot.backtest import replay_dynamic_expect_debounce_reserve_stopped_slots as reserve
from Daily_bot.backtest import replay_market_traces as base

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--output', type=Path, default=Path('Daily_bot/backtest/results/stop_comparison_20261209'))
    ap.add_argument('--capital', type=int, default=2000000)
    ap.add_argument('--seed', type=int, default=20261209)
    ap.add_argument('--fill-model', choices=['standard','conservative'], default='standard')
    ap.add_argument('--days', type=int, default=65, help='Use 1 for smoke test; 65 for quarter')
    ap.add_argument('--reuse-market', action='store_true')
    args = ap.parse_args()
    if args.capital <= 0 or not 1 <= args.days <= 65:
        ap.error('positive capital and 1..65 sessions required')
    out = args.output
    out.mkdir(parents=True, exist_ok=args.reuse_market)
    data = out/'market'
    cfg = fake_market.korean_config(seed=args.seed, start_date='0001-01-01', days=args.days, stocks=10, auction_vi=True)
    if not args.reuse_market:
        fake_market.generate_market(data, cfg, viewer=False, archive_months=True)
    manifest = json.loads((data/'manifest.json').read_text(encoding='utf-8'))
    if len(manifest['files']) != args.days:
        raise RuntimeError('Unexpected market session count')
    expected = {f['path']: f['sha256'] for f in manifest['files']}
    base.DEFAULT_SELL_TAX_RATE = .002
    source = inspect.getsource(reserve.main)
    needle = '        adjusted_limit = max(0, position_limit - state["dynamic_stop_count"])'
    if source.count(needle) != 1:
        raise RuntimeError('Reserve runner changed; review experiment adapter')
    modified = source.replace(needle, '        if position_limit > 0 and 2 * state["dynamic_stop_count"] >= position_limit:\n            state["current_refill_capacity"] = 0\n            return False\n'+needle)
    namespace = dict(vars(reserve))
    exec(compile(modified, '<half-slot-stop>', 'exec'), namespace)
    half_main = namespace['main']
    original_reserve, original_runner = reserve.main, runner.main
    results = {k: {'days': [], 'trades': []} for k in ('baseline','entry_anchor','half_slots')}
    seen = set()
    for path in sorted(data.glob('*.zip')):
        with ZipFile(path) as z:
            for name in sorted(z.namelist()):
                if not name.endswith('.csv'): continue
                raw = z.read(name)
                if name in seen or hashlib.sha256(raw).hexdigest() != expected.get(name):
                    raise RuntimeError('Duplicate or mismatched market file: '+name)
                seen.add(name)
                for mode, report in results.items():
                    rows = archive.load_csv_bytes(raw)
                    day = rows[0].session_date
                    reserve.main = half_main if mode == 'half_slots' else original_reserve
                    def variant_main():
                        old = sys.argv[:]
                        try:
                            if mode == 'entry_anchor':
                                sys.argv += ['--dynamic-expect-stop-threshold=-1e100','--entry-anchor-stop-threshold=-5e-324','--entry-anchor-stop-consecutive','3']
                            original_runner()
                        finally:
                            sys.argv = old
                    runner.main = variant_main
                    try:
                        trades = archive.replay_day(rows, args.capital, args.fill_model)
                    finally:
                        runner.main, reserve.main = original_runner, original_reserve
                    daily = []
                    for t in trades:
                        gross = t.sell_amount_krw-t.buy_amount_krw
                        cost = (t.buy_amount_krw+t.sell_amount_krw)*base.DEFAULT_FEE_RATE+t.sell_amount_krw*base.DEFAULT_SELL_TAX_RATE
                        daily.append(dict(asdict(t),gross_pnl_krw=gross,cost_krw=cost,net_pnl_krw=gross-cost))
                    if mode == 'entry_anchor' and any(t['exit_reason']=='dynamic_expect_stop' for t in daily):
                        raise RuntimeError('Baseline stop unexpectedly active in B')
                    if mode != 'entry_anchor' and any(t['exit_reason']=='entry_anchor_expect_stop' for t in daily):
                        raise RuntimeError('Entry-anchor stop unexpectedly active')
                    report['trades'].extend(daily)
                    net = sum(t['net_pnl_krw'] for t in daily)
                    report['days'].append(dict(date=day,trades=len(daily),gross_pnl_krw=sum(t['gross_pnl_krw'] for t in daily),cost_krw=sum(t['cost_krw'] for t in daily),net_pnl_krw=net,unresolved_inventory=getattr(trades,'unresolved_inventory',[]),marked_net_pnl_krw=sum(s['marked_net_pnl'] for s in trades.execution_sessions) if hasattr(trades,'execution_sessions') else net))
                    print(day,mode,net,flush=True)
                (out/'progress.json').write_text(json.dumps(results,indent=2,default=str),encoding='utf-8')
    if seen != set(expected):
        raise RuntimeError('Missing market files')
    summaries = {}
    for mode, report in results.items():
        days,trades = report['days'],report['trades']
        assert len(days)==args.days
        s = archive.summarize(days,trades,args.capital)
        p = sum(max(0,t['net_pnl_krw']) for t in trades)
        l = -sum(min(0,t['net_pnl_krw']) for t in trades)
        s.update(worst_daily_pnl_krw=min(d['net_pnl_krw'] for d in days),trade_profit_factor=p/l if l else None)
        summaries[mode]=s
    result = dict(head=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),config=asdict(cfg),capital=args.capital,capital_policy='fixed daily, no compounding',fill_model=args.fill_model,market_manifest=manifest,summaries=summaries,detail=results,validation_status='experimental adapter; see handoff for required execution-path checks')
    (out/'report.json').write_text(json.dumps(result,indent=2,default=str),encoding='utf-8')
    print(json.dumps(summaries,indent=2))

if __name__=='__main__':
    main()
