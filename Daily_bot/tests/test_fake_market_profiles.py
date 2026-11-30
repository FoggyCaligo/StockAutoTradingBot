import argparse
import csv
import json
import random
from dataclasses import replace

import pytest

from Daily_bot.backtest.fake_market import (
    MarketConfig, OrderBook, add_market_arguments, config_from_args,
    advance_book, ordinary_bull_config, korean_config, generate_market, adjacent,
)


def test_normal_cli_default_and_explicit_overrides():
    p=argparse.ArgumentParser();add_market_arguments(p)
    cfg=config_from_args(p.parse_args([]))
    assert cfg==korean_config()
    assert (cfg.stocks, cfg.x, cfg.passive_trend_bias, cfg.flow_burst_interval_ticks,
            cfg.flow_burst_strength, cfg.passive_flow_price_impact_bps) == (20, 0, .006, 5, .25, 240)
    assert ordinary_bull_config().stocks == 20
    assert config_from_args(p.parse_args(["--fake-profile","ordinary-bull"]))==ordinary_bull_config()
    assert config_from_args(p.parse_args(['--fake-profile','legacy']))==MarketConfig()
    custom=config_from_args(p.parse_args(['--fake-x','-12','--fake-n','0','--fake-passive-trend-bias','-.25',
                                          '--fake-market-order-probability','0']))
    assert (custom.x,custom.n,custom.passive_trend_bias,custom.market_order_probability)==(-12,0,-.25,0)
    assert custom.max_market_order_levels==1
    assert ordinary_bull_config().x == 0


def test_flat_valuation_has_no_mechanical_price_ratchet():
    book=OrderBook(10000);rng=random.Random(42)
    prices=[]
    cfg=ordinary_bull_config(x=0,n=0,passive_trend_bias=0,flow_burst_strength=0)
    for _ in range(2000):
        advance_book(book,10000,rng,cfg);prices.append(book.last_price)
    assert min(prices)>=10000
    assert max(prices)<=adjacent(10000,1)


def test_aggressive_orders_are_capped_to_one_resting_price_level():
    book=OrderBook(10000);rng=random.Random(17)
    cfg=ordinary_bull_config(market_order_probability=1,market_order_scale=10000)
    for _ in range(50):
        fills=advance_book(book,10000,rng,cfg)
        for side in ['buy','sell']:
            assert len({f.price for f in fills if f.aggressor_side==side})<=1


@pytest.mark.parametrize(
    "ticks_per_day, include_session_end, expected_passive_quantity",
    [(2341, True, 1000), (9361, True, 250), (23400, False, 100), (46800, False, 100)],
)
def test_coarse_steps_scale_only_new_limit_order_quantity(
    monkeypatch, ticks_per_day, include_session_end, expected_passive_quantity
):
    cfg = ordinary_bull_config(
        ticks_per_day=ticks_per_day,
        session_seconds=23400,
        include_session_end=include_session_end,
        base_quantity=100,
        passive_trend_bias=0,
        flow_burst_strength=0,
        market_order_probability=1,
    )
    book = OrderBook(10000)
    rng = random.Random(0)
    monkeypatch.setattr(rng, "uniform", lambda lo, hi: (lo + hi) / 2)
    monkeypatch.setattr(rng, "random", lambda: 0.5)
    submit = book.submit
    limits, market_orders = [], []

    def record_submit(side, quantity, price=None):
        if price is None:
            market_orders.append(quantity)
        else:
            limits.append(quantity)
        return submit(side, quantity, price)

    monkeypatch.setattr(book, "submit", record_submit)
    advance_book(book, 10000, rng, cfg)

    assert limits == [expected_passive_quantity] * 20
    assert market_orders == [50, 50]


