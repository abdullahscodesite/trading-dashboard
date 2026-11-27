from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import jobs, security, settings, store
from app.agents import coordinator
from app.backtest.engine import Params
from app.web import charts
from app.web import main as web
from tests.test_live import breakout_prices


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)
    monkeypatch.setattr(security, "_failures", [])
    prices = breakout_prices()
    prices["VUSA.L"], prices["VWRL.L"] = prices["SPY"], prices["SPY"]
    monkeypatch.setattr(jobs, "prices", lambda db, max_age=120.0: prices)
    monkeypatch.setattr(coordinator, "live_params", lambda: Params(2.5, 3.0, 30, "both"))
    db = store.connect()
    store.set_account(db, 75685.90)
    settings.put(db, "watchlist", ["AAA", "SPY"])
    coordinator.run_daily(db, prices, today=date(2026, 11, 13), send=lambda t: (True, "sent"))
    return TestClient(web.app, follow_redirects=False)


def login(client):
    r = client.post("/login", data={"password": "correct horse", "again": "correct horse"})
    assert r.status_code == 303 and r.headers["location"] == "/"


def test_everything_is_behind_the_login(client):
    for href, _ in web.PAGES:
        r = client.get(href)
        assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.post("/actions/pause").status_code == 303
    assert client.get("/login").status_code == 200


def test_password_rules(client):
    assert "do not match" in client.post("/login", data={"password": "aaaaaaaa", "again": "bbbbbbbb"}).text
    assert "at least 8" in client.post("/login", data={"password": "short", "again": "short"}).text
    login(client)
    client.get("/logout")
    assert "Wrong password" in client.post("/login", data={"password": "not the one"}).text
    assert client.post("/login", data={"password": "correct horse"}).status_code == 303


def test_every_page_renders(client):
    login(client)
    for href, label in web.PAGES:
        r = client.get(href)
        assert r.status_code == 200, (href, r.text[:300])
        assert "Advice only" in r.text
    home = client.get("/").text
    assert "Should I invest today?" in home and "AAA" in home and "Yes" in home
    assert "Buy idea" in client.get("/shortlist").text
    assert "INVEST" in client.get("/signals").text
    assert "Quant" in client.get("/log").text


def test_history_page_with_an_event(client):
    login(client)
    text = client.get("/history?ticker=AAA&span=all").text
    assert "<svg" in text
    db = store.connect()
    from app.agents import history
    ev = history.find_events(jobs.prices(db)["AAA"])
    day = ev[ev["fwd_60"].notna()]["date"].iloc[-1].date().isoformat()
    text = client.get(f"/history?ticker=AAA&span=all&event={day}").text
    assert "trading days later" in text and "Cause unknown" in text


def test_record_and_close_a_trade(client):
    login(client)
    db = store.connect()
    idea = store.rows(db, "SELECT * FROM ideas")[0]
    assert "Filled in from the idea" in client.get(f"/trades?idea={idea['id']}").text
    r = client.post("/trades/open", data={"symbol": "aaa", "units": "2", "price": "100", "stop": "90",
                                           "target": "130", "idea_id": str(idea["id"]), "reason": "test"})
    assert r.status_code == 303
    pos = store.get_portfolio(db)["positions"]
    assert len(pos) == 1 and pos[0]["symbol"] == "AAA" and pos[0]["currency"] == "USD"
    assert store.rows(db, "SELECT status FROM ideas")[0]["status"] == "taken"
    assert "AAA" in client.get("/trades").text and "AAA" in client.get("/").text
    client.post("/trades/close", data={"position_id": str(pos[0]["id"]), "price": "110"})
    assert store.get_portfolio(db)["positions"] == []
    text = client.get("/trades").text
    assert "Only 1 closed trade so far" in text and "£15.38" in text  # 2 shares, $100 -> $110 at $1.30 per £
    assert "Only 1 closed trade so far" in client.get("/patterns").text
    client.post("/trades/open", data={"symbol": "", "units": "x", "price": "1"})
    assert "Could not record" in client.get("/trades").text


