import numpy as np
import pandas as pd
import pytest

from app import store
from app.agents import history, pattern, quant, regime, risk
from app.config import Limits

L = Limits()


def make_prices(n=400, seed=1, drift=0.0005, vol=0.012, start=100.0):
    rng = np.random.default_rng(seed)
    close = start * np.cumprod(1 + rng.normal(drift, vol, n))
    open_ = np.concatenate([[start], close[:-1]]) * (1 + rng.normal(0, 0.002, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.004, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.004, n)))
    idx = pd.bdate_range("2020-01-01", periods=n)
    return pd.DataFrame({"Open": open_, "High": high, "Low": low, "Close": close,
                         "Volume": rng.integers(1e6, 2e6, n).astype(float)}, index=idx)


# --- Quant -----------------------------------------------------------------
def test_quant_has_no_look_ahead():
    df = make_prices()
    full = quant.indicators(df)
    part = quant.indicators(df.iloc[:300])
    pd.testing.assert_frame_equal(full.iloc[:300], part)


def test_rsi_extremes():
    up = pd.Series(np.arange(1.0, 60))
    assert quant.rsi(up).iloc[-1] == 100
    assert quant.rsi(up[::-1].reset_index(drop=True)).iloc[-1] == pytest.approx(0)
    assert quant.rsi(up).iloc[:14].isna().all()


def test_quant_decisions():
    n = 320
    idx = pd.bdate_range("2020-01-01", periods=n)
    for direction, expected in ((1, {"INVEST", "WAIT"}), (-1, {"AVOID"})):
        close = 100 * np.exp(direction * 0.002 * np.arange(n))
        df = pd.DataFrame({"Open": close, "High": close * 1.005, "Low": close * 0.995, "Close": close,
                           "Volume": 1e6}, index=idx)
        out = quant.analyse(df)
        assert out["decision"] in expected and out["reasons"]
    short = quant.analyse(make_prices(50))
    assert short["decision"] == "WAIT" and short["score"] is None


def test_score_range():
    s = quant.indicators(make_prices())["score"].dropna()
    assert len(s) and s.between(0, 100).all()


# --- Regime ----------------------------------------------------------------
def test_regime_calm_and_stressed():
    n = 400
    idx = pd.bdate_range("2020-01-01", periods=n)
    calm = pd.DataFrame({"Close": 100 * np.exp(0.0005 * np.arange(n))}, index=idx)
    assert regime.classify(calm)["regime"].iloc[-1] == regime.CALM
    crash = calm.copy()
    crash.iloc[-30:, 0] = crash["Close"].iloc[-31] * np.linspace(1, 0.7, 30)
    out = regime.classify(crash)
    assert out["regime"].iloc[-1] == regime.STRESSED
    assert out["regime"].iloc[50] == regime.CHOPPY  # not enough history yet: cautious
    assert "stressed" in regime.describe(out.iloc[-1])


# --- Risk ------------------------------------------------------------------
def test_limits_match_the_agreed_numbers():
    assert L.pot == 75685.90 and L.core_pot == pytest.approx(64333.02, abs=0.01)
    assert L.active_pot == pytest.approx(11352.89, abs=0.01)  # 15% for active trades
    assert L.active_pot * L.risk_per_trade == pytest.approx(113.53, abs=0.01)
    assert L.active_pot * L.max_position == pytest.approx(1135.29, abs=0.01)
    assert L.active_pot * L.max_invested == pytest.approx(6811.73, abs=0.01)
    real = Limits(real_pot_size=5000, core_pct=0.8)
    assert real.pot == 5000 and real.active_pot == pytest.approx(1000)


def test_sizing_by_risk_and_caps():
    eq = L.start_balance
    # wide stop (20%): risk rule binds. 1% of account / 20% = 5% of account
    amount, veto = risk.size_position(eq, eq, 0, 100, 80, regime.CALM, L)
    assert veto is None and amount == pytest.approx(eq * 0.05)
    assert amount * 0.20 == pytest.approx(eq * 0.01)  # loss at the stop is 1%
    # tight stop (4%): the 10% single-stock cap binds
    amount, _ = risk.size_position(eq, eq, 0, 100, 96, regime.CALM, L)
    assert amount == pytest.approx(eq * 0.10)
    # choppy market: half size
    amount, _ = risk.size_position(eq, eq, 0, 100, 96, regime.CHOPPY, L)
    assert amount == pytest.approx(eq * 0.05)
    # only 3% of room left under the 60% limit
    amount, _ = risk.size_position(eq, eq * 0.43, eq * 0.57, 100, 96, regime.CALM, L)
    assert amount == pytest.approx(eq * 0.03)


