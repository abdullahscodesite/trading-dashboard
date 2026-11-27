"""Automatic results for swing alerts, and switching off setups that underperform.

Swing alerts are scored on daily prices as the backtest does: bought at the
next day's open, stop first, then target, then sold after the holding
period. The result is in R after costs (spread plus currency conversion on
both legs). Day-trading alerts are scored in app/day_live.py.

Setup switch-off: once a setup type has at least 10 scored alerts and its
live win rate is clearly below its backtest win rate (one-sided binomial
test at the 5% level), alerts for it stop and you get a WhatsApp message.
Switch it back on in Settings.
"""
from __future__ import annotations

from app import alerts, models, settings, store
from app.accuracy import binom_cdf, first_touch

MIN_ALERTS = 10


def resolve_swing(db, prices: dict, side: float) -> int:
    n = 0
    for r in store.rows(db, "SELECT * FROM alert_log WHERE kind = 'swing' AND status = 'open'"):
        df = prices.get(r["ticker"])
        if df is None or not r["entry"] or r["entry"] <= r["stop"]:
            continue
        ret = first_touch(df, r["day"], r["stop"], r["target"], r["max_hold"] or 30)
        if ret is None:
            continue
        net = (1 + ret) * (1 - side) / (1 + side) - 1
        res = net / ((r["entry"] - r["stop"]) / r["entry"])
        db.execute("UPDATE alert_log SET status = ?, result_r = ?, resolved_at = ? WHERE id = ?",
                   ("win" if res > 0 else "loss", res, store.now(), r["id"]))
        n += 1
    db.commit()
    return n


def live_by_setup(db, kind: str) -> dict[str, dict]:
    if kind == "day":
        rows = store.rows(db, "SELECT setup, result_r FROM day_signals WHERE result_r IS NOT NULL")
    else:
        rows = store.rows(db, "SELECT setup, result_r FROM alert_log WHERE kind = 'swing' AND result_r IS NOT NULL")
    out: dict[str, dict] = {}
    for r in rows:
        s = out.setdefault(r["setup"], {"n": 0, "wins": 0})
        s["n"] += 1
        s["wins"] += r["result_r"] > 0
    return out


def check_setup_pauses(db, send=None) -> list[str]:
    paused = set(settings.get(db, "paused_setups") or [])
    notices = []
    for kind, bot in (("swing", "swing"), ("day", "daytrade")):
        model = models.active(bot) or {}
        base = (model.get("alert") or {}) if bot == "swing" else (model.get("alert") or {}).get("setups", {})
        for setup, live in live_by_setup(db, kind).items():
            key = f"{kind}:{setup}"
            b = base.get(setup, {}).get("win_rate")
            if key in paused or b is None or live["n"] < MIN_ALERTS:
                continue
            if binom_cdf(live["wins"], live["n"], b / 100) < 0.05:
                paused.add(key)
                live_txt = f"{live['wins'] / live['n'] * 100:.0f}% from {live['n']} alerts"
                text = alerts.paused_text(f"{kind} setup '{setup}'", live_txt, f"{b:.0f}% win rate")
                store.post(db, "Accuracy", "You", f"{key}: paused", text)
                alerts.deliver(db, text, "info", sender=send)
                notices.append(text)
    settings.put(db, "paused_setups", sorted(paused))
    return notices
