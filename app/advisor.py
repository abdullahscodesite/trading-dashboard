"""Ask the advisor: a rule-based assistant with two sections.

  * Short-term: today's ideas, candidates, when to sell, stop-losses, the
    market, upcoming events and how the strategy has done.
  * Long-term: where to leave money, for how long, whether to use a
    stop-loss, what crashes looked like, lump sum or monthly, costs.

It is not a language model. A question is matched to a topic by keywords,
and the answer is a template filled with the dashboard's real numbers.
Every answer is research, not a guarantee.
"""
from __future__ import annotations

import re
from functools import lru_cache

import numpy as np
import pandas as pd

from app.config import CORE_MIX, CORE_NAMES
from app.watchlist import WATCHLIST

Block = tuple  # ("p", text) | ("b", text) | ("ul", [text]) | ("table", [headers], [[cells]])

SHORT_SUGGESTIONS = ["Should I buy anything today?", "What are the best candidates right now?",
                     "When should I sell my positions?", "What stop-loss should I use?", "How risky is the market now?",
                     "What events are coming up?", "How long does a trade last?", "Has this strategy made money?",
                     "Is this day trading?", "Tell me about NVDA"]
LONG_SUGGESTIONS = ["Where should I leave my money long term?", "How long should I invest for?",
                    "Should I use a stop-loss on long-term funds?", "What happens in a crash?",
                    "Lump sum or monthly?", "How much could it grow?", "What does it cost?",
                    "How should I split my money?"]

SHORT_TOPICS = [
    ("daytrade", ["day trad", "intraday", "scalp"]),
    ("stop", ["stop", "take profit", "take-profit", "target", "protect"]),
    ("sell", ["sell", "exit", "close", "my position", "my trade", "holding", "i own", "i hold"]),
    ("today", ["today", "anything", "should i buy", "should i invest", "invest now", "buy now", "tomorrow"]),
    ("candidates", ["best", "candidate", "shortlist", "top", "opportunit", "which stock", "what to buy", "ideas", "options"]),
    ("market", ["market", "risky", "regime", "crash", "volatil", "s&p", "spy"]),
    ("events", ["event", "earnings", "fed", "calendar", "news", "cpi", "jobs"]),
    ("howlong", ["how long", "hold for", "duration", "days", "weeks"]),
    ("record", ["record", "backtest", "how good", "work", "perform", "win rate", "made money", "profit", "worth it"]),
]
LONG_TOPICS = [
    ("stop", ["stop", "protect", "sell if", "trailing"]),
    ("crash", ["crash", "fall", "drop", "drawdown", "lose", "loss", "worst", "bad year", "recession"]),
    ("monthly", ["monthly", "lump", "all at once", "drip", "regular", "every month"]),
    ("cost", ["cost", "fee", "charge", "expensive"]),
    ("split", ["split", "how much in", "percent", "%", "core", "active", "divide", "allocate"]),
    ("howlong", ["how long", "years", "time", "horizon", "when can", "duration"]),
    ("growth", ["grow", "return", "expect", "make", "how much", "earn", "worth"]),
    ("where", ["where", "which fund", "what fund", "put my money", "leave my money", "etf", "fund", "invest in", "what should i buy"]),
]


def topic(question: str, topics) -> str | None:
    q = f" {question.lower()} "
    best, score = None, 0
    for name, keys in topics:
        hits = sum(k in q for k in keys)
        if hits > score:
            best, score = name, hits
    return best


def find_ticker(question: str, known: set[str] | frozenset = frozenset()) -> str | None:
    tickers = set(WATCHLIST) | set(known)
    for word in re.findall(r"[A-Za-z][A-Za-z.\-]{0,6}", question):
        if word.upper() in tickers and (word.isupper() or len(word) > 2):
            return word.upper()
    low = question.lower()
    for sym, (name, _, keys) in WATCHLIST.items():
        if name.lower() in low or any(k in low for k in keys):
            return sym
    return None


def money(v: float, sign: str = "£", digits: int = 0) -> str:
    return f"{'-' if v < 0 else ''}{sign}{abs(v):,.{digits}f}"


