"""Faster news (deduplication, tagging, the call budget, re-checks), the WhatsApp
sender and delivery rules, and the scheduler's timing and downtime log."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app import alerts, jobs, scheduler, settings, store
from app.agents import news
from tests.conftest import REAL_QUIET, REAL_SEND

UTC = timezone.utc


@pytest.fixture
def db(tmp_path):
    d = store.connect(tmp_path / "t.db")
    store.set_account(d, 75685.90)
    return d


def item(headline, ts=1_795_000_000, summary=""):
    return {"headline": headline, "datetime": ts, "summary": summary, "source": "x", "url": "https://example.com"}


# --- news ---------------------------------------------------------------------------------------
def test_same_story_is_stored_once_and_tagged_with_every_ticker(db):
    assert news.save_items(db, "AAPL", [item("Apple and Microsoft beat estimates")]) == 1
    assert news.save_items(db, "MSFT", [item("Apple and Microsoft beat estimates!")]) == 0     # punctuation differs
    rows = store.rows(db, "SELECT * FROM news")
    assert len(rows) == 1 and rows[0]["tickers"] == ",AAPL,MSFT,"


def test_market_news_is_tagged_with_the_companies_it_names(db):
    news.save_items(db, "MARKET", [item("Nvidia shares surge after record quarter")])
    assert store.rows(db, "SELECT tickers FROM news")[0]["tickers"] == ",NVDA,"
    news.save_items(db, "MARKET", [item("Stocks drift ahead of the holiday")])
    assert ",MARKET," in [r["tickers"] for r in store.rows(db, "SELECT tickers FROM news")]


def test_fast_refresh_stays_inside_the_free_limit(db, monkeypatch):
    calls = []
    monkeypatch.setattr(news, "_finnhub", lambda path, **kw: calls.append((path, kw.get("symbol"))) or [])
    watch = [f"T{i}" for i in range(35)]
    out = news.refresh_news(db, watch, held=["AAPL"], fast=True, batch=10)
    assert len(calls) == 1 + 1 + 10 and len(calls) <= 60          # market + held + one batch
    second = news.refresh_news(db, watch, held=["AAPL"], fast=True, batch=10)
    assert set(out["checked"][1:]).isdisjoint(second["checked"][1:])   # the next batch, in turn
    calls.clear()
    news.refresh_news(db, watch, fast=False)
    assert len(calls) == 1 + 35                                    # outside market hours: everything


def test_high_importance_news_triggers_a_recheck(db, monkeypatch):
    big = [item("Apple faces antitrust lawsuit, shares plunge in heavy losses")]
    monkeypatch.setattr(news, "_finnhub", lambda path, **kw: big if kw.get("symbol") == "AAPL" else [])
    settings.put(db, "watchlist", ["AAPL", "MSFT"])
    settings.put(db, "day_watchlist", ["AAPL"])
    rechecks = []
    monkeypatch.setattr(jobs.coordinator, "run_reviews", lambda *a, **k: rechecks.append(k.get("only")))
    monkeypatch.setattr(jobs, "prices", lambda db, max_age=120.0: {"SPY": None})
    from app.portfolio import ledger
    ledger.open_position(db, "AAPL", 1, 100.0, 1.3)
    out = jobs.run_news(db, fast=True, now=datetime(2026, 11, 21, 3, 0, tzinfo=UTC))  # Saturday: no day scan
    assert out["rechecked"] == ["AAPL"] and rechecks == [{"AAPL"}]


def test_story_age():
    now = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)
    assert news.age("2026-11-19T11:56:00+00:00", now) == "4 min ago"
    assert news.age("2026-11-19T09:00:00+00:00", now) == "3 h ago"
    assert news.age("2026-11-16T12:00:00+00:00", now) == "3 days ago"


# --- the WhatsApp sender ---------------------------------------------------------------------------
class Reply:
    def __init__(self, status=200, text="Message queued"):
        self.status_code, self.text = status, text


def real_send(monkeypatch, reply=None, error=None):
    seen = {}

    def fake_get(url, params, timeout):
        if error:
            raise error
        seen.update(url=url, **params)
        return reply or Reply()

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setenv("CALLMEBOT_PHONE", "+440000000000")
    monkeypatch.setenv("CALLMEBOT_APIKEY", "123")
    return REAL_SEND, seen


def test_sender_calls_callmebot_with_safe_text_and_the_footer(monkeypatch):
    send, seen = real_send(monkeypatch)
    ok, detail = send("BUY: AAA at $173.02")
    assert ok and detail == "sent" and seen["url"] == alerts.URL
    assert "USD 173.02" in seen["text"] and "$1" not in seen["text"]
    assert seen["text"].endswith("Advice only. Place trades yourself.")


def test_sender_reports_failures_without_the_key(monkeypatch):
    send, _ = real_send(monkeypatch, reply=Reply(200, "ERROR: APIKey is invalid"))
    ok, detail = send("hi")
    assert not ok and "123" not in detail
    send, _ = real_send(monkeypatch, error=httpx.ConnectError("boom"))
    assert send("hi") == (False, "network error (ConnectError)")


def test_sender_needs_both_settings(monkeypatch):
    send, _ = real_send(monkeypatch)
    monkeypatch.delenv("CALLMEBOT_APIKEY")
    assert send("hi")[0] is False


# --- delivery rules -------------------------------------------------------------------------------------
def test_quiet_hours_queue_information_and_drop_trade_alerts(db, monkeypatch):
    monkeypatch.setattr(alerts, "quiet", REAL_QUIET)
    night = datetime(2026, 11, 19, 23, 30, tzinfo=UTC)               # 23:30 UK
    sent = []
    sender = lambda t: (sent.append(t), (True, "sent"))[1]           # noqa: E731
    assert alerts.deliver(db, "report", "report", now=night, sender=sender)[1].startswith("quiet hours: queued")
    assert "not sent" in alerts.deliver(db, "BUY: AAA", "trade", now=night, sender=sender)[1]
    assert sent == []
    assert alerts.flush_outbox(db, datetime(2026, 11, 20, 7, 5, tzinfo=UTC), sender) == 1
    assert sent == ["report\nAdvice only. Place trades yourself."]


def test_daily_cap_of_five_but_urgent_still_goes(db):
    noon = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)
    sender = lambda t: (True, "sent")  # noqa: E731
    for i in range(5):
        assert alerts.deliver(db, f"m{i}", "trade", now=noon, sender=sender)[0]
    assert alerts.deliver(db, "m6", "trade", now=noon, sender=sender) == (False, "daily cap of 5 messages reached")
    assert alerts.deliver(db, "SELL: AAA", "trade", urgent=True, now=noon, sender=sender)[0]


def test_day_alert_has_every_field():
    text = alerts.day_alert_text({"ticker": "NVDA", "price": 180.0, "entry": 180.0, "stop": 178.2, "target": 182.7,
                                  "amount_gbp": 1100.0, "amount_usd": 1400.0, "pct_of_pot": 9.7, "setup": "orb60",
                                  "backtest_win_rate": 41.0, "confidence": 55.0, "reasons": "broke above its opening range",
                                  "cancel_if": "the price falls below USD 178.20", "sell_by_uk": "20:50"})
    for words in ("DAY TRADE BUY: NVDA", "ENTRY:", "STOP:", "TARGET:", "SIZE: £1,100", "$1,400", "9.7% of the active pot",
                  "SETUP: orb60", "backtest win rate 41%", "WHY:", "CANCEL IF:", "SELL BY: 20:50"):
        assert words in text, words


# --- scheduler ---------------------------------------------------------------------------------------------
def test_news_every_minute_in_market_hours_and_15_outside(db):
    open_ = datetime(2026, 11, 19, 15, 0, tzinfo=UTC)          # 10:00 New York, Thursday
    settings.put(db, "last_news_refresh", {"at": (open_ - timedelta(minutes=1)).isoformat()})
    assert scheduler.news_due(db, open_)
    closed = datetime(2026, 11, 19, 23, 0, tzinfo=UTC)
    settings.put(db, "last_news_refresh", {"at": (closed - timedelta(minutes=10)).isoformat()})
    assert not scheduler.news_due(db, closed)
    settings.put(db, "last_news_refresh", {"at": (closed - timedelta(minutes=15)).isoformat()})
    assert scheduler.news_due(db, closed)


def test_downtime_is_logged(db):
    now = datetime(2026, 11, 19, 15, 0, tzinfo=UTC)
    settings.put(db, "scheduler_heartbeat", (now - timedelta(minutes=2)).isoformat())
    assert scheduler.record_downtime(db, now) is None
    settings.put(db, "scheduler_heartbeat", (now - timedelta(minutes=47)).isoformat())
    row = scheduler.record_downtime(db, now, started=now - timedelta(hours=5))
    assert row["minutes"] == 47 and "asleep" in row["cause"]
    row = scheduler.record_downtime(db, now + timedelta(minutes=10), started=now + timedelta(minutes=9))
    assert "not running" in row["cause"]
    assert len(store.rows(db, "SELECT * FROM downtime")) == 2


def test_daily_analysis_ignores_the_unfinished_day():
    """18 Nov 2026: a catch-up run at 10:08 New York time analysed a partial day."""
    import pandas as pd
    idx = pd.bdate_range("2026-11-16", "2026-11-18")
    data = {"SPY": pd.DataFrame({"Close": [1.0, 2.0, 3.0]}, index=idx)}
    morning = datetime(2026, 11, 18, 15, 8, tzinfo=UTC)          # 10:08 New York
    assert jobs.completed_sessions(data, morning)["SPY"].index[-1] == pd.Timestamp("2026-11-17")
    evening = datetime(2026, 11, 18, 21, 35, tzinfo=UTC)         # 16:35 New York
    assert jobs.completed_sessions(data, evening)["SPY"].index[-1] == pd.Timestamp("2026-11-18")
