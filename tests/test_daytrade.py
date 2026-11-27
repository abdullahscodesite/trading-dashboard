"""Day trading: formulas, setups, the backtest rules and costs, and the live checks."""
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from app import day_live, store
from app.agents import daytrade as dt
from app.backtest import intraday as bt


def session(day="2026-11-18", opens=None, volume=1000.0, pre=(100.0, 101.0, 99.5), minutes=5, n=78):
    """One day of bars: three pre-market bars, then n regular bars from 09:30."""
    rows, idx = [], []
    for k, px in enumerate(pre):
        idx.append(pd.Timestamp(f"{day} 08:{k * 5:02d}"))
        rows.append((px, px, px, px, 0.0))
    opens = opens if opens is not None else [100.0] * n
    for k, o in enumerate(opens):
        idx.append(pd.Timestamp(f"{day} 09:30") + pd.Timedelta(minutes=minutes * k))
        rows.append((o, o + 0.2, o - 0.2, o + 0.1, volume))
    return pd.DataFrame(rows, index=pd.DatetimeIndex(idx), columns=["Open", "High", "Low", "Close", "Volume"])


def days(n, **kw):
    dates = pd.bdate_range(end="2026-11-18", periods=n)
    return pd.concat([session(d.date().isoformat(), **kw) for d in dates])


# --- formulas ---------------------------------------------------------------------------------
def test_vwap_is_volume_weighted_typical_price():
    df = session(opens=[100, 110], n=2)
    df.loc[df.index[-1], "Volume"] = 3000
    p = dt.prepare(df)
    tp = ((df["High"] + df["Low"] + df["Close"]) / 3).iloc[-2:]
    expected = (tp.iloc[0] * 1000 + tp.iloc[1] * 3000) / 4000
    assert p["vwap"].iloc[-1] == pytest.approx(expected)


def test_gap_premarket_and_opening_range():
    df = pd.concat([session("2026-11-17", opens=[100] * 6, n=6), session("2026-11-18", opens=[102, 103, 101, 104, 105, 106], n=6,
                                                                             pre=(101.0, 103.5, 100.5))])
    p = dt.prepare(df)
    today = p[p["day"] == "2026-11-18"]
    assert today["gap"].iloc[0] == pytest.approx(102 / 100.1 - 1)        # today's open / yesterday's close
    assert today["pm_high"].iloc[0] == 103.5 and today["pm_low"].iloc[0] == 100.5
    hi, lo, k = dt.opening_range(today.reset_index(drop=True), 15)      # three 5-minute bars
    assert (hi, lo, k) == (pytest.approx(103.2), pytest.approx(100.8), 2)


def test_relative_volume_compares_with_the_same_time_on_earlier_days():
    df = days(12)
    last_day = df.index[-1].date().isoformat()
    df.loc[[i for i in df.index if i.date().isoformat() == last_day and i.hour >= 9], "Volume"] = 3000.0
    p = dt.prepare(df)
    assert p[p["day"] == last_day]["rvol"].iloc[5] == pytest.approx(3.0)
    assert p["rvol"].iloc[0] != p["rvol"].iloc[0]       # first sessions: not enough history (NaN)


def test_intraday_atr_is_wilder_true_range():
    p = dt.prepare(days(1))
    assert p["atr"].iloc[-1] == pytest.approx(0.4, rel=0.05)    # every bar is 0.4 wide with small gaps


# --- setups and exits ---------------------------------------------------------------------------
def test_orb_signal_enters_next_bar_and_stops_first_when_both_hit():
    opens = [100, 100, 100, 101, 101.5] + [101] * 10
    p = dt.prepare(session(opens=opens, n=len(opens)))
    bars = p.reset_index().rename(columns={"index": "time"})
    i, stop = dt.signal_index(bars, "orb15")
    assert i == 3 and stop == pytest.approx(99.8)     # first close above the 15-minute high, stop at its low
    j, px, why = dt.simulate_exit(bars, 4, 101.5, 101.4, 101.6)   # bar 4 touches both
    assert why == "stop" and px == 101.4


def test_trades_are_sold_by_1550():
    opens = [100, 100, 100, 101] + [101.1] * 74
    p = dt.prepare(session(opens=opens, n=len(opens)))
    c = dt.candidates(p, "AAA", ("orb15",))
    assert len(c) and (c["exit_reason"] == "close before 16:00").all()
    assert (pd.to_datetime(c["exit_time"]).dt.strftime("%H:%M") == "15:50").all()