def pct(v: float | None, digits: int = 1, sign: bool = False) -> str:
    return "n/a" if v is None else f"{v:{'+' if sign else ''}.{digits}f}%"


# --- short term ---------------------------------------------------------------
def answer_short(question: str, ctx: dict) -> list[Block]:
    ticker = find_ticker(question, set(ctx["signals"]))
    t = topic(question, SHORT_TOPICS)
    held = {p["symbol"]: p for p in ctx["positions"]}
    if ticker and t == "stop":
        return _stop_for(ticker, ctx)
    if ticker and (t == "sell" or ticker in held and t is None):
        return _sell(ctx, only=ticker)
    if ticker and t not in ("market", "events", "record", "daytrade"):
        return _ticker(ticker, ctx)
    handler = {"today": _today, "candidates": _candidates, "sell": _sell, "stop": _stop_general, "market": _market,
               "events": _events, "howlong": _howlong, "record": _record, "daytrade": _daytrade}.get(t)
    if handler:
        return handler(ctx)
    return [("p", "I didn't catch that. I can answer questions like these:"), ("ul", SHORT_SUGGESTIONS),
            ("p", "You can also name a ticker from the watchlist, for example “Tell me about AAPL”.")]


def _plan_lines(p: dict) -> list[str]:
    return [f"When: {p['buy_day']}, just after {p['open_time']} your time, only if the share price is between "
            f"${p['entry_low']:,.2f} and ${p['entry_high']:,.2f}. Skip it after {p['last_buy_time']}.",
            f"Amount: {money(p['amount'])} (about {p['units']:.2f} shares). Real shares, no leverage.",
            f"Stop-loss: {p['stop_pct']:.1f}% below the price you pay (about ${p['stop']:,.2f}); lose about {money(p['risk'])}.",
            f"Take-profit: {p['target_pct']:.1f}% above (about ${p['target']:,.2f}); gain about {money(p['reward'])}.",
            f"Sell by: {p['sell_day']} before {p['sell_deadline']} your time if neither is hit."]


def _today(ctx: dict) -> list[Block]:
    plans, run = ctx["plans"], ctx["run"]
    if not run:
        return [("p", "The daily analysis hasn't run yet, so there's no answer for today. Press “Run the analysis now” on the Today page.")]
    out: list[Block] = []
    block = ctx["block"]
    if block:
        out.append(("b", f"No. {block}"))
    elif plans:
        out.append(("b", f"Yes: {len(plans)} idea{'s' if len(plans) > 1 else ''} passed every check on the {run['day']} close."))
        for p in plans:
            out += [("p", f"{p['ticker']} ({p['name']}), {p['setup']}, {p['risk_level']} risk, score {p['score']:.0f}/100:"),
                    ("ul", _plan_lines(p))]
    else:
        out.append(("b", f"No. Nothing passed every check on the {run['day']} close."))
    if ctx["state"]:
        out.append(("p", ctx["state"]["description"]))
    if ctx["vetoes"]:
        out.append(("p", "Close calls that were blocked:"))
        out.append(("ul", [f"{v['ticker']}: {v['reason']}" for v in ctx["vetoes"][:4]]))
    out.append(("p", f"The next answer comes after {ctx['next_update']}."))
    return out


def _candidates(ctx: dict) -> list[Block]:
    rows = ctx["shortlist"][:6]
    if not rows:
        return [("p", "No candidates yet. The daily analysis needs to run first.")]
    table = [[r["ticker"], r["status"], f"{r['score']:.0f}", r["risk_level"],
              f"${r['entry_low']:,.2f} – ${r['entry_high']:,.2f}", f"${r['stop']:,.2f}", f"${r['target']:,.2f}"] for r in rows]
    return [("p", "The strongest names on the watchlist right now, best first. Only “Buy idea” rows passed every check; "
                  "the rest are in an uptrend but have no entry setup yet, or were blocked."),
            ("table", ["Ticker", "Status", "Score", "Risk", "Entry zone", "Stop-loss", "Take-profit"], table),
            ("p", "Ask “Tell me about” any of them for the reasons. Full details are on the Shortlist page.")]


