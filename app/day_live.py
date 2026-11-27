"""Live day trading: the watchlist, signals, alerts and their results.

Runs every minute while the US market is open (app/scheduler.py).

  * Watchlist: 5-minute bars for the day-trading tickers (one batched
    yfinance request), merged with the archive so relative volume has 10
    earlier sessions to compare with. Unfinished bars are dropped.
  * Signals: on the bar size the active model was tested on (1-hour bars),
    with the active model's setting. Every signal is logged in day_signals
    and scored at the close, alerted or not.
  * Alerts: only when every rule passes (alert_gate.check_accuracy_rules plus
    the day-trading risk rules below) and the model was worth trading after
    costs. WhatsApp goes through alerts.deliver (quiet hours, daily cap).

Day-trading risk rules (your rules): 0.5% of the active pot at risk per
trade, at most 3 day trades a day, stop after 2 losses or -1.5% in a day,
no entries after 15:30 New York time, everything sold by 15:50. Real
shares, no leverage, long only.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from app import alert_gate, alerts, models, settings, store
from app.agents import daytrade as dt
from app.backtest.intraday import DayRules

NY, UK = ZoneInfo("America/New_York"), ZoneInfo("Europe/London")
DAY_WATCHLIST = ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "AMZN", "META", "TSLA", "AMD", "GOOGL"]
RULES = DayRules()
_cache: dict = {}


def watchlist(db) -> list[str]:
    return settings.get(db, "day_watchlist") or list(DAY_WATCHLIST)


def completed(df: pd.DataFrame, minutes: int, now_ny: datetime) -> pd.DataFrame:
    """Drop the bar that is still forming."""
    cutoff = now_ny.replace(tzinfo=None) - timedelta(minutes=minutes)
    return df[df.index <= cutoff]


def bars(tickers: list[str], interval: str, now_ny: datetime, fetch=None, max_age: float = 55.0) -> dict[str, pd.DataFrame]:
    """Archive + fresh bars, re-downloaded at most every `max_age` seconds."""
    from app.data import intraday
    key = (interval, tuple(tickers))
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < max_age:
        return hit[1]
    fresh = (fetch or intraday.download)(tickers, interval, 2 if interval != "1h" else 5)
    saved = intraday.load(tickers, interval)
    size = 60 if interval == "1h" else int(interval.rstrip("m"))
    out = {t: completed(intraday.merge(saved.get(t), fresh[t]) if t in fresh else saved[t], size, now_ny)
           for t in tickers if t in fresh or t in saved}
    _cache[key] = (time.time(), out)
    return out


def day_state(db, day: str) -> dict:
    """Today's day-trade alerts you were sent, assumed taken, for the daily limits."""
    rows = store.rows(db, "SELECT * FROM alert_log WHERE kind = 'day' AND day = ? AND sent = 1 ORDER BY id", (day,))
    done = [r for r in rows if r["result_r"] is not None]
    pnl = sum((r["result_r"] or 0) * (r["amount_gbp"] or 0) * (r["entry"] - r["stop"]) / r["entry"] for r in done)
    return {"taken": len(rows), "losses": sum(1 for r in done if r["result_r"] < 0), "pnl_gbp": pnl}


def risk_check(state: dict, pot: float, now_ny: datetime) -> str | None:
    t = now_ny.hour * 60 + now_ny.minute
    if t >= dt.LAST_ENTRY:
        return "no new day trades after 15:30 New York time"
    if state["taken"] >= RULES.max_trades:
        return f"already {RULES.max_trades} day trades today"
    if state["losses"] >= RULES.max_losses:
        return f"{RULES.max_losses} losing day trades today: stopped for the day"
    if state["pnl_gbp"] <= -RULES.day_loss * pot:
        return f"down {RULES.day_loss:.1%} today: stopped for the day"
    return None


def size(pot: float, entry: float, stop: float, fx: float) -> dict:
    risk_gbp = RULES.risk_per_trade * pot
    shares = min(risk_gbp * fx / (entry - stop), RULES.max_position * pot * fx / entry)
    amount_usd = shares * entry
    return {"shares": shares, "amount_usd": amount_usd, "amount_gbp": amount_usd / fx,
            "pct_of_pot": amount_usd / fx / pot * 100, "risk_gbp": shares * (entry - stop) / fx}


