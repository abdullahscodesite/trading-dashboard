"""News Agent: collects news and scheduled events, and tags each item.

Input:  company and market news from Finnhub; the earnings calendar from
        Finnhub; CPI, jobs and GDP release dates from FRED; Fed decision days
        from Settings.
Output: each news item tagged with ticker, sentiment (-1 to +1), importance
        (low / medium / high) and event type, plus a calendar of events.

News is used as a FILTER only. It can block or pause a buy idea; it is never
a reason to buy on its own. Tagging is done with word lists and rules (no
paid AI service), so treat the sentiment as a rough guide.
"""
from __future__ import annotations

import hashlib
import os
import re
from datetime import date, datetime, timedelta, timezone

import httpx

from app import store

POSITIVE = set("beat beats surge surges soar soars jump jumps record upgrade upgraded raises raised growth "
               "profit strong outperform rally rallies gain gains wins approval approved buyback tops bullish "
               "rebound boost boosts higher exceeds expands breakthrough".split())
NEGATIVE = set("miss misses plunge plunges fall falls drop drops cut cuts downgrade downgraded lawsuit sued "
               "probe investigation recall loss losses weak warning warns layoffs fraud decline declines slump "
               "bearish lower fine fined ban halt bankruptcy tumble tumbles slashed sinks delays delay "
               "shortfall breach".split())
EVENT_RULES = [
    ("earnings", ("earnings", "quarterly results", "eps", "first-quarter", "second-quarter", "third-quarter",
                  "fourth-quarter", " q1 ", " q2 ", " q3 ", " q4 ")),
    ("guidance", ("guidance", "outlook", "forecast")),
    ("rate decision", ("fomc", "federal reserve", "the fed ", "rate cut", "rate hike", "interest rate")),
    ("macro data", ("inflation", " cpi", "jobs report", "payrolls", " gdp", "unemployment")),
    ("M&A", ("acquire", "acquisition", "merger", "takeover", "buyout")),
    ("lawsuit", ("lawsuit", " sues ", " sued ", "court", "settlement", "antitrust")),
    ("analyst rating", ("upgrade", "downgrade", "price target")),
    ("management", (" ceo", " cfo", "resign", "steps down")),
    ("dividend or buyback", ("dividend", "buyback", "repurchase")),
]
BIG_EVENTS = {"earnings", "guidance", "rate decision", "M&A", "lawsuit"}
FRED_RELEASES = {10: "US inflation report (CPI)", 50: "US jobs report", 53: "US GDP report"}


def sentiment(text: str) -> float:
    words = re.findall(r"[a-z]+", text.lower())
    p, n = sum(w in POSITIVE for w in words), sum(w in NEGATIVE for w in words)
    return round((p - n) / (p + n + 1), 2)


def event_type(text: str) -> str:
    low = f" {text.lower()} "
    return next((name for name, keys in EVENT_RULES if any(k in low for k in keys)), "other")


def importance(event: str, score: float) -> str:
    if event in BIG_EVENTS and abs(score) >= 0.3:
        return "high"
    if event != "other" or abs(score) >= 0.5:
        return "medium"
    return "low"


def tag(headline: str, summary: str = "") -> dict:
    text = f"{headline}. {summary}"
    s, e = sentiment(text), event_type(text)
    return {"sentiment": s, "event_type": e, "importance": importance(e, s)}


# --- fetching ---------------------------------------------------------------
def _get(url: str, params: dict, headers: dict | None = None) -> object:
    """GET that never lets a key leak into an error message."""
    try:
        r = httpx.get(url, params=params, headers=headers, timeout=20)
    except httpx.HTTPError as e:
        raise RuntimeError(f"network error ({type(e).__name__})") from None
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return r.json()


def _finnhub(path: str, **params) -> object:
    key = os.getenv("FINNHUB_API_KEY", "").strip()
    if not key:
        raise RuntimeError("FINNHUB_API_KEY is not set")
    return _get(f"https://finnhub.io/api/v1/{path}", params, {"X-Finnhub-Token": key})


def story_key(headline: str) -> str:
    """The same story reaches us under several tickers and sources, with small
    differences in punctuation. Two headlines are one story when their
    letters and digits match."""
    norm = re.sub(r"[^a-z0-9]+", " ", headline.lower()).strip()
    return hashlib.sha1(norm[:140].encode()).hexdigest()


def mentioned_tickers(text: str) -> set[str]:
    """Watchlist tickers a headline names, by company name or by $TICKER."""
    from app.watchlist import WATCHLIST
    low, found = f" {text.lower()} ", set()
    for t, (name, _kind, keys) in WATCHLIST.items():
        if f"${t.lower()}" in low or f"({t.lower()})" in low:
            found.add(t)
        elif _kind == "stock" and any(re.search(rf"\b{re.escape(k)}\b", low) for k in (name.lower(), *keys)):
            found.add(t)
    return found


