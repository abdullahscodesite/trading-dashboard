from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from app import alerts, settings, store
from app.agents import coordinator, news, quant, review
from app.backtest.engine import Params
from app.config import FX_TICKER, Costs, Limits
from app.portfolio import ledger
from tests.conftest import profitable_swing_model

L = Limits()


@pytest.fixture
def db(tmp_path):
    d = store.connect(tmp_path / "t.db")
    store.set_account(d, 75685.90)
    return d


def series(n=320, seed=0, drift=0.0015, vol=0.008, last_jump=0.0, last_volume=1.0):
    rng = np.random.default_rng(seed)
    close = 100 * np.cumprod(1 + rng.normal(drift, vol, n))
    close[-1] = close[-2] * (1 + last_jump) if last_jump else close[-1]
    open_ = np.concatenate([[100], close[:-1]])
    volume = np.full(n, 1e6)
    volume[-1] *= last_volume
    return pd.DataFrame({"Open": open_, "High": np.maximum(open_, close) * 1.003,
                         "Low": np.minimum(open_, close) * 0.997, "Close": close, "Volume": volume},
                        index=pd.bdate_range(end="2026-11-13", periods=n))


def breakout_prices():
    for seed in range(40):
        df = series(seed=seed, last_jump=0.03, last_volume=2.5)
        if quant.analyse(df)["decision"] == "INVEST":
            fx = series(seed=99, drift=0, vol=0.001)
            fx[["Open", "High", "Low", "Close"]] = 1.30
            return {"SPY": series(seed=100), "AAA": df, FX_TICKER: fx}
    raise AssertionError("no synthetic series produced an INVEST signal")


# --- News ------------------------------------------------------------------
def test_tagging():
    t = news.tag("Apple beats earnings estimates as iPhone sales surge to a record")
    assert t["event_type"] == "earnings" and t["sentiment"] > 0.3 and t["importance"] == "high"
    t = news.tag("Regulator opens probe; shares plunge after lawsuit")
    assert t["event_type"] == "lawsuit" and t["sentiment"] < -0.3 and t["importance"] == "high"
    t = news.tag("Company opens a new office in Leeds")
    assert t == {"sentiment": 0.0, "event_type": "other", "importance": "low"}
    assert news.tag("Fed signals a rate cut")["event_type"] == "rate decision"
    assert -1 <= news.sentiment("loss loss loss fall") < -0.7


def test_news_is_saved_once_and_found_by_day(db):
    ts = int(datetime(2026, 11, 12, 15, tzinfo=timezone.utc).timestamp())
    items = [{"headline": "AAA beats earnings, shares surge", "summary": "", "datetime": ts, "source": "X", "url": "u"},
             {"headline": "", "datetime": ts}]
    assert news.save_items(db, "AAA", items) == 1 and news.save_items(db, "AAA", items) == 0
    found = news.news_on(db, "AAA", "2026-11-12")
    assert len(found) == 1 and found[0]["event_type"] == "earnings"
    assert news.label_cause(db, "AAA", "2026-11-12").startswith("earnings: AAA beats")
    assert news.label_cause(db, "AAA", "2026-10-01") is None


def test_buy_filter_only_ever_blocks(db):
    today = date(2026, 11, 12)  # Thursday
    assert news.buy_filter(db, "AAA", 2, today) is None
    news._event(db, "2026-11-16", "earnings", "AAA", "AAA earnings report")  # Monday: 2 sessions away
    assert "earnings" in news.buy_filter(db, "AAA", 2, today)
    assert news.buy_filter(db, "BBB", 2, today) is None
    news._event(db, "2026-11-13", "rate decision", "", "US Federal Reserve interest-rate decision")
    assert "Federal Reserve" in news.buy_filter(db, "BBB", 2, today)
    assert news.next_sessions(date(2026, 11, 13), 2) == ["2026-11-13", "2026-11-16", "2026-11-17"]


