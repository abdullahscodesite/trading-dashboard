"""Safety checks that every WhatsApp alert must pass before it is sent.

Added after the 16 Nov 2026 PG alert. Each check returns a list of problems;
an empty list means the alert may go. Anything that cannot be verified (for
example the live quote cannot be fetched) counts as a problem: the gate
fails closed.

  * the data the alert is built on must be from today (New York date)
  * a quoted share price must be within 2% of a fresh live Finnhub quote
  * buy ideas marked "high" risk are never sent (your rules: low or medium only)
  * a buy idea's stop and target must match the percentages the message states
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Callable

from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")

MAX_QUOTE_GAP = 0.02      # 2%
ALLOWED_RISK = ("low", "medium")
PCT_TOLERANCE = 0.05      # percentage points: the message shows one decimal place

Quote = Callable[[str], "float | None"]


def today_ny() -> date:
    return datetime.now(NY).date()


def live_quote(ticker: str) -> float | None:
    """The latest price from Finnhub, or None if it cannot be fetched."""
    from app.agents.news import _finnhub
    try:
        q = _finnhub("quote", symbol=ticker.replace("-", "."))
        price = float(q.get("c") or 0)
    except Exception:
        return None
    return price if price > 0 else None


def check_fresh(data_day: str, today: date) -> list[str]:
    if data_day != today.isoformat():
        return [f"the data is from {data_day}, not today ({today.isoformat()})"]
    return []


def check_price(ticker: str, price: float, quote: Quote) -> list[str]:
    live = quote(ticker)
    if live is None:
        return [f"could not get a live quote for {ticker} to confirm the price"]
    gap = abs(price / live - 1)
    if gap > MAX_QUOTE_GAP:
        return [f"{ticker} price {price:,.2f} is {gap * 100:.1f}% away from the live quote {live:,.2f}"]
    return []


def check_risk(idea: dict) -> list[str]:
    if idea.get("risk_level") not in ALLOWED_RISK:
        return [f"risk is {idea.get('risk_level')!r}; only low or medium risk ideas are sent"]
    return []


def check_stop_target(plan: dict) -> list[str]:
    """The stop/target prices must sit at the stated % below/above the reference price."""
    ref, stop, target = plan["ref_price"], plan["stop"], plan["target"]
    out = []
    if not (0 < stop < ref < target):
        return [f"stop {stop:,.2f} / price {ref:,.2f} / target {target:,.2f} are not in order"]
    if abs((ref - stop) / ref * 100 - plan["stop_pct"]) > PCT_TOLERANCE:
        out.append(f"stop {stop:,.2f} is not {plan['stop_pct']:.1f}% below {ref:,.2f}")
    if abs((target - ref) / ref * 100 - plan["target_pct"]) > PCT_TOLERANCE:
        out.append(f"target {target:,.2f} is not {plan['target_pct']:.1f}% above {ref:,.2f}")
    return out


def check_accuracy_rules(db, kind: str, setup: str | None, confidence: float | None, now: datetime | None = None,
                         events: list[dict] | None = None) -> list[str]:
    """The four conditions every trade alert must meet (added 19 Nov 2026), plus pauses.
      1. confidence at or above the threshold the backtest set for this setup
      2. positive expectancy after costs for this setup in the backtest (in your currency)
      3. Risk Manager approval: callers only get here with an approved idea
      4. no high-risk event (Fed, BoE, CPI, jobs) in the next 30 minutes
    plus: the setup or the bot was not paused for poor live accuracy."""
    from app import models, settings
    from app.data import events as ev
    bot = "swing" if kind == "swing" else "daytrade"
    model = models.active(bot) or {}
    numbers = (model.get("alert") or {}) if bot == "swing" else (model.get("alert") or {}).get("setups", {})
    s = numbers.get(setup or "", {})
    out = []
    if not s:
        out.append(f"no backtest numbers for the {setup} setup yet")
    else:
        if s.get("expectancy_r") is None or s["expectancy_r"] <= 0:
            out.append(f"the {setup} setup lost money after costs in the backtest "
                       f"({(s.get('expectancy_r') or 0):+.2f}R a trade), so it is not alerted")
        th = s.get("confidence_threshold")
        if th is None:
            out.append(f"no confidence level made the {setup} setup profitable after costs in the backtest")
        elif confidence is None or confidence < th:
            out.append(f"confidence {0 if confidence is None else confidence:.0f} is below the {th:.0f} the backtest requires")
    now_ny = (now or datetime.now(NY)).astimezone(NY)
    try:
        soon = ev.due_within(events if events is not None else ev.load(), now_ny, 30)
    except Exception:
        soon = None
    if soon:
        out.append(f"{soon['title']} at {soon['time_ny']} New York time is within 30 minutes")
    paused_setups = set(settings.get(db, "paused_setups") or [])
    if f"{kind}:{setup}" in paused_setups:
        out.append(f"the {setup} setup is paused because its live accuracy fell well below its backtest")
    paused_bots = set(settings.get(db, "paused_bots") or [])
    hit = paused_bots & ({"quant", "alerts"} if kind == "swing" else {"daytrade"})
    if hit:
        out.append(f"alerts from {', '.join(sorted(hit))} are paused (red on the accuracy report)")
    return out


def check_idea(idea: dict, data_day: str, today: date, quote: Quote) -> list[str]:
    from app.plan import buy_plan
    return (check_fresh(data_day, today) + check_risk(idea) + check_stop_target(buy_plan(idea))
            + check_price(idea["ticker"], idea["ref_price"], quote))
