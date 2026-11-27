"""Position Review Agent: hold, trim, add or exit for each open position.

Input:  an open position, the Quant Agent's latest reading for its ticker,
        the size of the active pot, and any news filter warning.
Output: one action with the reasons. Runs weekly and after important news.

Rules are checked in this order; the first one that applies wins.
"""
from __future__ import annotations

from datetime import date

import pandas as pd

from app.config import Limits

MAX_HOLD_DAYS = 30


def review(position: dict, row: pd.Series | None, pot_value: float, limits: Limits,
           news_warning: str | None = None, days_held: int | None = None, room: bool = True,
           today: date | None = None, fx: float = 1.0) -> dict:
    """`pot_value` is in pounds; `fx` is dollars per pound."""
    sym = position["symbol"]
    if position.get("pot") == "core":
        return _out("hold", [f"{sym} is part of the long-term core. It is not traded on signals; "
                             "check once a year that the core is still near its target share."])
    if row is None or pd.isna(row.get("score")):
        return _out("hold", ["No price data for this ticker yet, so there is no basis for a change."])
    price, entry = float(row["close"]), position["open_rate"]
    gain = (price / entry - 1) * 100
    value = position["units"] * price / (fx if position.get("currency", "USD") == "USD" else 1.0)  # pounds
    share = value / pot_value if pot_value else 0
    stop, target = position.get("stop_loss"), position.get("take_profit")
    status = f"Price ${price:,.2f} against your entry ${entry:,.2f} ({gain:+.1f}%)."

    if stop and price <= stop:
        return _out("exit", [f"Price ${price:,.2f} is at or below your stop-loss ${stop:,.2f}.", status])
    if target and price >= target:
        return _out("exit", [f"Price ${price:,.2f} reached your take-profit ${target:,.2f}.", status])
    if row["trend_down"]:
        return _out("exit", ["The trend has turned down: price and the 50-day average are both below "
                             "the 200-day average.", status])
    sell_by = position.get("sell_by")
    if sell_by and (today or date.today()).isoformat() >= sell_by:
        return _out("exit", [f"It reached its sell-by date ({sell_by}). The strategy was tested selling after a fixed "
                             "number of trading days if neither the stop nor the target had been hit. Sell before the "
                             "US close.", status])
    if not sell_by and days_held is not None and days_held > MAX_HOLD_DAYS * 7 / 5:
        return _out("exit", [f"Held for {days_held} days, longer than the {MAX_HOLD_DAYS} trading days "
                             "these short-term trades were tested for.", status])
    if share > limits.max_position:
        cut = value - pot_value * limits.max_position
        return _out("trim", [f"The position is {share:.0%} of the active pot, above the "
                             f"{limits.max_position:.0%} limit. Sell about £{cut:,.0f}.", status])
    if news_warning:
        return _out("trim", [news_warning, "Consider selling half until the picture is clearer.", status])
    if not stop:
        return _out("hold", ["This position has no stop-loss. Set one: about 2.5 ATR below the price is "
                             f"${price - 2.5 * float(row['atr']):,.2f}.", status])
    setup = row["setup_breakout"] or row["setup_pullback"]
    if setup and row["score"] >= 60 and gain > 0 and room and share < limits.max_position * 0.75:
        return _out("add", ["A new buy setup appeared while the position is in profit and below its size limit.",
                            f"Any addition must keep the total under {limits.max_position:.0%} of the active pot.",
                            status])
    return _out("hold", [f"Uptrend intact (score {row['score']:.0f}/100); stop and target not reached.", status])


def _out(action: str, reasons: list[str]) -> dict:
    return {"action": action, "reasons": reasons}