def test_settings_save_validate_and_pause(client, monkeypatch):
    monkeypatch.setattr(web.alerts, "configured", lambda: False)
    login(client)
    db = store.connect()
    form = {"core_pct": "80", "risk_per_trade": "1", "max_position": "10", "max_invested": "60",
            "daily_loss_limit": "2", "kill_switch_drawdown": "10", "earnings_skip_days": "2",
            "news_refresh_minutes": "15", "fx_mode": "once", "watchlist": "aaa, spy", "fed_days": "2026-12-09",
            "real_pot_size": "5000", "alerts_enabled": "on"}
    client.post("/settings", data=form)
    assert settings.get(db, "core_pct") == 0.8 and settings.get(db, "real_pot_size") == 5000
    assert settings.get(db, "watchlist") == ["AAA", "SPY"]
    assert settings.get(db, "alerts_enabled") is False  # no CallMeBot details in .env, so alerts stay off
    assert settings.limits(db).active_pot == pytest.approx(1000)
    client.post("/settings", data={**form, "risk_per_trade": "50"})
    assert settings.get(db, "risk_per_trade") == 0.01 and "Not saved" in client.get("/settings").text
    client.post("/actions/pause")
    assert settings.get(db, "paused") is True and "paused" in client.get("/").text
    settings.put(db, "kill_switch_tripped", True)
    assert "switch ideas back on" in client.get("/risk").text
    client.post("/actions/kill-reset")
    assert settings.get(db, "kill_switch_tripped") is False


def test_pages_never_show_keys(client, monkeypatch):
    monkeypatch.setenv("FINNHUB_API_KEY", "SECRETKEY123")
    monkeypatch.setenv("CALLMEBOT_APIKEY", "SECRETKEY456")
    login(client)
    for href, _ in web.PAGES:
        text = client.get(href).text
        assert "SECRETKEY123" not in text and "SECRETKEY456" not in text


def test_charts():
    assert charts.nice_ticks(0, 100)[0] == 0 and len(charts.nice_ticks(3.2, 97.1)) <= 7
    dates = [f"2026-01-{d:02d}" for d in range(1, 21)]
    svg = charts.line_chart(dates, [("A", list(range(20))), ("B", list(range(20, 0, -1)))], "£",
                            [{"date": "2026-01-05", "kind": "dip", "href": "/x", "title": "t"}])
    assert svg.count("<polyline") == 2 and "legend" in svg and 'class="marker"' in svg
    assert "Not enough data" in charts.line_chart(dates[:1], [("A", [1])])
    assert "+1.50%" in charts.bars([("x", 1.5, "n"), ("y", -2.0, "m")]) and "Nothing" in charts.bars([])


def test_freshness_and_catch_up():
    from datetime import datetime, timezone
    from app import freshness, scheduler

    db = store.connect(":memory:")
    mon_morning = datetime(2026, 11, 16, 14, 55, tzinfo=timezone.utc)   # 09:55 in New York
    mon_evening = datetime(2026, 11, 16, 21, 45, tzinfo=timezone.utc)   # 16:45 in New York
    settings.put(db, "scheduler_heartbeat", mon_morning.isoformat())
    settings.put(db, "last_price_refresh", {"at": "2026-11-16T14:11:36+00:00", "latest_day": "2026-11-13"})
    settings.put(db, "last_daily_run", {"day": "2026-11-13", "at": "2026-11-16T14:12:16+00:00"})
    settings.put(db, "last_news_refresh", {"at": "2026-11-16T14:44:00+00:00", "added": 3, "errors": 0})
    f = freshness.check(db, mon_morning)
    assert f["worst"] == "ok" and f["expected_day"] == "2026-11-13"
    assert freshness.next_update(mon_morning) == datetime(2026, 11, 16, 21, 30, tzinfo=timezone.utc)
    assert freshness.next_update(datetime(2026, 11, 20, 22, 0, tzinfo=timezone.utc)).day == 23  # Friday night -> Monday
    assert not scheduler.daily_due(db, mon_morning)
    assert scheduler.daily_due(db, mon_evening)  # Monday's close is due
    settings.put(db, "scheduler_heartbeat", mon_evening.isoformat())
    f = freshness.check(db, mon_evening)
    assert f["worst"] == "warn" and any("2026-11-16 is missing" in t for _, t in f["items"])
    settings.put(db, "last_daily_attempt", mon_evening.isoformat())
    assert not scheduler.daily_due(db, mon_evening)  # retries hourly, not every minute
    later = datetime(2026, 11, 18, 22, 0, tzinfo=timezone.utc)
    settings.put(db, "scheduler_heartbeat", later.isoformat())
    assert freshness.check(db, later)["worst"] == "bad"  # three trading days behind
    settings.put(db, "scheduler_heartbeat", mon_morning.isoformat())
    stalled = datetime(2026, 11, 16, 15, 30, tzinfo=timezone.utc)  # heartbeat 35 minutes old
    assert any("not running" in t for lvl, t in freshness.check(db, stalled)["items"] if lvl == "bad")
    store.post(db, "System", "All", "daily analysis failed", "ConnectError: x")
    settings.put(db, "scheduler_heartbeat", mon_morning.isoformat())
    assert any("daily analysis failed" in t for _, t in freshness.check(db, mon_morning)["items"])
    assert freshness.trading_days_between("2026-11-13", "2026-11-16") == 1