def test_bad_news_blocks_for_48_hours(db):
    now = datetime(2026, 11, 12, 18, tzinfo=timezone.utc)
    ts = int(datetime(2026, 11, 12, 9, tzinfo=timezone.utc).timestamp())
    news.save_items(db, "AAA", [{"headline": "AAA sued in fraud lawsuit, shares plunge", "datetime": ts}])
    assert "negative news" in news.buy_filter(db, "AAA", 2, date(2026, 11, 12), now)
    later = datetime(2026, 11, 15, 18, tzinfo=timezone.utc)
    assert news.buy_filter(db, "AAA", 2, date(2026, 11, 15), later) is None


def test_errors_never_contain_the_key(monkeypatch):
    monkeypatch.setenv("FINNHUB_API_KEY", "SECRET123")

    def boom(*a, **k):
        raise news.httpx.ConnectError("failed https://x?token=SECRET123")

    monkeypatch.setattr(news.httpx, "get", boom)
    with pytest.raises(RuntimeError) as e:
        news._finnhub("news", category="general")
    assert "SECRET123" not in str(e.value)


# --- Ledger ----------------------------------------------------------------
def test_recording_trades_moves_cash_and_tracks_the_active_pot(db):
    fx, costs = 1.25, Costs()  # $1.25 per pound; trading from a pound balance
    pot = ledger.active_pot(db, {}, fx, L, costs)
    assert pot["start"] == pytest.approx(11352.885) and pot["invested"] == 0  # all in pounds
    pid = ledger.open_position(db, "aaa", 10, 100.0, fx, stop=90, target=120, setup="breakout")
    assert store.get_portfolio(db)["cash"] == pytest.approx(75685.90 - 800)  # $1,000 cost £800
    pot = ledger.active_pot(db, {"AAA": 110.0}, fx, L, costs)
    assert pot["invested"] == pytest.approx(880) and pot["equity"] == pytest.approx(pot["start"] + 80)
    acct = ledger.account_value(db, {"AAA": 110.0}, fx)
    assert acct["total"] == pytest.approx(75685.90 - 800 + 880) and acct["by_pot"]["active"] == pytest.approx(880)
    # the pound strengthens while it is held: the same dollar gain is worth fewer pounds
    pot = ledger.active_pot(db, {"AAA": 110.0}, 1.375, L, costs)
    assert pot["equity"] == pytest.approx(pot["start"] + 0)
    out = ledger.close_position(db, pid, 120.0, fx, fees=2.0)  # fees in pounds
    assert out["net_profit"] == pytest.approx(960 - 2 - 800)
    assert store.get_portfolio(db)["positions"] == []
    assert store.get_portfolio(db)["cash"] == pytest.approx(75685.90 - 800 + 958)
    (t,) = ledger.my_trades(db, "active")
    assert t["return_pct"] == pytest.approx(158 / 800 * 100) and t["r_multiple"] == pytest.approx(158 / 80)
    assert ledger.active_pot(db, {}, fx, L, costs)["equity"] == pytest.approx(11352.885 + 158)
    ledger.open_position(db, "VUSA.L", 5, 100.0, fx, pot="core", currency="GBP")
    assert ledger.account_value(db, {}, fx)["by_pot"]["core"] == 500
    with pytest.raises(ValueError):
        ledger.close_position(db, 999, 1, fx)


# --- Coordinator -----------------------------------------------------------
def test_build_idea_numbers():
    row = quant.indicators(breakout_prices()["AAA"]).iloc[-1]
    d = quant.decide(row)
    pot = {"equity": 14000.0, "cash": 14000.0, "invested": 0.0}
    idea, veto = coordinator.build_idea("AAA", row, d, Params(2.5, 3.0, 30, "both"), pot, 0, L)
    assert veto is None
    assert idea["stop"] == pytest.approx(row["close"] - 2.5 * row["atr"])
    assert idea["target"] == pytest.approx(row["close"] + 7.5 * row["atr"])
    assert idea["amount"] <= 1400 + 1e-6 and idea["risk"] <= 140 + 1e-6
    assert idea["units"] == pytest.approx(idea["amount"] / idea["ref_price"])  # fx defaults to 1 here
    gbp, _ = coordinator.build_idea("AAA", row, d, Params(2.5, 3.0, 30, "both"), pot, 0, L, fx=1.3)
    assert gbp["amount"] == pytest.approx(idea["amount"]) and gbp["risk"] == pytest.approx(idea["risk"])
    assert gbp["units"] == pytest.approx(idea["units"] * 1.3)  # £ amount buys more dollar-priced shares
    assert idea["entry_low"] < idea["ref_price"] < idea["entry_high"]
    assert (idea["target"] - idea["entry_high"]) / (idea["entry_high"] - idea["stop"]) >= 2 - 1e-9
    assert "200-day average" in idea["reason"] and "earnings" in idea["dont"]
    _, veto = coordinator.build_idea("AAA", row, d, Params(), pot, 2, L)
    assert "stressed" in veto


