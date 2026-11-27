from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from app.agents.regime import CALM, STRESSED
from app.backtest.engine import Panel, Params, build_panel, sharpe, simulate, walk_forward
from app.backtest.benchmarks import lump_sum, monthly
from app.backtest.metrics import (curve_stats, expectancy, max_drawdown, monte_carlo, trade_stats,
                                  yearly_returns)
from app.data.earnings import near_earnings
from app.config import Costs, Limits

L = Limits(start_balance=100_000, kill_switch_drawdown=0.99)
FREE = Costs(pct_per_side=0.0, commission=0.0, fx_pct=0.0)
P = Params(stop_mult=2.0, reward_to_risk=2.0, max_hold=5, setups="both")


def panel(opens, highs, lows, closes, signal_days=(0,), atr=2.0, regime=CALM, n_tickers=1):
    T = len(closes)
    col = lambda a: np.column_stack([np.array(a, dtype=float)] * n_tickers)
    sig = np.zeros((T, n_tickers), dtype=bool)
    for d in signal_days:
        sig[d] = True
    return Panel(pd.bdate_range("2024-01-01", periods=T), [f"T{k}" for k in range(n_tickers)],
                 col(opens), col(highs), col(lows), col(closes), np.full((T, n_tickers), atr),
                 np.full((T, n_tickers), 80.0), sig, np.zeros((T, n_tickers), dtype=bool),
                 np.full(T, regime))


def run(p, **kw):
    return simulate(p, 0, len(p.dates) - 1, kw.pop("params", P), kw.pop("limits", L), kw.pop("costs", FREE))


def test_entry_is_next_day_open_and_target_exit():
    # signal on day 0, buy at day 1 open (100). ATR 2: stop 96, target 108.
    res = run(panel([99, 100, 103, 106], [99, 102, 105, 109], [99, 99, 102, 105], [99, 101, 104, 108]))
    (t,) = res.trades
    assert t["opened"] == "2024-01-02" and t["entry"] == 100 and t["stop"] == 96 and t["target"] == 108
    assert t["exit_reason"] == "target" and t["exit"] == 108 and t["hold_days"] == 2
    assert t["amount"] == pytest.approx(10_000)  # 10% cap binds with a 4% stop
    assert t["net_profit"] == pytest.approx(800) and res.equity[-1] == pytest.approx(100_800)


def test_stop_exit_and_stop_wins_when_both_hit_same_day():
    res = run(panel([99, 100, 100], [99, 101, 109], [99, 99, 95], [99, 100, 100]))
    (t,) = res.trades
    assert t["exit_reason"] == "stop" and t["exit"] == 96 and t["net_profit"] == pytest.approx(-400)


def test_gap_through_stop_fills_at_the_worse_open():
    res = run(panel([99, 100, 90], [99, 101, 91], [99, 99, 89], [99, 100, 90]))
    (t,) = res.trades
    assert t["exit_reason"] == "stop (gap)" and t["exit"] == 90 and t["net_profit"] == pytest.approx(-1000)


def test_stop_can_hit_on_the_entry_day():
    res = run(panel([99, 100, 100], [99, 101, 100], [99, 95, 100], [99, 96, 100]))
    assert res.trades[0]["exit_reason"] == "stop" and res.trades[0]["hold_days"] == 0


def test_time_exit():
    flat = [100] * 9
    res = run(panel(flat, [101] * 9, [99] * 9, flat))
    (t,) = res.trades
    assert t["exit_reason"] == "time" and t["hold_days"] == 5 and t["net_profit"] == pytest.approx(0)


def test_costs_are_charged_both_ways():
    flat = [100] * 9
    res = run(panel(flat, [101] * 9, [99] * 9, flat), costs=Costs(pct_per_side=0.001, commission=1.0, fx_pct=0.0))
    t = res.trades[0]
    # 10,000 buys 10,000/100.1 units; sold at 100 less 0.1%; plus 1 each way
    expected = 10_000 / 100.1 * 100 * 0.999 - 1 - (10_000 + 1)
    assert t["net_profit"] == pytest.approx(expected) and t["net_profit"] < -20


def test_no_signal_no_trade_and_stressed_market_blocks():
    flat = [100] * 6
    assert run(panel(flat, flat, flat, flat, signal_days=())).trades == []
    res = run(panel(flat, flat, flat, flat, regime=STRESSED))
    assert res.trades == [] and sum(res.vetoes.values()) == 1


def test_invested_never_exceeds_60_percent():
    flat = [100.0] * 8
    res = run(panel(flat, [101] * 8, [99] * 8, flat, n_tickers=10), params=replace(P, max_hold=50))
    assert len(res.trades) == 6  # 6 x 10% = 60%
    assert res.exposure.max() <= 0.60 + 1e-9
    assert any("60%" in k for k in res.vetoes)