def _sell(ctx: dict, only: str | None = None) -> list[Block]:
    pos = [p for p in ctx["positions"] if only is None or p["symbol"] == only]
    if not pos:
        return [("p", f"You don't hold {only}." if only else "You have no open positions, so there is nothing to sell."),
                ("p", "When you do, each one is sold when its stop-loss or take-profit is hit (eToro does it), or by hand on its sell-by date.")]
    lines = []
    for p in pos:
        plan = p["plan"]
        when = f"sell-by {plan['sell_day']} ({plan['days_left']} trading days left)" if plan.get("sell_day") else "no sell-by date"
        profit = f"profit {money(p['pnl'], digits=2)}" if p.get("pnl") is not None else "no price yet"
        lines.append(f"{p['symbol']}: {plan['today'].upper()}. {plan['today_text']} Stop {p['stop_loss'] or 'none'}, "
                     f"target {p['take_profit'] or 'none'}, {when}, {profit}.")
    return [("p", "Your open positions and what to do with each:"), ("ul", lines),
            ("p", "The rule: whichever comes first of the stop-loss, the take-profit, or the sell-by date. Don't sell early because a trade is "
                  "up or down a bit; the backtest only tested the full rule.")]


def _stop_general(ctx: dict) -> list[Block]:
    p = ctx["params"]
    risk = ctx["limits"].active_pot * ctx["limits"].risk_per_trade
    return [("b", f"Every short-term trade gets a stop-loss {p.stop_mult:g} ATR below the price you pay, and a take-profit "
                  f"{p.reward_to_risk:g} times that distance above."),
            ("p", "ATR is a share's typical daily move. A stop based on it is wider for jumpy shares and tighter for calm ones, "
                  "so normal day-to-day wobbles don't knock you out."),
            ("p", f"The amount you invest is then set so that hitting the stop costs about {money(risk)} "
                  f"({ctx['limits'].risk_per_trade * 100:.0f}% of the active pot)."),
            ("p", "Ask “What stop-loss for AAPL?” (or any watchlist ticker) for its exact level today.")]


def _stop_for(ticker: str, ctx: dict) -> list[Block]:
    sig = ctx["signals"].get(ticker)
    if not sig or not sig.get("atr"):
        return [("p", f"No price data for {ticker} yet.")]
    p = ctx["params"]
    price, atr = sig["close"], sig["atr"]
    stop, target = price - p.stop_mult * atr, price + p.stop_mult * p.reward_to_risk * atr
    return [("b", f"{ticker}: stop-loss about ${stop:,.2f} ({(stop / price - 1) * 100:.1f}%), take-profit about ${target:,.2f} "
                  f"(+{(target / price - 1) * 100:.1f}%), from the last close of ${price:,.2f}."),
            ("p", f"Its typical daily move (ATR) is ${atr:,.2f}, or {atr / price * 100:.1f}% of the price. The stop is {p.stop_mult:g} of those."),
            ("p", f"Today's signal for {ticker} is {sig['decision']}. A stop level on its own is not a reason to buy.")]


def _ticker(ticker: str, ctx: dict) -> list[Block]:
    sig = ctx["signals"].get(ticker)
    name = WATCHLIST[ticker][0] if ticker in WATCHLIST else ticker
    if not sig:
        return [("p", f"{ticker} ({name}) has no signal yet. Run the daily analysis.")]
    out: list[Block] = [("b", f"{ticker} ({name}): {sig['decision']}, score {sig['score']:.0f}/100" if sig["score"] is not None
                              else f"{ticker} ({name}): {sig['decision']}")]
    out.append(("ul", sig["reasons"][:6]))
    idea = next((p for p in ctx["plans"] if p["ticker"] == ticker), None)
    if idea:
        out += [("p", "It is one of today's buy ideas:"), ("ul", _plan_lines(idea))]
    veto = next((v for v in ctx["vetoes"] if v["ticker"] == ticker), None)
    if veto:
        out.append(("p", f"It had a setup but was blocked: {veto['reason']}"))
    ev = [e for e in ctx["events"] if e["ticker"] == ticker]
    if ev:
        out.append(("p", "Coming up: " + "; ".join(f"{e['title']} on {e['day']}" for e in ev)))
    headlines = ctx["news"](ticker)
    if headlines:
        out.append(("p", "Latest headlines:"))
        out.append(("ul", [f"{n['at'][:10]} [{n['importance']}] {n['headline']}" for n in headlines[:4]]))
    if ticker in {p["symbol"] for p in ctx["positions"]}:
        out += _sell(ctx, only=ticker)[1:2]
    return out