def test_vetoes():
    eq = L.start_balance
    assert "stressed" in risk.size_position(eq, eq, 0, 100, 96, regime.STRESSED, L)[1]
    assert "60%" in risk.size_position(eq, eq * 0.4, eq * 0.6, 100, 96, regime.CALM, L)[1]
    assert risk.size_position(eq, 10, 0, 100, 96, regime.CALM, L)[0] == 0
    assert risk.size_position(eq, eq, 0, 100, 105, regime.CALM, L)[1]
    ok = dict(entry=100, stop=96, target=108, leverage=1, limits=L)
    assert risk.check_ticket(**ok) is None
    assert "Reward" in risk.check_ticket(**{**ok, "target": 107})
    assert "leverage" in risk.check_ticket(**{**ok, "leverage": 2})
    assert "Daily loss" in risk.check_ticket(**ok, day_loss_pct=-0.02)
    assert "paused" in risk.check_ticket(**ok, paused=True)
    assert "earnings" in risk.check_ticket(**ok, event="earnings")
    assert risk.stop_and_target(100, 2, 2, 2) == (96, 108)


# --- History ---------------------------------------------------------------
def test_history_finds_a_dip_and_measures_what_followed():
    df = make_prices(300, vol=0.005)
    i = 200
    df.iloc[i:, :4] *= 0.90  # a 10% one-day drop that never recovers
    ev = history.find_events(df)
    dip = ev[(ev["type"] == "dip") & (ev["date"] == df.index[i])]
    assert len(dip) == 1
    d = dip.iloc[0]
    assert d["day_return"] < -0.08
    assert d["fwd_20"] == pytest.approx(df["Close"].iloc[i + 20] / df["Close"].iloc[i] - 1)
    assert d["recovered_5"] is False or d["recovered_5"] == False  # noqa: E712
    late = history.find_events(df.iloc[:i + 3])
    last = late[late["date"] == df.index[i]].iloc[0]
    assert np.isnan(last["fwd_5"]) and last["recovered_5"] is None  # not yet measurable
    rates = {r["type"]: r for r in history.base_rates(ev)}
    assert rates["dip"]["count"] >= 1


def test_history_event_detection_has_no_look_ahead():
    df = make_prices(300, seed=3, vol=0.02)
    cols = ["date", "type"]
    a = history.find_events(df)
    b = history.find_events(df.iloc[:250])
    a = a[a["date"] <= df.index[249]][cols].reset_index(drop=True)
    pd.testing.assert_frame_equal(a, b[cols].reset_index(drop=True))


# --- Pattern ---------------------------------------------------------------
def fake_trades(n, edge_part2=True, seed=5):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2021-01-04", periods=n)
    out = []
    for k, d in enumerate(days):
        setup = "breakout" if k % 2 else "pullback"
        boost = 2.0 if setup == "breakout" and (edge_part2 or k < n * 0.7) else 0.0
        if setup == "breakout" and not edge_part2 and k >= n * 0.7:
            boost = -2.0
        out.append({"symbol": "AAPL" if k % 3 else "SPY", "opened": d.date().isoformat(),
                    "hold_days": int(rng.integers(1, 20)), "setup": setup, "regime": "calm",
                    "return_pct": float(rng.normal(boost, 2.0))})
    return out


def test_pattern_real_effect_holds_up():
    res = pattern.analyse(fake_trades(600), source="backtest")
    f = next(x for x in res["findings"] if x["group"] == "setup" and x["value"] == "breakout")
    assert f["verdict"] == "holds up" and f["direction"] == "better" and f["source"] == "backtest"
    assert res["first_part"]["n"] == 420 and res["second_part"]["n"] == 180


def test_pattern_effect_that_reverses_is_called_noise():
    res = pattern.analyse(fake_trades(600, edge_part2=False), source="backtest")
    f = next(x for x in res["findings"] if x["group"] == "setup" and x["value"] == "breakout")
    assert f["verdict"] == "noise (did not repeat)"


def test_pattern_small_sample_and_empty():
    res = pattern.analyse(fake_trades(40), source="my trades")
    assert all(f["verdict"] == "not enough trades" for f in res["findings"]) and res["note"]
    empty = pattern.analyse([], source="my trades")
    assert empty["trades"] == 0 and empty["findings"] == []


# --- Store -----------------------------------------------------------------
def test_portfolio_record_and_message_log(tmp_path):
    db = store.connect(tmp_path / "t.db")
    assert store.get_portfolio(db) is None
    store.set_account(db, 75685.90)
    p = store.get_portfolio(db)
    assert p["cash"] == 75685.90 and p["currency"] == "GBP" and p["positions"] == []
    assert p["starting_balance"] == 75685.90 and p["trades_recorded"] == 0
    store.post(db, "Quant", "Coordinator", "signal", {"ticker": "AAPL", "decision": "WAIT"})
    store.post(db, "Risk", "Coordinator", "veto", "Market is stressed")
    log = store.messages(db)
    assert [m["sender"] for m in log] == ["Risk", "Quant"] and "AAPL" in log[1]["body"]
    assert len(store.messages(db, sender="Quant")) == 1