def test_no_entries_after_1530():
    opens = [100] * 73 + [105] * 5            # breaks out only at 15:35
    p = dt.prepare(session(opens=opens, n=len(opens)))
    assert dt.candidates(p, "AAA", ("orb15",)).empty


def test_live_signal_applies_the_filters():
    opens = [100, 100, 100, 101, 101.5, 101.6]
    p = dt.prepare(session(opens=opens, n=len(opens)))
    sig = dt.live_signal(p, dt.Config("orb15"), "2026-11-18")
    assert sig and sig["setup"] == "orb15" and sig["stop"] < sig["price"] < sig["target"]
    assert dt.live_signal(p, dt.Config("orb15", rvol_min=1.5), "2026-11-18") is None   # no rvol history: blocked


# --- backtest rules and costs ------------------------------------------------------------------
def trade(day, minute, pnl_sign=1, ticker="AAA", entry=100.0, stop=99.0):
    t0 = pd.Timestamp(f"{day} 10:00") + pd.Timedelta(minutes=minute)
    return {"ticker": ticker, "day": day, "setup": "orb15", "stop_mode": "range", "r": 2.0, "entry_time": t0,
            "exit_time": t0 + pd.Timedelta(minutes=10), "entry": entry, "stop": stop, "target": 102.0,
            "exit": 102.0 if pnl_sign > 0 else 99.0, "exit_reason": "x", "risk_pct": 0.01, "rvol": 1.0, "gap": 0.0,
            "above_vwap": True, "above_pmh": True, "atr_pct": 0.002, "signal_min": 600}


USD = bt.DayCosts(0.0, 0.0, "no costs")


def test_at_most_three_trades_a_day():
    t = pd.DataFrame([trade("2026-11-18", m, 1, f"T{m}") for m in range(0, 100, 20)])
    assert len(bt.apply_rules(t, 10_000, 1.3, USD)) == 3


def test_stops_for_the_day_after_two_losses():
    t = pd.DataFrame([trade("2026-11-18", 0, -1, "A"), trade("2026-11-18", 15, -1, "B"), trade("2026-11-18", 30, 1, "C")])
    out = bt.apply_rules(t, 10_000, 1.3, USD)
    assert list(out["ticker"]) == ["A", "B"]


def test_risk_is_half_a_percent_capped_by_position_size():
    t = pd.DataFrame([trade("2026-11-18", 0, -1, entry=100.0, stop=90.0)])     # wide stop: risk binds
    out = bt.apply_rules(t, 10_000, 1.0, USD)
    assert out["pnl"].iloc[0] == pytest.approx(-0.005 * 10_000 * 0.1, rel=1e-6) or out["amount"].iloc[0] <= 1000 + 1e-6
    t2 = pd.DataFrame([trade("2026-11-18", 0, -1, entry=100.0, stop=99.9)])     # tight stop: the 10% cap binds
    out2 = bt.apply_rules(t2, 10_000, 1.0, USD)
    assert out2["amount"].iloc[0] == pytest.approx(1000.0)


def test_gbp_conversion_costs_turn_a_small_win_into_a_loss():
    t = pd.DataFrame([{**trade("2026-11-18", 0, 1), "exit": 100.5}])           # +0.5% before costs
    gbp, usd = bt.cost_sets()["GBP"], bt.cost_sets()["USD"]
    assert bt.apply_rules(t, 10_000, 1.3, usd)["pnl"].iloc[0] > 0
    out = bt.apply_rules(t, 10_000, 1.3, gbp)
    assert out["pnl"].iloc[0] < 0 and out["cost_r"].iloc[0] > 1.0                # 1.7% round trip > 1 R here


def test_event_window_and_policies():
    t = pd.DataFrame([trade("2026-12-09", 230)])                                  # entry 13:50, Fed at 14:00
    win = bt.event_windows([{"day": "2026-12-09", "time_ny": "14:00"}], bt.DayRules())
    assert bt.apply_rules(t, 10_000, 1.3, USD, windows=win).empty
    t2 = pd.DataFrame([trade("2026-12-09", 0)])
    ev = {"2026-12-09"}
    assert bt.apply_rules(t2, 10_000, 1.3, USD, event_days=ev, policy="skip").empty
    half = bt.apply_rules(t2, 10_000, 1.3, USD, event_days=ev, policy="half")
    full = bt.apply_rules(t2, 10_000, 1.3, USD, event_days=ev, policy="trade")
    assert half["pnl"].iloc[0] == pytest.approx(full["pnl"].iloc[0] / 2)