def _market(ctx: dict) -> list[Block]:
    s = ctx["state"]
    if not s:
        return [("p", "No market reading yet. Run the daily analysis.")]
    effect = {"calm": "Normal position sizes.", "choppy": "Position sizes are halved.",
              "stressed": "No new buys at all."}[s["regime_name"]]
    filt = "above" if s["market_ok"] else "below"
    return [("b", f"The market is {s['regime_name']}. {effect}"), ("p", s["description"]),
            ("p", f"The S&P 500 is {filt} its 200-day average ({s['spy']:,.2f} against {s['spy_sma200']:,.2f}). "
                  + ("New buys are allowed." if s["market_ok"] else "New buys are blocked until it climbs back above."))]


def _events(ctx: dict) -> list[Block]:
    ev = ctx["events"]
    if not ev:
        return [("p", "Nothing on the calendar for the next two weeks.")]
    return [("p", "Scheduled events in the next two weeks. No new buy is suggested for a company within 2 trading days of its "
                  "earnings, or the day before a Fed decision or major US data."),
            ("ul", [f"{e['day']}: {e['title']}" for e in ev[:12]])]


def _howlong(ctx: dict) -> list[Block]:
    p = ctx["params"]
    honest = ctx["honest"]
    typical = f" In the backtest the average trade lasted {honest['avg_hold_days']:.0f} trading days." if honest else ""
    return [("b", f"Days to a few weeks: at most {p.max_hold} trading days (about {p.max_hold * 7 // 5} calendar days)."),
            ("p", "A trade ends at the stop-loss, at the take-profit, or on its sell-by date, whichever comes first." + typical)]


def _record(ctx: dict) -> list[Block]:
    h, d = ctx["honest"], ctx["honest_dollar"]
    if not h:
        return [("p", "Run the backtest first.")]
    out = [("b", f"Not in pounds. In the backtest (2017 to 2025, stocks chosen without hindsight), trading from a pound balance "
                 f"the active pot returned {pct(h['annual'] * 100, sign=True)} a year with a worst drop of {pct(h['drawdown'] * 100)}."),
           ("ul", [f"{h['trades']} trades, {h['win_rate']:.0f}% won.",
                   f"Average trade after costs: {pct(h['expectancy_pct'], 2, True)}.",
                   "The 0.75% pound/dollar fee on every buy and sale is what turns it into a loss."])]
    if d:
        out.append(("p", f"Held in dollars instead, the same rules made {pct(d * 100, sign=True)} a year: positive, but still less "
                         "than simply holding index funds."))
    out.append(("p", "Treat short-term ideas as practice on the demo account, not as a way to make money. See the Backtest report."))
    return out


def _daytrade(ctx: dict) -> list[Block]:
    return [("b", "No. This system does not day trade."),
            ("p", "Day trading means buying and selling within the same day. These trades hold for days to a few weeks, "
                  "because short-term moves are mostly noise and every round trip costs money."),
            ("p", "Trading US shares from a pound balance costs about 1.7% per round trip (the 0.75% conversion fee each way plus "
                  "the spread). A day trader would pay that on every trade, which is far more than a typical day's move. "
                  "It is not something this dashboard can recommend.")]


# --- long term ----------------------------------------------------------------
def mix_series(prices: dict[str, pd.DataFrame]) -> pd.Series:
    """Value of £1 split 50/50 between the core funds on the first day, then left alone."""
    closes = pd.concat([prices[t]["Close"].rename(t) for t in CORE_MIX], axis=1).ffill().dropna()
    norm = closes / closes.iloc[0]
    return pd.Series(norm.to_numpy() @ np.array(list(CORE_MIX.values())), index=closes.index)