def result_r(entry: float, stop: float, exit_px: float, side: float) -> float:
    """Result in R after costs (side = cost per buy and per sell, conversion included)."""
    return (exit_px * (1 - side) - entry * (1 + side)) / (entry - stop)


def entry_time(row: dict, signal_minutes: int) -> pd.Timestamp:
    """When the trade would have been bought: the open of the bar after the
    signal bar (signals), or the 5-minute bar after the alert was sent (alerts)."""
    if row.get("signal_time"):
        return pd.Timestamp(row["signal_time"]) + pd.Timedelta(minutes=signal_minutes)
    sent = pd.Timestamp(datetime.fromisoformat(row["at"]).astimezone(NY).replace(tzinfo=None))
    return sent.ceil("5min")


def resolve(db, prices_5m: dict[str, pd.DataFrame], side: float, now_ny: datetime, signal_minutes: int = 60) -> int:
    """Score open signals and day alerts with the 5-minute bars after their entry."""
    n = 0
    for table in ("day_signals", "alert_log"):
        extra = " AND kind = 'day'" if table == "alert_log" else ""
        for r in store.rows(db, f"SELECT * FROM {table} WHERE status = 'open'{extra}"):
            df = prices_5m.get(r["ticker"])
            if df is None:
                continue
            start = entry_time(r, signal_minutes)
            day_bars = df[(df.index >= start) & (df.index.date == date.fromisoformat(r["day"]))]
            prep = day_bars.assign(t=dt.minutes(day_bars.index)) if len(day_bars) else None
            closed = now_ny.date().isoformat() > r["day"] or (now_ny.hour * 60 + now_ny.minute) >= dt.FLAT_BY
            if prep is None or prep.empty:
                if closed:
                    db.execute(f"UPDATE {table} SET status = 'no data', resolved_at = ? WHERE id = ?", (store.now(), r["id"]))
                continue
            j, exit_px, why = dt.simulate_exit(prep.reset_index(drop=True), 0, r["entry"], r["stop"], r["target"])
            finished = why != "close before 16:00" or closed
            if not finished:
                continue
            res = result_r(r["entry"], r["stop"], exit_px, side)
            status = "win" if res > 0 else "loss"
            db.execute(f"UPDATE {table} SET status = ?, exit_price = ?, result_r = ?, resolved_at = ? WHERE id = ?",
                       (status, exit_px, res, store.now(), r["id"]))
            n += 1
    db.commit()
    return n