def test_daily_loss_limit_blocks_next_day():
    # 6 positions of 10% each are stopped out 30% lower in a day: the account loses 18%.
    o = [100, 100, 100, 100, 100, 100]
    h = [100, 100, 100, 100, 100, 100]
    lo = [100, 100, 65, 100, 100, 100]
    c = [100, 100, 65, 100, 100, 100]
    p = panel(o, h, lo, c, signal_days=(0, 2), atr=15.0, n_tickers=6)
    limits = replace(L, risk_per_trade=1.0)  # let the 10% cap decide the size
    res = run(p, limits=limits, params=replace(P, stop_mult=2.0, max_hold=50))
    opened = sorted({t["opened"] for t in res.trades})
    assert opened == ["2024-01-02"]  # the day-2 signals were blocked on day 3
    assert res.vetoes.get("Daily loss limit") == 6


def test_signal_on_last_day_is_not_traded():
    flat = [100] * 4
    assert run(panel(flat, flat, flat, flat, signal_days=(3,))).trades == []


def synthetic_prices(n=900, tickers=("SPY", "AAA", "BBB"), seed=2):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2019-01-01", periods=n)
    out = {}
    for k, t in enumerate(tickers):
        close = 100 * np.cumprod(1 + rng.normal(0.0006, 0.011 + 0.002 * k, n))
        open_ = np.concatenate([[100], close[:-1]]) * (1 + rng.normal(0, 0.002, n))
        out[t] = pd.DataFrame({"Open": open_, "High": np.maximum(open_, close) * 1.004,
                               "Low": np.minimum(open_, close) * 0.996, "Close": close,
                               "Volume": rng.integers(1e6, 3e6, n).astype(float)}, index=idx)
    return out


def test_future_prices_cannot_change_past_results():
    prices = synthetic_prices()
    full = build_panel(prices, list(prices))
    cut = 700
    changed = {t: df.copy() for t, df in prices.items()}
    for df in changed.values():
        df.iloc[cut:, :4] *= 3.0  # rewrite the future
    other = build_panel(changed, list(prices))
    a = simulate(full, 250, cut - 1, P, L, FREE)
    b = simulate(other, 250, cut - 1, P, L, FREE)
    assert a.trades == b.trades and len(a.trades) > 0
    np.testing.assert_allclose(a.equity, b.equity)


def test_walk_forward_runs_and_only_reports_unseen_days():
    prices = synthetic_prices()
    p = build_panel(prices, list(prices))
    grid = [P, replace(P, max_hold=10), replace(P, setups="pullback")]
    res, log = walk_forward(p, "2021-01-01", L, FREE, grid=grid, train_days=300, step=100, min_trades=1)
    assert res.dates[0] >= pd.Timestamp("2021-01-01") and len(res.equity) == len(res.dates)
    assert len(log) == int(np.ceil(len(res.dates) / 100))
    assert all(t["opened"] >= "2021-01-01" for t in res.trades)
    assert all(w["to"] >= w["from"] for w in log)


def test_metrics():
    eq = np.array([100, 110, 99, 120.0])
    assert max_drawdown(eq) == pytest.approx(-0.1)
    dates = pd.to_datetime(["2023-12-29", "2024-06-28", "2024-12-31", "2025-12-31"])
    s = curve_stats(eq, dates, 100)
    assert s["total_return"] == pytest.approx(0.2) and s["final_value"] == 120
    y = yearly_returns(eq, dates, 100)
    assert y[2023] == 0 and y[2024] == pytest.approx(-0.01) and y[2025] == pytest.approx(120 / 99 - 1)
    assert sharpe(np.array([100.0, 100.0])) == 0
    trades = [{"net_profit": 30, "return_pct": 3, "hold_days": 2, "exit_reason": "target", "r_multiple": 1.5},
              {"net_profit": -10, "return_pct": -1, "hold_days": 4, "exit_reason": "stop", "r_multiple": -0.5},
              {"net_profit": 5, "return_pct": 1, "hold_days": 1, "exit_reason": "still open at end of test"}]
    ts = trade_stats(trades)
    assert ts["trades"] == 2 and ts["still_open"] == 1 and ts["win_rate"] == 50
    assert ts["profit_factor"] == 3 and ts["avg_win"] == 30 and ts["avg_loss"] == -10
    assert ts["expectancy"] == 10 and ts["expectancy_r"] == 0.5 and ts["expectancy_pct"] == 1
    assert "Only 2 closed trades" in ts["expectancy_warning"]
    many = [{"net_profit": 1.0, "return_pct": 0.1, "r_multiple": 0.2}] * 50
    assert expectancy(many)["expectancy_warning"] is None and expectancy([])["expectancy"] is None