@lru_cache(maxsize=4)
def long_term_stats(key: str, closes: tuple) -> dict:
    """Cached by the last price date; `closes` is (dates, values) of the mix."""
    s = pd.Series(closes[1], index=pd.DatetimeIndex(closes[0]))
    years = (s.index[-1] - s.index[0]).days / 365.25
    out = {"start": s.index[0].date().isoformat(), "end": s.index[-1].date().isoformat(), "years": years,
           "annual": (s.iloc[-1] / s.iloc[0]) ** (1 / years) - 1, "periods": [], "drawdowns": [], "stops": []}
    for y in (1, 3, 5, 10):
        n = 252 * y
        if len(s) <= n + 60:
            continue
        r = (s.shift(-n) / s - 1).dropna()
        ann = (1 + r) ** (1 / y) - 1
        out["periods"].append({"years": y, "chance_of_loss": float((r < 0).mean() * 100), "median_annual": float(ann.median() * 100),
                               "worst_total": float(r.min() * 100), "best_total": float(r.max() * 100), "windows": len(r)})
    # the three deepest falls, and how long each took to recover
    peak = s.cummax()
    dd = s / peak - 1
    episodes, i = [], 0
    vals, dates = s.to_numpy(), s.index
    while i < len(s):
        if dd.iloc[i] < 0:
            start = i - 1
            j = i
            while j < len(s) and vals[j] < peak.iloc[start]:
                j += 1
            seg = dd.iloc[start:j]
            trough = seg.idxmin()
            episodes.append({"depth": float(seg.min() * 100), "peak": dates[start].date().isoformat(),
                             "trough": trough.date().isoformat(),
                             "recovered": dates[j].date().isoformat() if j < len(s) else None,
                             "months": round((dates[j] - dates[start]).days / 30.4) if j < len(s) else None})
            i = j
        i += 1
    out["drawdowns"] = sorted(episodes, key=lambda e: e["depth"])[:3]
    # trailing stop-losses on the core mix, buying back when it closes above its 200-day average
    sma = s.rolling(200).mean().to_numpy()
    hold_dd = float(dd.min() * 100)
    for stop in (0.10, 0.15, 0.20, 0.25):
        value, units, top, sells, curve = 1.0, 1.0 / vals[0] * (1 - 0.001), vals[0], 0, []
        cash = 0.0
        for k in range(len(vals)):
            if units:
                top = max(top, vals[k])
                if vals[k] / top - 1 <= -stop:
                    cash, units, sells = units * vals[k] * (1 - 0.001), 0.0, sells + 1
            elif not np.isnan(sma[k]) and vals[k] > sma[k]:
                units, cash, top = cash * (1 - 0.001) / vals[k], 0.0, vals[k]
            value = units * vals[k] if units else cash
            curve.append(value)
        c = np.array(curve)
        out["stops"].append({"stop": int(stop * 100), "final": float(c[-1]), "sells": sells,
                             "drawdown": float((c / np.maximum.accumulate(c) - 1).min() * 100)})
    out["hold_final"] = float(vals[-1] / vals[0])
    out["hold_drawdown"] = hold_dd
    # lump sum against 12 monthly buys, for every possible starting month, judged 3 years later
    month_starts = [k for k in range(1, len(s)) if dates[k].month != dates[k - 1].month]
    wins, diffs = 0, []
    for idx, k in enumerate(month_starts):
        buys = month_starts[idx:idx + 12]
        end = k + 756
        if len(buys) < 12 or end >= len(s):
            break
        lump = vals[end] / vals[k]
        drip = sum(vals[end] / vals[b] for b in buys) / 12
        wins += lump > drip
        diffs.append((lump - drip) * 100)
    out["lump"] = {"cases": len(diffs), "lump_wins": wins, "median_gap": float(np.median(diffs)) if diffs else None,
                   "worst_gap": float(min(diffs)) if diffs else None}
    return out


def _lt(ctx: dict) -> dict | None:
    prices = ctx["prices"]
    if not all(t in prices for t in CORE_MIX):
        return None
    s = mix_series(prices)
    return long_term_stats(s.index[-1].isoformat(), (tuple(s.index.astype(str)), tuple(s.to_numpy())))


