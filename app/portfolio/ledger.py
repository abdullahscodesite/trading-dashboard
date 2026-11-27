"""The trades you record by hand, and the money in each pot. Everything is in pounds.

The system never places orders. You place them on eToro, then record them
here so the dashboard, the limits and the Pattern Agent stay accurate.

US share prices are in dollars, as eToro shows them. Each position remembers
the exchange rate on the day it was bought (`fx_open`, dollars per pound),
so its cost, value and profit are all worked out in pounds, including the
effect of the pound/dollar rate moving while you hold it.
"""
from __future__ import annotations

from datetime import date

from app import store
from app.config import Costs, Limits


def to_pounds(amount: float, currency: str, fx: float) -> float:
    return amount / fx if currency == "USD" else amount


def cost_gbp(p: dict, fx_now: float) -> float:
    """What a position cost in pounds (older records without a rate use today's)."""
    return to_pounds(p["amount"], p["currency"], p.get("fx_open") or fx_now)


def value_gbp(p: dict, price: float | None, fx_now: float) -> float:
    return to_pounds(p["units"] * (price if price is not None else p["open_rate"]), p["currency"], fx_now)


def open_position(db, symbol: str, units: float, price: float, fx: float, stop: float | None = None,
                  target: float | None = None, pot: str = "active", currency: str = "USD",
                  opened: str | None = None, reason: str = "", setup: str | None = None,
                  sell_by: str | None = None) -> int:
    amount = units * price
    cur = db.execute("INSERT INTO positions (symbol, units, open_rate, amount, opened, stop_loss, take_profit, "
                     "reason, pot, currency, setup, sell_by, fx_open) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (symbol.upper(), units, price, amount, opened or date.today().isoformat(), stop, target,
                      reason, pot, currency, setup, sell_by, fx))
    store.change_cash(db, -to_pounds(amount, currency, fx))
    return cur.lastrowid


def close_position(db, position_id: int, price: float, fx: float, fees: float = 0.0,
                   closed: str | None = None, regime: str | None = None) -> dict:
    """`fees` are in pounds. The profit recorded is in pounds."""
    row = db.execute("SELECT * FROM positions WHERE id = ?", (position_id,)).fetchone()
    if row is None:
        raise ValueError("No such position")
    p = dict(row)
    cost = cost_gbp(p, fx)
    proceeds = to_pounds(p["units"] * price, p["currency"], fx) - fees
    profit = proceeds - cost
    db.execute("INSERT INTO my_trades (symbol, side, opened, closed, open_rate, close_rate, units, amount, "
               "net_profit, fees, stop_loss, take_profit, reason, pot, currency, setup, regime, fx_open) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (p["symbol"], p["side"], p["opened"], closed or date.today().isoformat(), p["open_rate"], price,
                p["units"], cost, profit, fees, p["stop_loss"], p["take_profit"], p["reason"], p["pot"],
                p["currency"], p["setup"], regime, p.get("fx_open") or fx))
    db.execute("DELETE FROM positions WHERE id = ?", (position_id,))
    store.change_cash(db, proceeds)
    return {"symbol": p["symbol"], "net_profit": profit}


def my_trades(db, pot: str | None = None) -> list[dict]:
    """Your recorded closed trades in pounds, shaped for the Pattern Agent and the expectancy tracker."""
    q, args = "SELECT * FROM my_trades", ()
    if pot:
        q, args = q + " WHERE pot = ?", (pot,)
    out = []
    for t in store.rows(db, q + " ORDER BY closed DESC, id DESC", args):
        t["return_pct"] = t["net_profit"] / t["amount"] * 100 if t["amount"] else None
        risk = None
        if t["stop_loss"] and t["units"] and t["open_rate"]:
            risk = to_pounds(t["units"] * (t["open_rate"] - t["stop_loss"]), t["currency"], t["fx_open"] or 1.0)
        t["r_multiple"] = t["net_profit"] / risk if risk and risk > 0 else None
        out.append(t)
    return out


def active_pot(db, last_price: dict[str, float], fx: float, limits: Limits, costs: Costs) -> dict:
    """The active (satellite) pot in pounds: what it started with, plus realised
    profit, plus the gain or loss on open active positions."""
    from app import settings
    start = settings.get(db, "active_start_gbp")
    if start is None:
        start = limits.active_pot * (1 - costs.deposit)
        settings.put(db, "active_start_gbp", start)
    realised = db.execute("SELECT COALESCE(SUM(net_profit), 0) FROM my_trades WHERE pot = 'active'").fetchone()[0]
    open_rows = store.rows(db, "SELECT * FROM positions WHERE pot = 'active'")
    cost = sum(cost_gbp(p, fx) for p in open_rows)
    value = sum(value_gbp(p, last_price.get(p["symbol"]), fx) for p in open_rows)
    return {"start": start, "realised": realised, "invested": value, "cash": start + realised - cost,
            "equity": start + realised + value - cost, "positions": open_rows, "fx": fx}


def account_value(db, last_price: dict[str, float], fx: float) -> dict:
    """Whole account in pounds: recorded cash plus every open position."""
    p = store.get_portfolio(db)
    by_pot = {"active": 0.0, "core": 0.0}
    for pos in p["positions"]:
        by_pot[pos["pot"]] = by_pot.get(pos["pot"], 0.0) + value_gbp(pos, last_price.get(pos["symbol"]), fx)
    invested = sum(by_pot.values())
    total = p["cash"] + invested
    return {"cash": p["cash"], "invested": invested, "total": total, "by_pot": by_pot,
            "cash_pct": p["cash"] / total * 100 if total else 0.0, "start": p["starting_balance"]}
