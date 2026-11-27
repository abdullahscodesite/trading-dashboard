"""Is the data up to date? Checked on every page so a stale dashboard is never silent."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from app import settings, store
from app.scheduler import NY, last_session_day, market_open

LEVELS = {"ok": 0, "warn": 1, "bad": 2}


def trading_days_between(earlier: str, later: str) -> int:
    """Weekdays after `earlier`, up to and including `later`."""
    d, end, n = date.fromisoformat(earlier[:10]), date.fromisoformat(later[:10]), 0
    while d < end:
        d += timedelta(days=1)
        n += d.weekday() < 5
    return n


def next_update(now: datetime) -> datetime:
    """The next daily analysis: 16:30 New York time on the next weekday."""
    ny = now.astimezone(NY)
    run = ny.replace(hour=16, minute=30, second=0, microsecond=0)
    if run <= ny:
        run += timedelta(days=1)
    while run.weekday() >= 5:
        run += timedelta(days=1)
    return run.astimezone(timezone.utc)


def _age(text: str, now: datetime) -> timedelta:
    return now - datetime.fromisoformat(text)


def _mins(t: timedelta) -> str:
    m = int(t.total_seconds() // 60)
    return f"{m} minutes" if m < 120 else f"{m // 60} hours"


def check(db, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    items: list[tuple[str, str]] = []
    expected = last_session_day(now)

    beat = settings.get(db, "scheduler_heartbeat")
    if not beat or _age(beat, now) > timedelta(minutes=5):
        items.append(("bad", "Automatic updates are not running. Close the dashboard and start it again "
                             "(see “Keeping it up to date” in the Guide)."))

    prices = settings.get(db, "last_price_refresh")
    if not prices or not prices.get("latest_day"):
        items.append(("bad", "Prices have never been downloaded."))
    else:
        gap = trading_days_between(prices["latest_day"], expected)
        if gap == 0:
            items.append(("ok", f"Prices are up to date: last US close {prices['latest_day']}."))
        elif gap == 1:
            items.append(("warn", f"Prices stop at {prices['latest_day']}; the close of {expected} is missing. "
                                  "Normal on a US market holiday. Otherwise it retries every hour by itself."))
        else:
            items.append(("bad", f"Prices are {gap} trading days old (last close {prices['latest_day']})."))

    run = settings.get(db, "last_daily_run")
    if run and prices and prices.get("latest_day") and run["day"] < prices["latest_day"]:
        items.append(("warn", f"The analysis was last run on prices from {run['day']}, older than the prices saved."))
    failure = db.execute("SELECT at, topic, body FROM messages WHERE sender = 'System' AND topic LIKE '%failed' "
                         "ORDER BY id DESC LIMIT 1").fetchone()
    last_ok = max(filter(None, [run and run.get("at"), prices and prices.get("at")]), default="")
    if failure and failure["at"] > last_ok:
        items.append(("bad", f"The last {failure['topic']} at {failure['at'][11:16]} UTC: {failure['body'][:160]}"))

    news = settings.get(db, "last_news_refresh")
    if not news:
        items.append(("warn", "News has never been refreshed."))
    else:
        limit = timedelta(minutes=max(45, 3 * settings.get(db, "news_refresh_minutes"))) if market_open(now) \
            else timedelta(hours=3)
        age = _age(news["at"], now)
        if age > limit:
            items.append(("warn", f"News was last refreshed {_mins(age)} ago."))
        elif news.get("errors"):
            items.append(("warn", f"The last news refresh had {news['errors']} errors; see the Agent log."))
        else:
            items.append(("ok", f"News refreshed {_mins(age)} ago."))

    worst = max((lvl for lvl, _ in items), key=LEVELS.get, default="ok")
    nxt = next_update(now).astimezone()
    return {"items": items, "worst": worst, "expected_day": expected,
            "next_update": nxt.strftime("%a %d %b, %H:%M") + " your time"}