def test_plan_dates_and_rules():
    from datetime import date as d
    from app import plan

    assert plan.dates_for_idea("2026-11-13", 20) == ("2026-11-16", "2026-12-15")  # Fri signal -> Mon buy
    assert plan.dates_for_idea("2026-11-25", 1) == ("2026-11-27", "2026-11-30")  # skips Thanksgiving
    assert plan.trading_days_left(d(2026, 11, 16), d(2026, 11, 20)) == 4
    assert plan.local_time(d(2026, 11, 17), 9, 30) in ("14:30", "09:30", "15:30")  # depends on this computer's zone
    pos = {"pot": "active", "stop_loss": 90.0, "take_profit": 130.0, "sell_by": "2026-11-20"}
    assert plan.sell_plan(pos, 100.0, d(2026, 11, 17))["today"] == "hold"
    assert plan.sell_plan(pos, 100.0, d(2026, 11, 20))["today"] == "sell"
    assert plan.sell_plan(pos, 89.0, d(2026, 11, 17))["today"] == "sell"
    assert plan.sell_plan(pos, 131.0, d(2026, 11, 17))["today"] == "sell"
    assert plan.sell_plan({**pos, "stop_loss": None}, 100.0, d(2026, 11, 17))["today"] == "fix"
    assert plan.sell_plan({**pos, "pot": "core"}, 10.0, d(2026, 11, 30))["today"] == "hold"


def test_today_shows_the_full_buy_plan_and_recording_sets_the_exits(client):
    login(client)
    text = client.get("/").text
    for words in ("BUY AAA", "When to buy", "How much", "Stop-loss", "Take-profit", "When to sell",
                  "You sell it by hand", "I bought it: record it", "What to do"):
        assert words in text, words
    assert "BUY AAA" in client.get("/shortlist").text
    strategy = client.get("/rules").text
    assert "When to buy" in strategy and "When to sell" in strategy and "In one paragraph" in strategy
    db = store.connect()
    idea = store.rows(db, "SELECT * FROM ideas")[0]
    assert idea["buy_on"] == "2026-11-16" and idea["sell_by"] == "2026-12-30"  # 30 trading days, holidays skipped
    r = client.post("/trades/open", data={"symbol": "AAA", "units": "2", "price": "100", "idea_id": str(idea["id"])})
    assert r.headers["location"] == "/"
    (p,) = store.get_portfolio(db)["positions"]
    assert p["stop_loss"] == pytest.approx(round(100 - idea["stop_dist"], 2))
    assert p["take_profit"] == pytest.approx(round(100 + idea["target_dist"], 2))
    assert p["sell_by"] == idea["sell_by"]
    text = client.get("/").text
    assert "BUY AAA" not in text  # taken ideas leave the to-do list
    assert "Open positions: when each one gets sold" in text and "trading days left" in text
    client.post("/trades/open", data={"symbol": "KO", "units": "1", "price": "60", "stop": "55", "target": "70",
                                      "opened": "2026-11-16"})
    ko = [x for x in store.get_portfolio(db)["positions"] if x["symbol"] == "KO"][0]
    assert ko["sell_by"] == "2026-12-30"
    assert "Send a test WhatsApp message" in client.get("/settings").text


def test_advisor_topics_and_tickers():
    from app import advisor
    assert advisor.topic("should I buy anything today?", advisor.SHORT_TOPICS) == "today"
    assert advisor.topic("what stop loss should i use", advisor.SHORT_TOPICS) == "stop"
    assert advisor.topic("is this day trading", advisor.SHORT_TOPICS) == "daytrade"
    assert advisor.topic("Lump sum or monthly?", advisor.LONG_TOPICS) == "monthly"
    assert advisor.topic("should I use a stop-loss on my funds", advisor.LONG_TOPICS) == "stop"
    assert advisor.topic("where should I leave my money", advisor.LONG_TOPICS) == "where"
    assert advisor.find_ticker("tell me about nvidia") == "NVDA" and advisor.find_ticker("What about AAPL?") == "AAPL"
    assert advisor.find_ticker("what is the weather") is None