def run(db, prices, monkeypatch, **kw):
    monkeypatch.setattr(coordinator, "live_params", lambda: Params(2.5, 3.0, 30, "both"))
    settings.put(db, "watchlist", ["AAA", "SPY"])
    sent = []
    kw.setdefault("quote", lambda t: float(prices[t]["Close"].iloc[-1]))  # a live quote that agrees
    out = coordinator.run_daily(db, prices, today=date(2026, 11, 13),
                                send=lambda text: (sent.append(text), (True, "sent"))[1], **kw)
    return out, sent


def test_daily_run_makes_an_idea_and_logs_the_conversation(db, monkeypatch):
    out, sent = run(db, breakout_prices(), monkeypatch)
    assert [i["ticker"] for i in out["ideas"]] == ["AAA"] and out["block"] is None
    assert sent == []  # alerts are off by default
    senders = {m["sender"] for m in store.messages(db)}
    assert {"Quant", "Market Regime", "Risk Manager", "Coordinator"} <= senders
    assert len(store.rows(db, "SELECT * FROM ideas")) == 1 and len(store.rows(db, "SELECT * FROM signals")) == 2
    assert len(store.rows(db, "SELECT * FROM snapshots")) == 1


def test_alert_sent_when_enabled_and_has_no_account_details(db, monkeypatch):
    monkeypatch.setenv("FINNHUB_API_KEY", "SECRET123")
    settings.put(db, "alerts_enabled", True)
    profitable_swing_model()
    out, sent = run(db, breakout_prices(), monkeypatch)
    assert len(sent) == 1 and sent[0].startswith("BUY: AAA")
    assert sent[0].rstrip().endswith("Advice only. Place trades yourself.")
    for words in ("SETUP:", "backtest win rate", "SIZE:", "% of the active pot", "CANCEL IF:"):
        assert words in sent[0], words
    assert "SECRET123" not in sent[0] and "75,685" not in sent[0] and "75685" not in sent[0]
    assert "STOP-LOSS" in sent[0] and "Demo account only" in sent[0]


@pytest.mark.parametrize("setup,expected", [
    (lambda db: settings.put(db, "paused", True), "paused"),
    (lambda db: settings.put(db, "kill_switch_tripped", True), "kill switch"),
    (lambda db: news._event(db, "2026-11-16", "earnings", "AAA", "AAA earnings report"), "earnings"),
])
def test_blocks_are_recorded_as_vetoes(db, monkeypatch, setup, expected):
    setup(db)
    out, _ = run(db, breakout_prices(), monkeypatch)
    assert out["ideas"] == [] and expected in out["vetoes"][0][1]
    assert len(store.rows(db, "SELECT * FROM vetoes")) == 1


def test_market_filter_blocks_when_spy_is_below_its_200_day_average(db, monkeypatch):
    prices = breakout_prices()
    prices["SPY"] = series(seed=100, drift=-0.002)
    out, _ = run(db, prices, monkeypatch)
    assert out["ideas"] == [] and "200-day average" in out["vetoes"][0][1]


def test_kill_switch_trips_alerts_and_stays_on(db, monkeypatch):
    settings.put(db, "alerts_enabled", True)
    settings.put(db, "active_peak", 20000.0)  # the pot is about 14,650 now: well below this peak
    out, sent = run(db, breakout_prices(), monkeypatch)
    assert settings.get(db, "kill_switch_tripped") is True
    assert out["ideas"] == [] and sent and sent[0].startswith("KILL SWITCH")
    out, _ = run(db, breakout_prices(), monkeypatch)
    assert out["ideas"] == []  # still on until switched back by hand


