"""Background schedule, running inside the website process.

Every minute:
  * Heartbeat. A gap of more than 3 minutes since the last one is logged as
    downtime (laptop asleep or off, or the dashboard not running), shown on
    the System status card in Settings.
  * Waiting WhatsApp messages go out once quiet hours end (07:00 UK).
  * While the US market is open (09:30-16:05 New York time):
      - day trading: watchlist, signals, alerts and their results (app/day_live.py)
      - news: every N minutes (Settings, default 1) for market news, what you
        hold and the watchlist in turns. Outside market hours: every 15 minutes.
  * Daily analysis once after the US market closes (16:30 New York time),
    Monday to Friday: prices, ideas, the intraday archive, alert results,
    and every 4 trading days the retraining and the accuracy report.
  * Catching up: anything overdue (after sleep, or when the dashboard
    starts) runs straight away. If the newest close is not available yet it
    retries hourly.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app import alerts, day_live, jobs, settings, store

NY = ZoneInfo("America/New_York")
OUTSIDE_HOURS_NEWS = 15
DOWNTIME_GAP = timedelta(minutes=3)
STARTED = datetime.now(timezone.utc)


def market_open(now: datetime) -> bool:
    ny = now.astimezone(NY)
    return ny.weekday() < 5 and (9, 30) <= (ny.hour, ny.minute) < (16, 0)


def last_session_day(now: datetime) -> str:
    """The most recent weekday whose market close (plus 30 minutes) has passed."""
    ny = now.astimezone(NY)
    d = ny.date() if (ny.hour, ny.minute) >= (16, 30) else ny.date() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.isoformat()


def news_due(db, now: datetime) -> bool:
    last = settings.get(db, "last_news_refresh")
    if not last:
        return True
    gap = settings.get(db, "news_refresh_minutes") if market_open(now) else OUTSIDE_HOURS_NEWS
    return now - datetime.fromisoformat(last["at"]) >= timedelta(minutes=gap) - timedelta(seconds=5)


def daily_due(db, now: datetime) -> bool:
    last = settings.get(db, "last_daily_run")
    attempt = settings.get(db, "last_daily_attempt")
    if attempt and now - datetime.fromisoformat(attempt) < timedelta(minutes=60):
        return False  # retry hourly after a failure or on a market holiday, no faster
    return not last or last["day"] < last_session_day(now)


def record_downtime(db, now: datetime, started: datetime = STARTED) -> dict | None:
    """Log the gap since the last heartbeat if it is longer than 3 minutes."""
    last = settings.get(db, "scheduler_heartbeat")
    if not last:
        return None
    prev = datetime.fromisoformat(last)
    gap = now - prev
    if gap <= DOWNTIME_GAP:
        return None
    cause = ("the dashboard was not running (it was restarted, crashed, or the laptop was off)"
             if now - started < timedelta(minutes=2) else "the laptop was asleep or the computer was busy")
    row = {"start": prev.isoformat(timespec="seconds"), "end": now.isoformat(timespec="seconds"),
           "minutes": round(gap.total_seconds() / 60, 1), "cause": cause}
    db.execute("INSERT INTO downtime (start, end, minutes, cause) VALUES (?,?,?,?)",
               (row["start"], row["end"], row["minutes"], row["cause"]))
    db.commit()
    store.post(db, "System", "All", "downtime", f"Not running for {row['minutes']:.0f} minutes: {cause}.")
    return row


def tick(db, now: datetime | None = None) -> None:
    now = now or datetime.now(timezone.utc)
    record_downtime(db, now)
    settings.put(db, "scheduler_heartbeat", now.isoformat(timespec="seconds"))
    _safely(db, "WhatsApp outbox", lambda d: alerts.flush_outbox(d, now))
    if day_live.market_open(now):
        _safely(db, "day trading scan", lambda d: day_live.run(d, now))
    if daily_due(db, now):
        settings.put(db, "last_daily_attempt", now.isoformat(timespec="seconds"))
        _safely(db, "daily analysis", jobs.run_daily)
    if news_due(db, now):
        _safely(db, "news refresh", lambda d: jobs.run_news(d, fast=market_open(now), now=now))


def _safely(db, name: str, job) -> None:
    try:
        job(db)
    except Exception as e:  # never let one failure stop the schedule; keys never appear in these messages
        store.post(db, "System", "All", f"{name} failed", f"{type(e).__name__}: {str(e)[:200]}")


def start() -> threading.Thread:
    def loop() -> None:
        db = store.connect()
        while True:
            tick(db)
            time.sleep(60 - datetime.now().second % 60 or 60)   # run near the start of each minute

    t = threading.Thread(target=loop, name="scheduler", daemon=True)
    t.start()
    return t
