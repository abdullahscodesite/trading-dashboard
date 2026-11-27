"""Plain summaries of the imported portfolio and trade history.

Live prices arrive with the price-data module; until then the position
summary is at cost (what was paid), so it shows no unrealized P&L.
"""
from __future__ import annotations

from collections import defaultdict


def summarise_positions(positions: list[dict], cash: float | None) -> dict:
    holdings: dict[str, dict] = defaultdict(lambda: {"amount": 0.0, "units": 0.0, "positions": 0, "name": ""})
    for p in positions:
        h = holdings[p["symbol"]]
        h["amount"] += p["amount"]
        h["units"] += p["units"] or 0
        h["positions"] += 1
        h["name"] = p["name"]
    invested = sum(p["amount"] for p in positions)
    total = invested + cash if cash is not None else None
    rows = sorted(({"symbol": s, **h,
                    "avg_price": h["amount"] / h["units"] if h["units"] else None,
                    "pct_of_account": h["amount"] / total * 100 if total else None}
                   for s, h in holdings.items()), key=lambda h: -h["amount"])
    return {
        "cash": cash, "invested_at_cost": invested, "account_at_cost": total,
        "cash_pct": cash / total * 100 if total else None,
        "invested_pct": invested / total * 100 if total else None,
        "open_positions": len(positions),
        "leveraged_positions": sum(1 for p in positions if p["leverage"] > 1),
        "short_positions": sum(1 for p in positions if p["side"] == "SELL"),
        "positions_without_stop": sum(1 for p in positions if not p["stop_loss"]),
        "over_10pct": [r["symbol"] for r in rows if (r["pct_of_account"] or 0) > 10],
        "holdings": rows,
    }


def summarise_trades(trades: list[dict]) -> dict:
    wins = [t["net_profit"] for t in trades if t["net_profit"] > 0]
    losses = [t["net_profit"] for t in trades if t["net_profit"] < 0]
    by: dict[str, dict] = defaultdict(lambda: {"trades": 0, "wins": 0, "net": 0.0})
    for t in trades:
        b = by[t["symbol"]]
        b["trades"] += 1
        b["wins"] += t["net_profit"] > 0
        b["net"] += t["net_profit"]
    return {
        "count": len(trades),
        "first_close": min((t["closed"] for t in trades if t["closed"]), default=None),
        "last_close": max((t["closed"] for t in trades if t["closed"]), default=None),
        "net_profit": sum(t["net_profit"] for t in trades),
        "fees": sum(t["fees"] for t in trades),
        "win_rate": len(wins) / len(trades) * 100 if trades else None,
        "avg_win": sum(wins) / len(wins) if wins else None,
        "avg_loss": sum(losses) / len(losses) if losses else None,
        "profit_factor": sum(wins) / -sum(losses) if losses else None,
        "leveraged": sum(1 for t in trades if t["leverage"] > 1),
        "by_symbol": sorted(({"symbol": s, **b} for s, b in by.items()), key=lambda b: -b["trades"]),
    }
