"""WhatsApp alerts through CallMeBot (a free third-party relay).

Messages never contain API keys, your balance, or any account details:
only the ticker, share prices (in dollars, as eToro shows them), the
suggested amount for that one trade (pounds, with the dollar figure), and
the reasons. Every message ends with "Advice only. Place trades yourself."

Delivery rules (`deliver`):
  * quiet hours 22:00-07:00 UK time: nothing is sent. Information (reports,
    "a setup was switched off") waits in the outbox and goes at 07:00;
    trade alerts are dropped, because a trade idea is stale by morning.
  * at most 5 messages a UK day. Urgent ones (sell reminders, kill switch)
    still go once the cap is reached; they still respect quiet hours.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx

URL = "https://api.callmebot.com/whatsapp.php"
UK = ZoneInfo("Europe/London")
FOOTER = "Advice only. Place trades yourself."
QUIET_START, QUIET_END = 22, 7
DAILY_CAP = 5


def configured() -> bool:
    return bool(os.getenv("CALLMEBOT_PHONE", "").strip() and os.getenv("CALLMEBOT_APIKEY", "").strip())


def safe_text(text: str) -> str:
    """Write dollar amounts as "USD 173.02", not "$173.02".

    On 16 Nov 2026 every "$1" vanished on the way to WhatsApp ($173.02 arrived
    as 73.02, $148.12 as 48.12), most likely because the relay treats "$<digit>"
    as a placeholder. No "$" is ever followed by a digit in what we send.
    """
    return re.sub(r"\$\s*(?=[\d.,])", "USD ", text)


def with_footer(text: str) -> str:
    return text if text.rstrip().endswith(FOOTER) else f"{text.rstrip()}\n{FOOTER}"


def send(text: str) -> tuple[bool, str]:
    text = safe_text(with_footer(text))
    phone, key = os.getenv("CALLMEBOT_PHONE", "").strip(), os.getenv("CALLMEBOT_APIKEY", "").strip()
    if not (phone and key):
        return False, "CALLMEBOT_PHONE and CALLMEBOT_APIKEY are not set in .env"
    try:
        r = httpx.get(URL, params={"phone": phone, "text": text, "apikey": key}, timeout=30)
    except httpx.HTTPError as e:
        return False, f"network error ({type(e).__name__})"
    ok = r.status_code == 200 and "error" not in r.text.lower()[:200]
    return ok, "sent" if ok else f"CallMeBot replied with HTTP {r.status_code}"


# --- delivery rules ---------------------------------------------------------------
def quiet(now: datetime) -> bool:
    h = now.astimezone(UK).hour
    return h >= QUIET_START or h < QUIET_END


def sent_today(db, now: datetime) -> int:
    uk_day = now.astimezone(UK).date()
    start = datetime(uk_day.year, uk_day.month, uk_day.day, tzinfo=UK).astimezone(timezone.utc).isoformat(timespec="seconds")
    return db.execute("SELECT COUNT(*) FROM outbox WHERE status = 'sent' AND sent_at >= ?", (start,)).fetchone()[0]


def deliver(db, text: str, kind: str, urgent: bool = False, now: datetime | None = None, sender=None) -> tuple[bool, str]:
    """Send now if the rules allow; otherwise queue it (information) or drop
    it (trade alerts). Every attempt is recorded in the outbox table."""
    from app import store
    now = now or datetime.now(timezone.utc)
    sender = sender or send
    text = with_footer(text)
    at = now.isoformat(timespec="seconds")
    if quiet(now):
        if kind in ("report", "info"):
            db.execute("INSERT INTO outbox (at, kind, text, status) VALUES (?,?,?, 'waiting')", (at, kind, text))
            db.commit()
            return False, "quiet hours: queued for 07:00"
        db.execute("INSERT INTO outbox (at, kind, text, status, detail) VALUES (?,?,?, 'dropped', 'quiet hours')",
                   (at, kind, text))
        db.commit()
        return False, "quiet hours (22:00-07:00 UK): not sent"
    if not urgent and sent_today(db, now) >= DAILY_CAP:
        db.execute("INSERT INTO outbox (at, kind, text, status, detail) VALUES (?,?,?, 'dropped', 'daily cap')",
                   (at, kind, text))
        db.commit()
        return False, f"daily cap of {DAILY_CAP} messages reached"
    ok, detail = sender(text)
    db.execute("INSERT INTO outbox (at, kind, text, status, sent_at, detail) VALUES (?,?,?,?,?,?)",
               (at, kind, text, "sent" if ok else "failed", at if ok else None, detail))
    db.commit()
    if not ok:
        store.post(db, "WhatsApp", "You", f"{kind}: not delivered", detail)
    return ok, detail


def flush_outbox(db, now: datetime | None = None, sender=None) -> int:
    """Send waiting information messages once quiet hours are over."""
    now = now or datetime.now(timezone.utc)
    if quiet(now):
        return 0
    sender = sender or send
    n = 0
    for row in db.execute("SELECT * FROM outbox WHERE status = 'waiting' ORDER BY id").fetchall():
        if sent_today(db, now) >= DAILY_CAP:
            break
        ok, detail = sender(row["text"])
        db.execute("UPDATE outbox SET status = ?, sent_at = ?, detail = ? WHERE id = ?",
                   ("sent" if ok else "failed", now.isoformat(timespec="seconds") if ok else None, detail, row["id"]))
        n += ok
    db.commit()
    return n


# --- message texts --------------------------------------------------------------------
def idea_text(idea: dict) -> str:
    from app.plan import buy_plan
    p = buy_plan(idea)
    extra = []
    if idea.get("backtest_win_rate") is not None:
        extra.append(f"SETUP: {p['setup']}, backtest win rate {idea['backtest_win_rate']:.0f}%"
                     + (f", confidence {idea['confidence']:.0f}/100" if idea.get("confidence") is not None else ""))
    if idea.get("pct_of_pot") is not None:
        extra.append(f"SIZE: £{p['amount']:,.0f} = about ${p['amount'] * idea.get('fx', 1.3):,.0f}, "
                     f"{idea['pct_of_pot']:.1f}% of the active pot")
    return "\n".join([
        f"BUY: {p['ticker']} ({p['setup']}) at about ${idea['ref_price']:,.2f}",
        f"WHEN: {p['buy_day']}, just after {p['open_time']} your time. Only if the price is between "
        f"${p['entry_low']:,.2f} and ${p['entry_high']:,.2f}. Skip it after {p['last_buy_time']}.",
        f"AMOUNT: £{p['amount']:,.0f} (about {p['units']:.2f} shares). Real shares, no leverage.",
        *extra,
        f"STOP-LOSS: {p['stop_pct']:.1f}% below the price you pay (about ${p['stop']:,.2f}). "
        f"Lose about £{p['risk']:,.0f} if hit.",
        f"TAKE-PROFIT: {p['target_pct']:.1f}% above the price you pay (about ${p['target']:,.2f}). "
        f"Gain about £{p['reward']:,.0f} if hit.",
        f"SELL BY: {p['sell_day']} before {p['sell_deadline']} your time, if neither is hit.",
        f"Risk {p['risk_level']} | score {p['score']:.0f}/100",
        f"WHY: {p['reason']}",
        f"CANCEL IF: {idea['dont']}" if idea.get("dont") else "",
        "Full plan on the dashboard. Research, not a guarantee. Demo account only.",
    ]).replace("\n\n", "\n")


def day_alert_text(a: dict) -> str:
    """An intraday buy alert. `a` has ticker, price, entry, stop, target, amount_gbp,
    amount_usd, pct_of_pot, setup, backtest_win_rate, confidence, reasons, cancel_if, sell_by_uk."""
    risk_pct = (a["entry"] - a["stop"]) / a["entry"] * 100
    reward_pct = (a["target"] - a["entry"]) / a["entry"] * 100
    return "\n".join([
        f"DAY TRADE BUY: {a['ticker']} now ${a['price']:,.2f}",
        f"ENTRY: about ${a['entry']:,.2f} (skip if it is already above ${a['entry'] * 1.002:,.2f})",
        f"STOP: ${a['stop']:,.2f} ({risk_pct:.2f}% below) | TARGET: ${a['target']:,.2f} ({reward_pct:.2f}% above)",
        f"SIZE: £{a['amount_gbp']:,.0f} (about ${a['amount_usd']:,.0f}), {a['pct_of_pot']:.1f}% of the active pot. "
        f"Real shares, no leverage.",
        f"SETUP: {a['setup']} | backtest win rate {a['backtest_win_rate']:.0f}% | confidence {a['confidence']:.0f}/100",
        f"WHY: {a['reasons']}",
        f"CANCEL IF: {a['cancel_if']}",
        f"SELL BY: {a['sell_by_uk']} your time at the latest (before the US close).",
    ])


def sell_text(symbol: str, reason: str) -> str:
    return f"SELL: {symbol}\n{reason}\nThen close it on the Trades page of the dashboard."


def kill_switch_text(drop_pct: float) -> str:
    return (f"KILL SWITCH: the active pot is down {drop_pct:.1f}% from its peak. New buy ideas are stopped. "
            "Existing stop-losses still apply. Open Settings on the dashboard to switch ideas back on.")


def review_text(ticker: str, action: str, reasons: list[str]) -> str:
    return f"POSITION REVIEW: {ticker} -> {action.upper()}\n" + "\n".join(f"- {r}" for r in reasons)


def paused_text(what: str, live: str, backtest: str) -> str:
    return (f"ALERTS PAUSED: {what}. Live accuracy {live} is well below its backtest ({backtest}). "
            "No more alerts from it until you switch it back on in Settings.")
