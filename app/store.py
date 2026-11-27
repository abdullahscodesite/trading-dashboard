"""Local SQLite storage: the portfolio record, trades you record by hand,
settings, news, ideas, and the shared message log the agents talk through."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app.config import DATA_DIR, LIMITS

SCHEMA = """
CREATE TABLE IF NOT EXISTS account (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    currency TEXT NOT NULL, starting_balance REAL NOT NULL, cash REAL NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, side TEXT NOT NULL DEFAULT 'BUY',
    units REAL NOT NULL, open_rate REAL NOT NULL, amount REAL NOT NULL, opened TEXT,
    stop_loss REAL, take_profit REAL, reason TEXT,
    pot TEXT NOT NULL DEFAULT 'active', currency TEXT NOT NULL DEFAULT 'USD', setup TEXT);
CREATE TABLE IF NOT EXISTS my_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, side TEXT NOT NULL DEFAULT 'BUY',
    opened TEXT, closed TEXT, open_rate REAL, close_rate REAL, units REAL, amount REAL,
    net_profit REAL NOT NULL, fees REAL DEFAULT 0, stop_loss REAL, take_profit REAL, reason TEXT,
    pot TEXT NOT NULL DEFAULT 'active', currency TEXT NOT NULL DEFAULT 'USD', setup TEXT, regime TEXT);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, sender TEXT NOT NULL,
    recipient TEXT NOT NULL, topic TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS news (
    id TEXT PRIMARY KEY, at TEXT NOT NULL, ticker TEXT NOT NULL, headline TEXT NOT NULL, summary TEXT,
    source TEXT, url TEXT, sentiment REAL, importance TEXT, event_type TEXT);
CREATE INDEX IF NOT EXISTS news_ticker_at ON news (ticker, at);
CREATE TABLE IF NOT EXISTS calendar (
    day TEXT NOT NULL, kind TEXT NOT NULL, ticker TEXT NOT NULL DEFAULT '', title TEXT NOT NULL,
    PRIMARY KEY (day, kind, ticker));
CREATE TABLE IF NOT EXISTS signals (
    day TEXT NOT NULL, ticker TEXT NOT NULL, decision TEXT NOT NULL, score REAL, setup TEXT,
    close REAL, atr REAL, reasons TEXT, PRIMARY KEY (day, ticker));
CREATE TABLE IF NOT EXISTS ideas (
    id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, ticker TEXT NOT NULL, setup TEXT,
    ref_price REAL, entry_low REAL, entry_high REAL, stop REAL, target REAL, amount REAL, units REAL,
    risk REAL, score REAL, risk_level TEXT, reason TEXT, dont TEXT, status TEXT NOT NULL DEFAULT 'new',
    UNIQUE (day, ticker));
CREATE TABLE IF NOT EXISTS vetoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, day TEXT NOT NULL, ticker TEXT NOT NULL,
    reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, position_id INTEGER, ticker TEXT NOT NULL,
    action TEXT NOT NULL, reasons TEXT NOT NULL, trigger TEXT);
CREATE TABLE IF NOT EXISTS snapshots (
    day TEXT PRIMARY KEY, account_value REAL, active_value REAL, core_value REAL, cash REAL,
    fx REAL);
-- every WhatsApp trade alert (sent or held back) and how it turned out
CREATE TABLE IF NOT EXISTS alert_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, day TEXT NOT NULL, kind TEXT NOT NULL,
    bot TEXT NOT NULL, ticker TEXT NOT NULL, side TEXT NOT NULL, setup TEXT, price REAL, entry REAL,
    stop REAL, target REAL, amount_gbp REAL, pct_of_pot REAL, confidence REAL, backtest_win_rate REAL,
    reasons TEXT, cancel_if TEXT, sent INTEGER NOT NULL DEFAULT 0, held_back TEXT,
    status TEXT NOT NULL DEFAULT 'open', exit_price REAL, result_r REAL, resolved_at TEXT, max_hold INTEGER);
-- every live intraday signal, alerted or not, so day-trading accuracy covers them all
CREATE TABLE IF NOT EXISTS day_signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, day TEXT NOT NULL, ticker TEXT NOT NULL,
    setup TEXT NOT NULL, config TEXT, model_version TEXT, signal_time TEXT, entry REAL, stop REAL,
    target REAL, rvol REAL, gap REAL, taken INTEGER NOT NULL DEFAULT 0, why_not TEXT,
    status TEXT NOT NULL DEFAULT 'open', exit_price REAL, result_r REAL, resolved_at TEXT,
    UNIQUE (day, ticker, setup));