def test_walk_forward_stays_out_when_training_loses():
    d = [x.date().isoformat() for x in pd.bdate_range("2026-01-01", periods=40)]
    rows = [{**trade(day, 0, -1), "ticker": f"T{k}"} for day in d for k in range(3)]
    c = pd.DataFrame(rows)
    out, log = bt.walk_forward(c, [dt.Config("orb15")], d, 10_000, 1.3, USD, train=20, test=10, min_trades=5)
    assert out.empty and all(w["stay_out"] for w in log)
    forced, _ = bt.walk_forward(c, [dt.Config("orb15")], d, 10_000, 1.3, USD, train=20, test=10, min_trades=5,
                                allow_stay_out=False)
    assert len(forced) and (forced["pnl"] < 0).all()


def test_monte_carlo_on_days():
    rows = [trade(d.date().isoformat(), 0, 1 if k % 2 else -1) for k, d in enumerate(pd.bdate_range("2026-01-01", periods=30))]
    t = bt.apply_rules(pd.DataFrame(rows), 10_000, 1.0, USD)
    mc = bt.monte_carlo_days(t, 10_000, runs=200)
    assert mc["runs"] == 200 and 0 <= mc["chance_beats_doing_nothing_pct"] <= 100
    assert mc["poor_case_total_pct"] <= mc["median_total_pct"] <= mc["good_case_total_pct"]


# --- live day trading ----------------------------------------------------------------------------
def test_live_risk_rules():
    ny = datetime(2026, 11, 18, 11, 0, tzinfo=day_live.NY)
    ok = {"taken": 0, "losses": 0, "pnl_gbp": 0.0}
    assert day_live.risk_check(ok, 10_000, ny) is None
    assert "3 day trades" in day_live.risk_check({**ok, "taken": 3}, 10_000, ny)
    assert "2 losing" in day_live.risk_check({**ok, "losses": 2}, 10_000, ny)
    assert "1.5%" in day_live.risk_check({**ok, "pnl_gbp": -150.0}, 10_000, ny)
    assert "15:30" in day_live.risk_check(ok, 10_000, ny.replace(hour=15, minute=31))


def test_live_size_and_result():
    s = day_live.size(10_000, 100.0, 90.0, 1.25)          # 10% stop: 0.5% risk = £50 binds
    assert s["risk_gbp"] == pytest.approx(50.0) and s["pct_of_pot"] == pytest.approx(5.0)
    tight = day_live.size(10_000, 100.0, 99.0, 1.25)      # 1% stop: the 10% position cap binds instead
    assert tight["pct_of_pot"] == pytest.approx(10.0) and tight["risk_gbp"] == pytest.approx(10.0)
    assert day_live.result_r(100.0, 99.0, 102.0, 0.0) == pytest.approx(2.0)
    assert day_live.result_r(100.0, 99.0, 102.0, 0.0085) < 1.0       # GBP costs eat most of a 2R win


def test_resolve_scores_open_signals(tmp_path):
    db = store.connect(tmp_path / "t.db")
    db.execute("INSERT INTO day_signals (at, day, ticker, setup, signal_time, entry, stop, target) VALUES "
               "(?,?,?,?,?,?,?,?)", (store.now(), "2026-11-18", "AAA", "orb15", "2026-11-18 09:40:00", 100.0, 99.0, 100.5))
    db.commit()
    bars = session(opens=[100] * 4 + [100.6] * 10, n=14)
    n = day_live.resolve(db, {"AAA": bars}, 0.0, datetime(2026, 11, 18, 16, 0, tzinfo=day_live.NY), signal_minutes=5)
    row = store.rows(db, "SELECT * FROM day_signals")[0]
    # bought at the 09:45 bar; the next bar opens at 100.6, above the 100.5 target: filled at the open
    assert n == 1 and row["status"] == "win" and row["result_r"] == pytest.approx(0.6)


def test_completed_drops_the_forming_bar():
    df = session(n=3)
    now = datetime(2026, 11, 18, 9, 42, tzinfo=day_live.NY)     # the 09:40 bar is still forming
    assert day_live.completed(df, 5, now).index[-1] == pd.Timestamp("2026-11-18 09:35")