def run(db, now: datetime | None = None, fetch=None, send=None, pot: float | None = None, fx: float | None = None) -> dict:
    from app import jobs
    from app.portfolio import ledger
    now = now or datetime.now(timezone.utc)
    now_ny = now.astimezone(NY)
    day = now_ny.date().isoformat()
    tickers = watchlist(db)
    model = models.active("daytrade") or {}
    cfg = dt.Config(**model["config"]) if model.get("config") else None
    interval = model.get("interval", "1h")
    five = bars(tickers, "5m", now_ny, fetch)
    sig_bars = five if interval == "5m" else bars(tickers, interval, now_ny, fetch, max_age=290)
    costs = settings.costs(db)
    if pot is None or fx is None:
        prices = jobs.prices(db)
        from app.config import FX_TICKER
        fx = fx or (float(prices[FX_TICKER]["Close"].iloc[-1]) if FX_TICKER in prices else 1.3)
        if pot is None:
            limits = settings.limits(db)
            pot = ledger.active_pot(db, {t: float(df["Close"].iloc[-1]) for t, df in prices.items() if len(df)},
                                    fx, limits, costs)["equity"]
    rows, signals = [], []
    for t in tickers:
        if t not in five:
            continue
        prep5 = dt.prepare(five[t])
        snap = dt.snapshot(prep5, day)
        sig = None
        if cfg is not None and t in sig_bars:
            sig = dt.live_signal(dt.prepare(sig_bars[t]), cfg, day)
        rows.append({"ticker": t, **(snap or {}), "signal": sig})
        if sig:
            signals.append((t, sig))
    settings.put(db, "day_watch", {"at": store.now(), "day": day, "config": cfg.label() if cfg else None,
                                   "interval": interval, "rows": rows})
    sent = []
    state = day_state(db, day)
    for t, sig in signals:
        exists = db.execute("SELECT id FROM day_signals WHERE day = ? AND ticker = ? AND setup = ?",
                            (day, t, sig["setup"])).fetchone()
        if exists:
            continue
        from app.retrain import confidence
        conf = confidence(sig["rvol"], sig["gap"], (model.get("alert") or {}).get("confidence_table"))
        numbers = (model.get("alert") or {}).get("setups", {}).get(sig["setup"], {})
        problems = []
        if not model.get("trade"):
            problems.append("the backtest found no day-trading setting that makes money after costs in your currency")
        if not sig["fresh"]:
            problems.append("the signal was not on the newest bar (the dashboard was not running when it happened)")
        veto = risk_check(state, pot, now_ny)
        if veto:
            problems.append(f"Risk Manager: {veto}")
        problems += alert_gate.check_accuracy_rules(db, "day", sig["setup"], conf, now)
        if not settings.get(db, "alerts_enabled"):
            problems.append("WhatsApp alerts are switched off in Settings")
        if settings.get(db, "paused"):
            problems.append("trading is paused in Settings")
        live_px = alert_gate.live_quote(t) if not problems else None
        if not problems and live_px is not None and abs(live_px / sig["price"] - 1) > 0.003:
            problems.append(f"the live price {live_px:,.2f} has moved more than 0.3% from the signal")
        db.execute("INSERT INTO day_signals (at, day, ticker, setup, config, model_version, signal_time, entry, stop, "
                   "target, rvol, gap, taken, why_not) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (store.now(), day, t, sig["setup"], cfg.label(), model.get("version"), sig["signal_time"], sig["price"],
                    sig["stop"], sig["target"], sig["rvol"], sig["gap"], int(not problems), "; ".join(problems) or None))
        db.commit()
        sz = size(pot, sig["price"], sig["stop"], fx)
        flat_uk = now_ny.replace(hour=15, minute=50, second=0, microsecond=0).astimezone(UK).strftime("%H:%M")
        alert = {"ticker": t, "price": sig["price"], "entry": sig["price"], "stop": sig["stop"], "target": sig["target"],
                 **sz, "setup": sig["setup"], "backtest_win_rate": numbers.get("win_rate") or 0, "confidence": conf,
                 "reasons": _why(sig, cfg), "sell_by_uk": flat_uk,
                 "cancel_if": f"the price is below ${sig['stop']:,.2f} before you buy, it is after 15:30 New York time, "
                              "or a Fed/CPI/jobs/BoE release is due within 30 minutes"}
        ok, detail = (False, "; ".join(problems)) if problems else alerts.deliver(db, alerts.day_alert_text(alert), "trade", sender=send)
        from app.agents.coordinator import log_alert
        log_alert(db, "day", "Day Trading", {**alert, "ref_price": sig["price"], "amount": sz["amount_gbp"]}, day, ok,
                  None if ok else detail, None)
        store.post(db, "Day Trading", "You", f"{t}: {sig['setup']} signal", "alert sent" if ok else f"not alerted: {detail}")
        if ok:
            state["taken"] += 1
            sent.append(t)
    resolve(db, five, costs.side, now_ny, 60 if interval == "1h" else int(interval.rstrip("m")))
    return {"rows": len(rows), "signals": len(signals), "sent": sent}


def _why(sig: dict, cfg) -> str:
    parts = [{"orb": "broke above its opening range", "vwap": "reclaimed VWAP (the day's average traded price)",
              "pmh": "broke above its pre-market high"}.get(sig["setup"][:3] if sig["setup"].startswith("orb") else sig["setup"], sig["setup"])]
    if sig.get("rvol") is not None:
        parts.append(f"relative volume {sig['rvol']:.1f}x")
    if sig.get("gap") is not None:
        parts.append(f"gap {sig['gap'] * 100:+.1f}%")
    if sig.get("above_pmh"):
        parts.append("above the pre-market high")
    return ", ".join(parts)


def market_open(now: datetime) -> bool:
    ny = now.astimezone(NY)
    return ny.weekday() < 5 and (9, 30) <= (ny.hour, ny.minute) < (16, 5)