def test_long_term_stats_on_synthetic_prices():
    import numpy as np
    import pandas as pd
    from app import advisor
    idx = pd.bdate_range("2014-01-01", periods=2400)
    rng = np.random.default_rng(1)
    close = 100 * np.cumprod(1 + rng.normal(0.0004, 0.01, len(idx)))
    df = pd.DataFrame({"Close": close}, index=idx)
    s = advisor.mix_series({"VUSA.L": df, "VWRL.L": df})
    st = advisor.long_term_stats("k", (tuple(s.index.astype(str)), tuple(s.to_numpy())))
    assert [p["years"] for p in st["periods"]] == [1, 3, 5]
    assert all(0 <= p["chance_of_loss"] <= 100 for p in st["periods"])
    assert len(st["stops"]) == 4 and st["hold_drawdown"] < 0 and st["drawdowns"][0]["depth"] < 0
    assert st["lump"]["cases"] > 50


def test_advisor_page_answers(client):
    login(client)
    r = client.get("/advisor")
    assert r.status_code == 200 and "Should I buy anything today?" in r.text and "BUY" not in r.text[:0]
    assert "Yes" in r.text and "AAA" in r.text  # today's idea from the synthetic data
    for q in ("What stop-loss for AAA?", "Is this day trading?", "How risky is the market now?", "blah blah"):
        client.post("/advisor", data={"mode": "short", "q": q})
    text = client.get("/advisor?mode=short").text
    assert "No. This system does not day trade." in text and "I didn" in text and "take-profit about" in text
    client.post("/advisor", data={"mode": "short", "clear": "1"})
    assert "does not day trade" not in client.get("/advisor?mode=short").text
    client.post("/advisor", data={"mode": "long", "q": "How long should I invest for?"})
    assert "Ended with a loss" in client.get("/advisor?mode=long").text
    for q in ("Should I use a stop-loss?", "What happens in a crash?", "Lump sum or monthly?", "What does it cost?",
              "How should I split my money?", "How much could it grow?"):  # the page keeps the last 6 questions
        client.post("/advisor", data={"mode": "long", "q": q})
    text = client.get("/advisor?mode=long").text
    assert "Lump sum usually wins" in text or "Not enough history to compare" in text  # test data is ~1 year
    for words in ("No tight stop-loss", "Back to the high after",
                  "fund charges", "long-term core", "After 10 years"):
        assert words in text, words


def test_day_trades_can_be_recorded_and_summarised(client):
    login(client)
    r = client.post("/day/trades", data={"symbol": "nvda", "opened": "2026-11-18T15:00", "closed": "2026-11-18T16:30",
                                          "open_rate": "180", "close_rate": "181", "amount": "1000", "net_profit": "-9.50",
                                          "stop": "178"})
    assert r.status_code == 303
    page = client.get("/day/trades").text
    assert "NVDA" in page and "90 min" in page and "0.0%" in page


def test_unpause_and_rollback_actions(client):
    from app import models
    login(client)
    db = store.connect()
    settings.put(db, "paused_setups", ["day:orb60"])
    settings.put(db, "paused_bots", ["daytrade"])
    client.post("/actions/unpause", data={"item": "day:orb60"})
    client.post("/actions/unpause", data={"item": "bot:daytrade"})
    assert settings.get(db, "paused_setups") == [] and settings.get(db, "paused_bots") == []
    models.save("daytrade", {"config": None}, "one", activate=True)
    models.save("daytrade", {"config": None}, "two", activate=True)
    client.post("/actions/rollback", data={"bot": "daytrade"})
    assert models.active("daytrade")["version"] == "v001"


def test_news_page_shows_age_and_every_ticker(client):
    login(client)
    db = store.connect()
    db.execute("INSERT INTO news (id, at, ticker, headline, sentiment, importance, event_type, tickers) VALUES "
               "('x1', ?, 'AAPL', 'Apple and Microsoft rally', 0.5, 'medium', 'other', ',AAPL,MSFT,')",
               (store.now(),))
    db.commit()
    page = client.get("/news?ticker=MSFT").text
    assert "Apple and Microsoft rally" in page and "AAPL, MSFT" in page and "just now" in page