@pytest.mark.parametrize(
    "trend_bias, expected_buy, expected_sell",
    [(0.10, 110, 90), (-0.10, 90, 110), (0.0, 100, 100)],
)
def test_passive_trend_bias_tilts_both_sides_without_changing_total_supply(
    monkeypatch, trend_bias, expected_buy, expected_sell
):
    cfg = ordinary_bull_config(
        x=0,
        n=0,
        ticks_per_day=23400,
        session_seconds=23400,
        include_session_end=False,
        base_quantity=100,
        passive_trend_bias=trend_bias,
        flow_burst_strength=0,
        cancellation_probability=0,
        market_order_probability=0,
        depth_imbalance_sigma=0,
    )
    book = OrderBook(10000)
    rng = random.Random(0)
    monkeypatch.setattr(rng, "uniform", lambda lo, hi: (lo + hi) / 2)
    submit = book.submit
    limits = {"buy": [], "sell": []}

    def record_submit(side, quantity, price=None):
        if price is not None:
            limits[side].append(quantity)
        return submit(side, quantity, price)

    monkeypatch.setattr(book, "submit", record_submit)
    advance_book(book, 10000, rng, cfg)

    assert limits["buy"] == [expected_buy] * 10
    assert limits["sell"] == [expected_sell] * 10
    assert sum(limits["buy"]) + sum(limits["sell"]) == 2000


def test_flow_burst_keeps_one_random_side_bias_for_five_ticks(monkeypatch):
    cfg = ordinary_bull_config(
        x=0,
        n=0,
        ticks_per_day=23400,
        session_seconds=23400,
        include_session_end=False,
        passive_trend_bias=0,
        flow_burst_interval_ticks=5,
        flow_burst_strength=.25,
        cancellation_probability=0,
        market_order_probability=0,
        depth_imbalance_sigma=0,
    )
    book = OrderBook(10000)
    rng = random.Random(0)
    draws = iter((.20, -.15))
    monkeypatch.setattr("Daily_bot.backtest.fake_market.signed_uniform", lambda *_: next(draws))

    observed = []
    for _ in range(6):
        advance_book(book, 10000, rng, cfg)
        observed.append(book.flow_burst_bias)

    assert observed == [.20] * 5 + [-.15]


def test_passive_flow_ratio_drives_reference_without_direct_x(tmp_path):
    cfg = ordinary_bull_config(
        stocks=5,
        days=1,
        ticks_per_day=11,
        session_seconds=10,
        include_session_end=True,
        x=0,
        n=0,
        passive_trend_bias=.10,
        flow_burst_strength=0,
        passive_flow_price_impact_bps=100,
    )
    out = generate_market(tmp_path / "flow-reference", cfg, viewer=False)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    trace = out / manifest["files"][0]["path"]
    last_reference = {}
    with trace.open(encoding="utf-8-sig", newline="") as fp:
        for row in csv.DictReader(fp):
            last_reference[row["ticker"]] = json.loads(row["raw_json"])["reference_price"]

    for ticker in manifest["files"][0]["tickers"]:
        previous = manifest["files"][0]["previous_close_by_ticker"][ticker]
        assert last_reference[ticker] == pytest.approx(previous * 1.001)


def test_no_aggressive_arrivals_leave_a_constant_valuation_untraded():
    book=OrderBook(10000);rng=random.Random(3)
    cfg=ordinary_bull_config(market_order_probability=0)
    for _ in range(50):assert advance_book(book,10000,rng,cfg)==[]
    assert book.last_price==10000


def test_reference_draws_are_independent_of_execution_arrivals(tmp_path):
    refs=[]
    for p in [0,1]:
        cfg=ordinary_bull_config(stocks=5,ticks_per_day=20,market_order_probability=p)
        out=generate_market(tmp_path/str(p),cfg,viewer=False)
        with next(out.glob('*.csv')).open(encoding='utf-8-sig') as f:
            refs.append([(r['ticker'],json.loads(r['raw_json'])['reference_price']) for r in csv.DictReader(f)])
    assert refs[0]==refs[1]


def test_unselected_stocks_keep_trading_between_recorded_days(tmp_path):
    cfg=ordinary_bull_config(seed=42,stocks=5,days=3,ticks_per_day=30)
    out=generate_market(tmp_path/'all-stocks',cfg,viewer=False)
    files=json.loads((out/'manifest.json').read_text())['files']
    for previous,current in zip(files,files[1:]):
        assert len(previous['closing_price_by_ticker'])==10
        assert current['previous_close_by_ticker']==previous['closing_price_by_ticker']
    assert all(item['rows']==150 for item in files)


@pytest.mark.parametrize('patch',[{'market_order_probability':-.1},{'market_order_probability':1.1},
    {'max_market_order_levels':-1},{'max_market_order_levels':.5},{'passive_trend_bias':-1},
    {'passive_trend_bias':1},{'passive_trend_bias':float('nan')},{'flow_burst_interval_ticks':0},
    {'flow_burst_interval_ticks':1.5},{'flow_burst_strength':-0.1},{'flow_burst_strength':1},
    {'passive_flow_price_impact_bps':-1},
    {'passive_trend_bias':.8,'flow_burst_strength':.2},{'profile':'unknown'}])