# --- Position review -------------------------------------------------------
def test_review_rules():
    row = quant.indicators(series(seed=1)).iloc[-1]
    price = float(row["close"])
    base = {"symbol": "AAA", "pot": "active", "units": 1.0, "open_rate": price * 0.95,
            "stop_loss": price * 0.9, "take_profit": price * 1.2}
    r = lambda p, **kw: review.review(p, row, 14000, L, **kw)["action"]  # noqa: E731
    assert r(base) in ("hold", "add")
    assert r({**base, "stop_loss": price * 1.01}) == "exit"
    assert r({**base, "take_profit": price * 0.99}) == "exit"
    assert r({**base, "units": 2000 / price}) == "trim"
    assert r(base, news_warning="AAA reports earnings on 2026-11-16.") == "trim"
    assert r(base, days_held=60) == "exit"
    assert r({**base, "pot": "core"}) == "hold"
    assert "no stop-loss" in review.review({**base, "stop_loss": None}, row, 14000, L)["reasons"][0]
    down = quant.indicators(series(seed=2, drift=-0.002)).iloc[-1]
    assert review.review(base, down, 14000, L)["action"] == "exit"
    assert review.review(base, None, 14000, L)["action"] == "hold"


def test_reviews_are_saved(db):
    prices = breakout_prices()
    ledger.open_position(db, "AAA", 5, 100.0, 1.3, stop=90, target=5000)
    out = coordinator.run_reviews(db, prices, today=date(2026, 11, 13), send=lambda t: (True, "sent"))
    assert len(out) == 1 and out[0]["ticker"] == "AAA"
    assert len(store.rows(db, "SELECT * FROM reviews")) == 1


# --- Alerts and settings ---------------------------------------------------
def test_alert_not_configured(monkeypatch):
    monkeypatch.delenv("CALLMEBOT_PHONE", raising=False)
    monkeypatch.delenv("CALLMEBOT_APIKEY", raising=False)
    assert alerts.configured() is False and alerts.send("hi")[0] is False
    assert "10.4%" in alerts.kill_switch_text(10.4)


def test_settings_feed_the_limits(db):
    assert settings.get(db, "alerts_enabled") is False and settings.get(db, "core_pct") == 0.85
    settings.put(db, "core_pct", 0.8)
    settings.put(db, "real_pot_size", 5000)
    lim = settings.limits(db)
    assert lim.active_pot == pytest.approx(1000) and lim.start_balance == 75685.90
    assert settings.costs(db).fx_mode == "per_trade"  # you trade in pounds


def test_alert_text_has_the_full_plan_and_sell_reminders(db, monkeypatch):
    settings.put(db, "alerts_enabled", True)
    profitable_swing_model()
    out, sent = run(db, breakout_prices(), monkeypatch)
    text = sent[0]
    for words in ("WHEN:", "AMOUNT:", "STOP-LOSS:", "below the price you pay", "TAKE-PROFIT:", "SELL BY:", "WHY:"):
        assert words in text, words
    # a position whose sell-by date is the next trading day gets a reminder the evening before
    ledger.open_position(db, "AAA", 1, 100.0, 1.3, stop=50, target=500, sell_by="2026-11-16")
    out, sent = run(db, breakout_prices(), monkeypatch)
    assert any(t.startswith("SELL: AAA") and "tomorrow" in t for t in sent)
    assert not any("75,685" in t for t in sent)


def test_losing_setup_is_logged_but_not_alerted(db, monkeypatch):
    """The backtest says the setup loses money after costs: the idea stays on the
    dashboard and in the alert log, but no WhatsApp message goes out."""
    from app import models
    settings.put(db, "alerts_enabled", True)
    models.save("swing", {"params": {"stop_mult": 2.5, "reward_to_risk": 3.0, "max_hold": 30, "setups": "both"},
                          "alert": {s: {"trades": 100, "win_rate": 45.0, "expectancy_r": -0.1, "confidence_threshold": 0.0}
                                    for s in ("breakout", "pullback")}}, "losing", activate=True)
    out, sent = run(db, breakout_prices(), monkeypatch)
    assert out["ideas"] and sent == []
    logged = store.rows(db, "SELECT * FROM alert_log")
    assert len(logged) == 1 and logged[0]["sent"] == 0 and "lost money after costs" in logged[0]["held_back"]