def save_items(db, ticker: str, items: list[dict]) -> int:
    """Store new stories. A story already stored under another ticker is not
    added twice: the ticker is added to its list instead."""
    return len(save_items_detailed(db, ticker, items))


def save_items_detailed(db, ticker: str, items: list[dict]) -> list[dict]:
    new = []
    for it in items:
        headline = (it.get("headline") or "").strip()
        if not headline or not it.get("datetime"):
            continue
        at = datetime.fromtimestamp(it["datetime"], timezone.utc).isoformat(timespec="seconds")
        uid = story_key(headline)
        tickers = ({ticker} - {"MARKET"}) | mentioned_tickers(headline)
        row = db.execute("SELECT tickers FROM news WHERE id = ?", (uid,)).fetchone()
        if row:
            have = {x for x in (row["tickers"] or "").split(",") if x}
            if tickers - have:
                db.execute("UPDATE news SET tickers = ? WHERE id = ?", (_join(have | tickers), uid))
            continue
        t = tag(headline, it.get("summary") or "")
        db.execute("INSERT INTO news (id, at, ticker, headline, summary, source, url, sentiment, importance, "
                   "event_type, tickers) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (uid, at, ticker, headline, (it.get("summary") or "")[:600], it.get("source"),
                    it.get("url"), t["sentiment"], t["importance"], t["event_type"], _join(tickers or {"MARKET"})))
        new.append({"id": uid, "at": at, "tickers": sorted(tickers), "headline": headline, **t})
    db.commit()
    return new


def _join(tickers: set[str]) -> str:
    return "," + ",".join(sorted(tickers)) + ","


def rotation(db, tickers: list[str], size: int) -> list[str]:
    """The next `size` tickers in turn, so every ticker is checked every few minutes."""
    from app import settings
    if len(tickers) <= size:
        return list(tickers)
    start = int(settings.get(db, "news_rotation") or 0) % len(tickers)
    settings.put(db, "news_rotation", (start + size) % len(tickers))
    return [tickers[(start + i) % len(tickers)] for i in range(size)]


def refresh_news(db, tickers: list[str], days: int = 3, held: list[str] | None = None,
                 fast: bool = False, batch: int = 10) -> dict:
    """Market news plus company news.

    fast (market hours, every minute): market news, every ticker you hold,
    and the next `batch` watchlist tickers in turn. That is at most about
    20 Finnhub calls a minute, a third of the free limit of 60, leaving room
    for live quotes. Otherwise: every ticker."""
    today = date.today()
    added, errors, new = 0, [], []
    held = [t for t in (held or []) if t]
    try:
        got = save_items_detailed(db, "MARKET", _finnhub("news", category="general"))
        new += got
    except RuntimeError as e:
        errors.append(f"market news: {e}")
    wanted = list(dict.fromkeys(held + (rotation(db, [t for t in tickers if t not in held], batch) if fast else tickers)))
    for t in wanted:
        try:
            new += save_items_detailed(db, t, _finnhub("company-news", symbol=t.replace("-", "."),
                                                       **{"from": (today - timedelta(days=1 if fast else days)).isoformat(),
                                                          "to": today.isoformat()}))
        except RuntimeError as e:
            errors.append(f"{t}: {e}")
    added = len(new)
    store.post(db, "News", "Coordinator", "news refreshed",
               {"new_items": added, "checked": len(wanted), "errors": errors[:5], "error_count": len(errors)})
    return {"added": added, "errors": errors, "new": new, "checked": wanted}


def high_importance_hits(new: list[dict], watch: set[str]) -> set[str]:
    """Tickers in `watch` named by a new high-importance story."""
    return {t for n in new if n["importance"] == "high" for t in n["tickers"] if t in watch}


def age(at: str, now: datetime | None = None) -> str:
    """'4 min ago', '3 h ago', '2 days ago'."""
    now = now or datetime.now(timezone.utc)
    secs = (now - datetime.fromisoformat(at)).total_seconds()
    if secs < 90:
        return "just now"
    if secs < 3600:
        return f"{int(secs // 60)} min ago"
    if secs < 172800:
        return f"{int(secs // 3600)} h ago"
    return f"{int(secs // 86400)} days ago"