def test_profile_configuration_rejects_invalid_flow_controls(patch):
    with pytest.raises(ValueError):replace(ordinary_bull_config(),**patch).validate()


def test_depth_calibration_is_opt_in_and_explicit_flags_override_file(tmp_path):
    path=tmp_path/'depth.json'
    path.write_text(json.dumps(dict(schema_version=1,depth_imbalance_sigma=.9,depth_imbalance_persistence=.995)))
    p=argparse.ArgumentParser();add_market_arguments(p)
    cfg=config_from_args(p.parse_args(['--fake-depth-calibration',str(path)]))
    assert cfg.depth_imbalance_sigma==.9
    cfg=config_from_args(p.parse_args(['--fake-depth-calibration',str(path),'--fake-depth-imbalance-sigma','0']))
    assert cfg.depth_imbalance_sigma==0


def test_depth_shocks_do_not_change_exogenous_reference_draws(tmp_path):
    refs=[]
    for sigma in [0,.9]:
        cfg=ordinary_bull_config(stocks=5,ticks_per_day=30,depth_imbalance_sigma=sigma)
        out=generate_market(tmp_path/str(sigma),cfg,viewer=False)
        with next(out.glob('*.csv')).open(encoding='utf-8-sig')as fp:
            refs.append([(r['ticker'],json.loads(r['raw_json'])['reference_price'])for r in csv.DictReader(fp)])
    assert refs[0]==refs[1]


def test_depth_shocks_do_not_create_an_upward_ratchet_at_flat_reference():
    book=OrderBook(10000);rng=random.Random(123)
    cfg=ordinary_bull_config(x=0,n=0,passive_trend_bias=0,flow_burst_strength=0,
                             depth_imbalance_sigma=1.)
    prices=[]
    for _ in range(1000):
        advance_book(book,10000,rng,cfg);prices.append(book.last_price)
    assert min(prices)>=10000 and max(prices)<=10010


def test_twenty_stock_year_one_run_keeps_all_previous_closes(tmp_path):
    cfg=ordinary_bull_config(stocks=20,days=2,start_date='0001-01-01',ticks_per_day=20,
                             passive_trend_bias=0,flow_burst_strength=0,depth_imbalance_sigma=.9)
    out=generate_market(tmp_path/'twenty',cfg,viewer=False)
    manifest=json.loads((out/'manifest.json').read_text())
    assert manifest['model_version']==3
    assert [f['path']for f in manifest['files']]==['fake_market_traces_00010101.csv','fake_market_traces_00010102.csv']
    assert all(len(f['tickers'])==20 and f['rows']==400 for f in manifest['files'])
    assert manifest['files'][1]['previous_close_by_ticker']==manifest['files'][0]['closing_price_by_ticker']


@pytest.mark.parametrize('patch',[dict(depth_imbalance_sigma=float('nan')),dict(depth_imbalance_sigma=-1),
    dict(depth_imbalance_sigma=4),dict(depth_imbalance_persistence=1),dict(depth_imbalance_persistence=-.1),
    dict(profile='legacy',depth_imbalance_sigma=1)])
def test_invalid_depth_shock_controls_fail_before_generation(patch):
    with pytest.raises(ValueError):replace(ordinary_bull_config(),**patch).validate()


def test_calibration_price_samples_are_used_without_strategy_threshold_fitting(tmp_path):
    cfg=ordinary_bull_config(stocks=5,ticks_per_day=2,passive_trend_bias=0,
                             flow_burst_strength=0,initial_price_samples=(13220,))
    out=generate_market(tmp_path/'prices',cfg,viewer=False)
    manifest=json.loads((out/'manifest.json').read_text())
    assert set(manifest['files'][0]['previous_close_by_ticker'].values())=={13220}
    assert manifest['model_version']==3


@pytest.mark.parametrize('prices',[(0,),(-1,),('1000',),(1000.,)])
def test_invalid_price_calibration_is_rejected(prices):
    with pytest.raises(ValueError):replace(ordinary_bull_config(),initial_price_samples=prices).validate()