def answer_long(question: str, ctx: dict) -> list[Block]:
    t = topic(question, LONG_TOPICS)
    stats = _lt(ctx)
    if stats is None and t not in ("cost", "split", None):
        return [("p", "No price history for the core funds yet. Run the daily analysis first.")]
    handler = {"where": _where, "howlong": _lt_howlong, "stop": _lt_stop, "crash": _lt_crash, "monthly": _lt_monthly,
               "growth": _lt_growth, "cost": _lt_cost, "split": _lt_split}.get(t)
    if handler:
        return handler(ctx, stats)
    return [("p", "I didn't catch that. I can answer questions like these:"), ("ul", LONG_SUGGESTIONS)]


def _funds() -> str:
    return " and ".join(f"{int(w * 100)}% {CORE_NAMES[t]}" for t, w in CORE_MIX.items())


def _where(ctx: dict, s: dict | None) -> list[Block]:
    L = ctx["limits"]
    out = [("b", f"In low-cost index funds, left alone for years: {_funds()}."),
           ("ul", ["VUSA holds the 500 largest US companies. VWRL holds about 4,000 companies across the world, including the UK, "
                   "Europe, Japan and emerging markets, so you are not betting on one country.",
                   "Both are listed in London and priced in pounds, so there is no pound/dollar conversion fee when you buy them. "
                   "They are real shares, not CFDs.",
                   f"With your settings that is {money(L.core_pot)} ({L.core_pct * 100:.0f}% of {money(L.pot)}). "
                   f"The other {money(L.active_pot)} is the active pot.",
                   "Keep money you may need within the next few years (an emergency fund, a planned purchase) in cash, "
                   "not in funds."])]
    if s:
        out.append(("p", f"From {s['start'][:4]} to {s['end'][:4]} this 50/50 mix grew about {s['annual'] * 100:.1f}% a year in pounds. "
                         "That period was unusually good for US shares; future returns are likely to be lower."))
    out.append(("p", "Ask “How long should I invest for?” or “What happens in a crash?” to see the risks."))
    return out


def _lt_howlong(ctx: dict, s: dict) -> list[Block]:
    rows = [[f"{p['years']} year{'s' if p['years'] > 1 else ''}", pct(p["chance_of_loss"], 0), pct(p["median_annual"], 1, True),
             pct(p["worst_total"], 0, True), str(p["windows"])] for p in s["periods"]]
    return [("b", "At least 5 years, ideally 10 or more. The longer you hold, the less likely you are to end with a loss."),
            ("table", ["Held for", "Ended with a loss", "Typical yearly return", "Worst total result", "Start days tested"], rows),
            ("p", f"Based on every possible start day from {s['start']} to {s['end']}. The windows overlap and this is only "
                  f"{s['years']:.0f} years of history, so treat the longer periods as rough. Over longer histories (back to the 1900s), "
                  "world shares have still had 10-year periods that lost money."),
            ("p", "Money you need within 5 years should not be in these funds.")]


def _lt_stop(ctx: dict, s: dict) -> list[Block]:
    rows = [[f"{x['stop']}% below the high", f"£{x['final'] * 1000:,.0f}", pct(x["drawdown"], 0), str(x["sells"])] for x in s["stops"]]
    rows.insert(0, ["No stop-loss (just hold)", f"£{s['hold_final'] * 1000:,.0f}", pct(s["hold_drawdown"], 0), "0"])
    best = max(s["stops"], key=lambda x: x["final"])
    beat = best["final"] > s["hold_final"]
    return [("b", "No tight stop-loss on long-term index funds. Hold through the falls and only sell when you need the money."),
            ("p", f"Test: £1,000 in the 50/50 mix from {s['start'][:4]}, with a trailing stop-loss that sells after a fall from the "
                  "high and buys back once the price is above its 200-day average again (0.1% cost each way)."),
            ("table", ["Rule", "£1,000 became", "Worst drop", "Times sold"], rows),
            ("p", ("A stop did a little better here, but only through luck around one or two crashes; it still means selling near "
                   "the bottom and buying back higher." if beat else
                   "Every stop-loss ended with less money than simply holding: it sells after the fall and buys back after the recovery.")
                  + " A stop makes sense for the short-term trades, not for the core."),
            ("p", "Instead: decide now that you won't sell in a crash, keep cash for emergencies elsewhere, and check once a year "
                  "that the two funds are still roughly 50/50.")]


