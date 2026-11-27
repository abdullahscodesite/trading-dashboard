"""Settings you can change from the Settings page, stored in the database."""
from __future__ import annotations

import json
from dataclasses import replace

from app.config import COSTS, LIMITS, Costs, Limits
from app.watchlist import WATCHLIST

DEFAULTS: dict = {
    "core_pct": 0.85,
    "real_pot_size": None,
    "risk_per_trade": 0.01,
    "max_position": 0.10,
    "max_invested": 0.60,
    "daily_loss_limit": 0.02,
    "kill_switch_drawdown": 0.10,
    "earnings_skip_days": 2,
    "fx_mode": "per_trade",
    "watchlist": list(WATCHLIST),
    "news_refresh_minutes": 1,       # during US market hours; every 15 minutes outside them
    "paused": False,
    "alerts_enabled": False,
    "kill_switch_tripped": False,
    "active_peak": None,
    "day_watchlist": ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "AMZN", "META", "TSLA", "AMD", "GOOGL"],
    "paused_setups": [],             # e.g. "day:vwap", switched off for poor live accuracy
    "paused_bots": [],               # bots whose alerts a red accuracy light paused
    "changelog": [],                 # what changed, for the accuracy report
    # Fed interest-rate decision days. Add next year's dates when they are published.
    "fed_days": ["2026-12-09"],
}
LIMIT_KEYS = ("core_pct", "real_pot_size", "risk_per_trade", "max_position", "max_invested",
              "daily_loss_limit", "kill_switch_drawdown", "earnings_skip_days")


def get_all(db) -> dict:
    out = dict(DEFAULTS)
    for r in db.execute("SELECT key, value FROM settings"):
        out[r["key"]] = json.loads(r["value"])
    return out


def get(db, key: str):
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else DEFAULTS.get(key)


def put(db, key: str, value) -> None:
    db.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
               (key, json.dumps(value)))
    db.commit()


def limits(db) -> Limits:
    s = get_all(db)
    acct = db.execute("SELECT starting_balance FROM account WHERE id = 1").fetchone()
    start = acct["starting_balance"] if acct else LIMITS.start_balance
    return replace(LIMITS, start_balance=start, **{k: s[k] for k in LIMIT_KEYS})


def costs(db) -> Costs:
    return replace(COSTS, fx_mode=get(db, "fx_mode"))