def refresh_calendar(db, tickers: list[str], fed_days: list[str], days_ahead: int = 30) -> dict:
    today = date.today()
    end = today + timedelta(days=days_ahead)
    errors, wanted = [], {t.replace("-", "."): t for t in tickers}
    db.execute("DELETE FROM calendar WHERE day >= ?", (today.isoformat(),))
    for d in fed_days:
        if d >= today.isoformat():
            _event(db, d, "rate decision", "", "US Federal Reserve interest-rate decision")
    try:
        cal = _finnhub("calendar/earnings", **{"from": today.isoformat(), "to": end.isoformat()})
        for row in cal.get("earningsCalendar", []):
            if row.get("symbol") in wanted and row.get("date"):
                t = wanted[row["symbol"]]
                _event(db, row["date"], "earnings", t, f"{t} earnings report")
    except RuntimeError as e:
        errors.append(f"earnings calendar: {e}")
    fred = os.getenv("FRED_API_KEY", "").strip()
    for rid, title in FRED_RELEASES.items() if fred else ():
        try:
            data = _get("https://api.stlouisfed.org/fred/release/dates",
                        {"release_id": rid, "api_key": fred, "file_type": "json", "sort_order": "desc", "limit": 12,
                         "include_release_dates_with_no_data": "true", "realtime_end": "9999-12-31"})
            for row in data.get("release_dates", []):
                if today.isoformat() <= row["date"] <= end.isoformat():
                    _event(db, row["date"], "macro data", "", title)
        except RuntimeError as e:
            errors.append(f"{title}: {e}")
    if not fred:
        errors.append("FRED_API_KEY is not set")
    db.commit()
    store.post(db, "News", "Risk Manager", "calendar refreshed", {"errors": errors})
    return {"errors": errors}


def _event(db, day: str, kind: str, ticker: str, title: str) -> None:
    db.execute("INSERT OR REPLACE INTO calendar VALUES (?,?,?,?)", (day, kind, ticker, title))


# --- questions other agents ask ----------------------------------------------
def news_on(db, ticker: str, day: str, window_days: int = 1) -> list[dict]:
    """What was in the news for this ticker on (and just before) this day?"""
    d = date.fromisoformat(day[:10])
    return store.rows(db, "SELECT * FROM news WHERE (tickers LIKE ? OR tickers = ',MARKET,') AND at >= ? AND at < ? "
                          "ORDER BY CASE importance WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, at DESC",
                      (f"%,{ticker},%", (d - timedelta(days=window_days)).isoformat(), (d + timedelta(days=1)).isoformat()))


def about(n: dict, ticker: str) -> bool:
    return f",{ticker}," in (n.get("tickers") or f",{n.get('ticker')},")


def label_cause(db, ticker: str, day: str) -> str | None:
    """Best guess at what caused a price move: the most important company news item."""
    own = [n for n in news_on(db, ticker, day) if about(n, ticker)]
    return f"{own[0]['event_type']}: {own[0]['headline']}" if own else None


def upcoming(db, days: int = 14, today: date | None = None) -> list[dict]:
    today = today or date.today()
    return store.rows(db, "SELECT * FROM calendar WHERE day >= ? AND day <= ? ORDER BY day, kind",
                      (today.isoformat(), (today + timedelta(days=days)).isoformat()))


def next_sessions(today: date, n: int) -> list[str]:
    """Today plus the next n weekdays, as ISO dates."""
    out, d = [today.isoformat()], today
    while len(out) <= n:
        d += timedelta(days=1)
        if d.weekday() < 5:
            out.append(d.isoformat())
    return out


def buy_filter(db, ticker: str, skip_days: int = 2, today: date | None = None,
               now: datetime | None = None) -> str | None:
    """A reason NOT to buy this ticker now, or None. News never gives a reason to buy."""
    today = today or date.today()
    days = next_sessions(today, skip_days)
    marks = ",".join("?" * len(days))
    hit = db.execute(f"SELECT * FROM calendar WHERE day IN ({marks}) AND kind = 'earnings' AND ticker = ? "
                     "ORDER BY day", (*days, ticker)).fetchone()
    if hit:
        return f"{ticker} reports earnings on {hit['day']}, within {skip_days} trading days."
    market = db.execute("SELECT * FROM calendar WHERE day IN (?, ?) AND kind IN ('rate decision', 'macro data') "
                        "ORDER BY day", (days[0], days[min(1, len(days) - 1)])).fetchone()
    if market:
        return f"{market['title']} is due on {market['day']}."
    since = ((now or datetime.now(timezone.utc)) - timedelta(hours=48)).isoformat(timespec="seconds")
    bad = db.execute("SELECT * FROM news WHERE tickers LIKE ? AND at >= ? AND importance = 'high' AND sentiment <= -0.3 "
                     "ORDER BY at DESC", (f"%,{ticker},%", since)).fetchone()
    if bad:
        return f"Important negative news in the last 48 hours: \"{bad['headline']}\"."
    return None