def _lt_crash(ctx: dict, s: dict) -> list[Block]:
    rows = [[e["peak"], e["trough"], pct(e["depth"], 0), (f"{e['months']} months" if e["months"] is not None else "not yet")]
            for e in s["drawdowns"]]
    core = ctx["limits"].core_pot
    worst = s["drawdowns"][0]["depth"] if s["drawdowns"] else -30
    return [("b", f"Expect falls of 20–35% every few years. The worst here was {pct(worst, 0)}."),
            ("table", ["High on", "Low on", "Fall", "Back to the high after"], rows),
            ("p", f"On your core of {money(core)}, a {abs(worst):.0f}% fall would show as about {money(core * worst / 100)} on paper. "
                  "Every fall above was recovered, but it can take years: world shares took over a decade to recover after 2000."),
            ("p", "The usual mistake is selling during the fall. If you keep investing monthly, a crash means buying more cheaply.")]


def _lt_monthly(ctx: dict, s: dict) -> list[Block]:
    l = s["lump"]
    if not l["cases"]:
        return [("p", "Not enough history to compare.")]
    share = l["lump_wins"] / l["cases"] * 100
    monthly = ctx["limits"].core_pot / 12
    return [("b", f"Lump sum usually wins, but monthly feels safer. Here lump sum beat 12 monthly buys in {share:.0f}% of "
                  f"{l['cases']} starting months, judged 3 years later."),
            ("p", f"The typical gap was {pct(l['median_gap'], 1, True)} of the money in favour of the lump sum; in the worst case for "
                  f"the lump sum it was {pct(l['worst_gap'], 1, True)}. Markets rise more often than they fall, so money invested sooner "
                  "usually has more time to grow."),
            ("p", f"For your core that would be {money(ctx['limits'].core_pot)} at once, or about {money(monthly)} a month for 12 months. "
                  "If a fall straight after investing would make you sell, monthly is the better choice for you.")]


def _lt_growth(ctx: dict, s: dict) -> list[Block]:
    core = ctx["limits"].core_pot
    rows = [[f"{r:.0f}% a year", money(core * (1 + r / 100) ** 10), money(core * (1 + r / 100) ** 20)] for r in (3, 5, 7)]
    return [("b", f"Nobody knows. Past: about {s['annual'] * 100:.1f}% a year from {s['start'][:4]} to {s['end'][:4]}, an unusually strong period."),
            ("p", f"Possible outcomes for your core of {money(core)}, before inflation and tax:"),
            ("table", ["If it grows", "After 10 years", "After 20 years"], rows),
            ("p", "Long-run world shares have averaged roughly 5% a year above inflation, with big swings. Plan with the lower rows.")]


def _lt_cost(ctx: dict, s: dict | None) -> list[Block]:
    core = ctx["limits"].core_pot
    yearly = core * 0.5 * 0.0007 + core * 0.5 * 0.0019
    return [("b", f"About {money(yearly)} a year in fund charges on your core, plus a small spread when you buy."),
            ("ul", ["VUSA charges 0.07% a year and VWRL 0.19% a year. These come out of the fund price automatically.",
                    "Both trade in pounds in London, so there is no 0.75% currency conversion fee.",
                    "eToro charges no commission on shares, but you pay the spread (the gap between buy and sell prices) each time.",
                    "Buy and hold: every sale and re-buy adds cost. Check eToro's own fee page for the current figures."])]


def _lt_split(ctx: dict, s: dict | None) -> list[Block]:
    L = ctx["limits"]
    return [("b", f"Your settings: {L.core_pct * 100:.0f}% long-term core ({money(L.core_pot)}) and "
                  f"{(1 - L.core_pct) * 100:.0f}% active pot ({money(L.active_pot)})."),
            ("ul", [f"Core: {_funds()}.",
                    "Active pot: short-term trade ideas. In the backtest, trading in pounds, it lost money, so keeping it small "
                    "(or at 0%) is the cautious choice.",
                    "Emergency money: keep it outside both, in cash."]),
            ("p", "You can change the split on the Settings page (Core share).")]