CREATE TABLE IF NOT EXISTS accuracy_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, period_start TEXT NOT NULL,
    period_end TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS downtime (
    id INTEGER PRIMARY KEY AUTOINCREMENT, start TEXT NOT NULL, end TEXT NOT NULL, minutes REAL NOT NULL,
    cause TEXT NOT NULL);
-- WhatsApp messages waiting for quiet hours to end
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL,
    expires_at TEXT, status TEXT NOT NULL DEFAULT 'waiting', sent_at TEXT, detail TEXT);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    if path is None:
        DATA_DIR.mkdir(exist_ok=True)
        path = DATA_DIR / "app.db"
    db = sqlite3.connect(path, check_same_thread=False, timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    for table, column, kind in (("positions", "pot", "TEXT NOT NULL DEFAULT 'active'"),
                                ("positions", "currency", "TEXT NOT NULL DEFAULT 'USD'"),
                                ("positions", "setup", "TEXT"),
                                ("my_trades", "pot", "TEXT NOT NULL DEFAULT 'active'"),
                                ("my_trades", "currency", "TEXT NOT NULL DEFAULT 'USD'"),
                                ("my_trades", "setup", "TEXT"), ("my_trades", "regime", "TEXT"),
                                ("positions", "sell_by", "TEXT"), ("ideas", "stop_dist", "REAL"),
                                ("ideas", "target_dist", "REAL"), ("ideas", "max_hold", "INTEGER"),
                                ("ideas", "buy_on", "TEXT"), ("ideas", "sell_by", "TEXT"),
                                ("positions", "fx_open", "REAL"), ("my_trades", "fx_open", "REAL"),
                                ("news", "tickers", "TEXT"), ("my_trades", "day_trade", "INTEGER NOT NULL DEFAULT 0"),
                                ("positions", "day_trade", "INTEGER NOT NULL DEFAULT 0")):
        if column not in {r[1] for r in db.execute(f"PRAGMA table_info({table})")}:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    db.execute("UPDATE news SET tickers = ',' || ticker || ',' WHERE tickers IS NULL")
    db.commit()
    return db


def rows(db, sql: str, args: tuple = ()) -> list[dict]:
    return [dict(r) for r in db.execute(sql, args)]


def set_account(db, cash: float, starting_balance: float | None = None,
                currency: str = LIMITS.currency) -> None:
    start = cash if starting_balance is None else starting_balance
    db.execute("INSERT INTO account (id, currency, starting_balance, cash, updated_at) VALUES (1,?,?,?,?) "
               "ON CONFLICT(id) DO UPDATE SET currency=excluded.currency, cash=excluded.cash, "
               "starting_balance=excluded.starting_balance, updated_at=excluded.updated_at",
               (currency, start, cash, now()))
    db.commit()


def change_cash(db, delta: float) -> None:
    db.execute("UPDATE account SET cash = cash + ?, updated_at = ? WHERE id = 1", (delta, now()))
    db.commit()


def get_portfolio(db) -> dict | None:
    acct = db.execute("SELECT * FROM account WHERE id = 1").fetchone()
    if acct is None:
        return None
    positions = rows(db, "SELECT * FROM positions ORDER BY symbol")
    return {**dict(acct), "positions": positions,
            "trades_recorded": db.execute("SELECT COUNT(*) FROM my_trades").fetchone()[0]}


def post(db, sender: str, recipient: str, topic: str, body: dict | str) -> int:
    """One agent tells another something. Everything shows on the Agent log page."""
    text = body if isinstance(body, str) else json.dumps(body, default=str)
    cur = db.execute("INSERT INTO messages (at, sender, recipient, topic, body) VALUES (?,?,?,?,?)",
                     (now(), sender, recipient, topic, text))
    db.commit()
    return cur.lastrowid


def messages(db, limit: int = 200, sender: str | None = None) -> list[dict]:
    q, args = "SELECT * FROM messages", []
    if sender:
        q, args = q + " WHERE sender = ?", [sender]
    return rows(db, q + " ORDER BY id DESC LIMIT ?", (*args, limit))