def test_monte_carlo():
    rng = np.random.default_rng(0)
    trades = [{"account_return": float(x)} for x in rng.normal(0.001, 0.004, 500)]
    a, b = monte_carlo(trades, runs=200), monte_carlo(trades, runs=200)
    assert a == b  # same seed, same answer
    r = a["reshuffle"]
    assert r["worst_drawdown"] <= r["bad_case_drawdown"] <= r["median_drawdown"] < 0
    s = a["resample"]
    assert s["poor_case_return"] < s["median_return"] < s["good_case_return"]
    assert 0 <= s["chance_of_loss"] <= 100
    assert monte_carlo([], runs=10) == {"runs": 0}


def test_currency_fee_modes():
    each = Costs()  # default: you trade in pounds, so every US buy and sell is converted
    assert each.side == pytest.approx(0.0085) and each.deposit == 0 and each.commission == 0
    once = Costs(fx_mode="once")
    assert once.side == pytest.approx(0.001) and once.deposit == pytest.approx(0.0075)


def test_market_filter_blocks_buys_below_the_200_day_average():
    flat = [100] * 6
    p = panel(flat, [101] * 6, [99] * 6, flat, signal_days=(0, 2))
    p.market_ok = np.array([False, True, True, True, True, True])
    res = run(p)
    assert [t["opened"] for t in res.trades] == ["2024-01-04"]  # the day-0 signal was blocked
    assert res.vetoes["SPY is below its 200-day average"] == 1


def test_earnings_filter():
    dates = pd.bdate_range("2024-01-01", periods=8)
    flag = near_earnings(dates, ["2024-01-04"], 2)  # Thursday
    assert flag.tolist() == [False, True, True, True, False, False, False, False]
    assert not near_earnings(dates, [], 2).any()
    flat = [100] * 8
    p = panel(flat, [101] * 8, [99] * 8, flat, signal_days=(1, 5))
    p.earnings = flag.reshape(-1, 1)
    res = run(p)
    assert [t["opened"] for t in res.trades] == ["2024-01-09"]
    assert res.vetoes["Earnings report within 2 days"] == 1


def test_kill_switch_stops_new_trades_until_switched_back_on():
    # Two 30% positions bought at 100 fall to 80: the pot falls 12%.
    T = 14
    o = [100.0] * 2 + [80.0] * (T - 2)
    p = panel(o, o, o, o, signal_days=(0, 4, 8), atr=25.0, n_tickers=2)
    limits = replace(L, kill_switch_drawdown=0.10, kill_cooloff_days=4, risk_per_trade=1.0,
                     daily_loss_limit=0.99, max_position=0.30)
    res = run(p, limits=limits, params=replace(P, stop_mult=1.0, max_hold=2))
    assert res.kills == ["2024-01-03"]
    opened = sorted({t["opened"] for t in res.trades})
    assert opened == ["2024-01-02", "2024-01-12"]  # day-4 signals blocked, day-8 signals allowed
    assert res.vetoes["Kill switch is on"] == 2
    assert all("r_multiple" in t for t in res.trades)


def test_r_multiple():
    res = run(panel([99, 100, 103, 106], [99, 102, 105, 109], [99, 99, 102, 105], [99, 101, 104, 108]))
    assert res.trades[0]["r_multiple"] == pytest.approx(2.0)  # target is 2x the risk
    res = run(panel([99, 100, 100], [99, 101, 109], [99, 99, 95], [99, 100, 100]))
    assert res.trades[0]["r_multiple"] == pytest.approx(-1.0)


def test_benchmarks_after_costs():
    dates = pd.bdate_range("2024-01-01", periods=70)
    px = pd.DataFrame({"Open": 100.0, "Close": np.linspace(100, 120, 70)}, index=dates)
    prices = {"A": px, "B": px}
    mix = {"A": 0.5, "B": 0.5}
    free = lump_sum(prices, mix, 10_000, dates, FREE)
    assert free[0] == pytest.approx(10_000) and free[-1] == pytest.approx(12_000)
    paid = lump_sum(prices, mix, 10_000, dates, Costs(pct_per_side=0.001, fx_pct=0.0075, fx_mode="per_trade"))
    assert paid[-1] == pytest.approx(12_000 / 1.0085)
    lazy = monthly(prices, mix, 12_000, dates, FREE, months=12)
    # 70 business days from 1 Jan 2024 cover Jan-Apr: 4 of 12 instalments invested
    assert lazy[0] == pytest.approx(12_000)
    assert lazy[-1] == pytest.approx(8_000 + 4_000 * 1.2)
