"""Turns an idea or an open position into plain instructions: when to buy,
what to set on eToro, and exactly when to sell.

These follow the rules the backtest tested: buy at the next US open, a
stop-loss and take-profit set as distances from the price you pay, and a
sell-by date a fixed number of trading days later.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")

# New York Stock Exchange full-day closures, written from the exchange's
# published schedule as remembered. Check them each December and add the next year.
US_HOLIDAYS = {
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
    "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05",
    "2027-09-06", "2027-11-25", "2027-12-24",
}


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in US_HOLIDAYS


def next_trading_day(d: date) -> date:
    d += timedelta(days=1)
    while not is_trading_day(d):
        d += timedelta(days=1)
    return d


def add_trading_days(d: date, n: int) -> date:
    for _ in range(n):
        d = next_trading_day(d)
    return d


def trading_days_left(today: date, sell_by: date) -> int:
    n, d = 0, today
    while d < sell_by:
        d = next_trading_day(d)
        n += 1
    return n


def local_time(d: date, hour: int, minute: int) -> str:
    """A New York time on day `d`, shown in this computer's own time zone."""
    return datetime.combine(d, time(hour, minute), NY).astimezone().strftime("%H:%M")


def day_name(d: date) -> str:
    return d.strftime("%A %d %B").replace(" 0", " ")


def dates_for_idea(signal_day: str, max_hold: int) -> tuple[str, str]:
    """(buy on, sell by): the next trading day, and `max_hold` trading days after it."""
    buy_on = next_trading_day(date.fromisoformat(signal_day))
    return buy_on.isoformat(), add_trading_days(buy_on, max_hold).isoformat()


def buy_plan(idea: dict) -> dict:
    buy_on, sell_by = date.fromisoformat(idea["buy_on"]), date.fromisoformat(idea["sell_by"])
    reward = idea["risk"] * idea["target_dist"] / idea["stop_dist"]
    return {
        **idea,
        "stop_pct": idea["stop_dist"] / idea["ref_price"] * 100, "target_pct": idea["target_dist"] / idea["ref_price"] * 100,
        "buy_day": day_name(buy_on), "open_time": local_time(buy_on, 9, 30), "last_buy_time": local_time(buy_on, 10, 0),
        "sell_day": day_name(sell_by), "close_time": local_time(sell_by, 16, 0),
        "sell_deadline": local_time(sell_by, 15, 45), "reward": reward,
    }


def sell_plan(position: dict, price: float | None, today: date | None = None) -> dict:
    """What to do with an open position today, and the rules that will close it."""
    today = today or date.today()
    out = {"sell_by": position.get("sell_by"), "days_left": None, "sell_day": None, "deadline": None,
           "today": "hold", "today_text": "Hold. The stop-loss and take-profit on eToro will close it automatically if reached."}
    if position.get("pot") == "core":
        out["today_text"] = "Hold. Core holdings are long-term and are not sold on signals."
        return out
    stop, target = position.get("stop_loss"), position.get("take_profit")
    if not stop:
        out.update(today="fix", today_text="Set a stop-loss on eToro today. This position has none.")
    if position.get("sell_by"):
        sell_by = date.fromisoformat(position["sell_by"])
        out.update(days_left=trading_days_left(today, sell_by), sell_day=day_name(sell_by),
                   deadline=local_time(sell_by, 15, 45))
        if today >= sell_by:
            out.update(today="sell", today_text=f"Sell today before {local_time(today, 15, 45)} your time "
                                                "(the US market closes 15 minutes later). It has reached its sell-by date.")
    if price is not None and stop and price <= stop:
        out.update(today="sell", today_text=f"The price (${price:,.2f}) is at or below the stop-loss. If eToro has not "
                                            "already closed it, sell it now.")
    elif price is not None and target and price >= target:
        out.update(today="sell", today_text=f"The price (${price:,.2f}) reached the take-profit. If eToro has not "
                                            "already closed it, sell it now.")
    return out
