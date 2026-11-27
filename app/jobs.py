"""The jobs the scheduler runs, also available as buttons on the Settings page."""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from app import accuracy, retrain, settings, store, tracking
from app.agents import coordinator, news
from app.config import CORE_MIX, FX_TICKER, VAULT_ACCURACY_NOTE
from app.data import events as econ
from app.data import prices as price_data

_cache: dict = {"at": 0.0, "prices": {}}


def tickers(db) -> list[str]:
    from app import day_live
    return sorted(set(settings.get(db, "watchlist")) | set(day_live.watchlist(db)) | {"SPY", FX_TICKER} | set(CORE_MIX))


def prices(db, max_age: float = 120.0) -> dict:
    """Saved prices, re-read from disk at most every couple of minutes."""
    if time.time() - _cache["at"] > max_age or not _cache["prices"]:
        _cache.update(at=time.time(), prices=price_data.load(tickers(db)))
    return _cache["prices"]


def refresh_prices(db) -> dict:
    data = price_data.download(tickers(db))
    _cache.update(at=time.time(), prices=data)
    notes = price_data.quality_report(data, tickers(db))
    last = data["SPY"].index[-1].date().isoformat() if "SPY" in data else None
    settings.put(db, "last_price_refresh", {"at": store.now(), "latest_day": last, "notes": notes})
    store.post(db, "System", "All", "prices refreshed", {"latest_day": last, "notes": notes[:5]})
    return data


def completed_sessions(data: dict, now: datetime | None = None) -> dict:
    """Drop today's bar until the US close has passed (16:30 New York).

    During market hours Yahoo returns the unfinished day as if it were a
    close. On 18 Nov 2026 a catch-up run at 10:08 New York time analysed that
    partial day and marked it done, so the real close was never analysed."""
    from app.scheduler import last_session_day
    cutoff = pd.Timestamp(last_session_day(now or datetime.now(timezone.utc)))
    return {t: df[df.index <= cutoff] for t, df in data.items()}


def run_daily(db, today: date | None = None, send=None, now: datetime | None = None) -> dict:
    data = completed_sessions(refresh_prices(db), now)
    _cache.update(at=time.time(), prices=data)
    if "SPY" not in data or FX_TICKER not in data:
        raise RuntimeError("Price download failed, so the daily analysis did not run.")
    try:
        news.refresh_calendar(db, settings.get(db, "watchlist"), settings.get(db, "fed_days"))
    except Exception as e:  # the calendar is a filter; carry on without it but say so
        store.post(db, "System", "All", "calendar refresh failed", type(e).__name__)
    _quietly(db, "economic calendar refresh", econ.load)
    out = coordinator.run_daily(db, data, **({"send": send} if send else {}))
    last_review = settings.get(db, "last_weekly_review")
    if not last_review or datetime.fromisoformat(last_review) < datetime.now(timezone.utc) - timedelta(days=7):
        coordinator.run_reviews(db, data, trigger="weekly", **({"send": send} if send else {}))
        settings.put(db, "last_weekly_review", store.now())
    _quietly(db, "intraday archive", lambda: archive_intraday(db))
    tracking.resolve_swing(db, data, settings.costs(db).side)
    tracking.check_setup_pauses(db, send)
    day = date.fromisoformat(out["day"])
    if retrain.due(db, day):
        out["retrain"] = retrain.run(db, data, day)
    if accuracy.due(db, day):
        out["accuracy"] = run_accuracy(db, data, day, send)
    return out


def run_accuracy(db, data: dict | None = None, day: date | None = None, send=None) -> dict:
    accuracy.baselines(data or prices(db), refresh=True)
    return accuracy.run(db, data or prices(db), day, send=send, vault_note=VAULT_ACCURACY_NOTE)


def archive_intraday(db) -> None:
    """Save today's intraday bars before Yahoo forgets them (it keeps 30-60 days)."""
    from app.data import intraday
    from app.watchlist import WATCHLIST
    names = sorted(set(WATCHLIST) | set(settings.get(db, "watchlist")))
    for iv in ("5m", "1h", "1m"):
        intraday.update_archive(names, iv)


def _quietly(db, name: str, fn) -> None:
    try:
        fn()
    except Exception as e:
        store.post(db, "System", "All", f"{name} failed", f"{type(e).__name__}: {str(e)[:150]}")


def run_news(db, fast: bool = False, now: datetime | None = None) -> dict:
    from app import day_live
    watch = settings.get(db, "watchlist")
    day_watch = day_live.watchlist(db)
    held = [p["symbol"] for p in store.get_portfolio(db)["positions"]]
    out = news.refresh_news(db, sorted(set(watch) | set(day_watch)), held=held, fast=fast)
    settings.put(db, "last_news_refresh", {"at": store.now(), "added": out["added"], "errors": len(out["errors"]),
                                           "fast": fast, "checked": len(out["checked"])})
    # High-importance news on something you hold or on today's watchlist: re-check straight away.
    hit_held = news.high_importance_hits(out["new"], set(held))
    hit_watch = news.high_importance_hits(out["new"], set(day_watch) | set(watch)) - hit_held
    out["rechecked"] = sorted(hit_held | hit_watch)
    if hit_held and prices(db):
        coordinator.run_reviews(db, prices(db), trigger="news", only=hit_held)
    if hit_watch:
        store.post(db, "News", "Coordinator", "re-check", f"High-importance news on {', '.join(sorted(hit_watch))}.")
        if day_live.market_open(now or datetime.now(timezone.utc)):
            day_live._cache.clear()   # fresh bars, not the cached minute
            _quietly(db, "news re-check", lambda: day_live.run(db))
    return out
