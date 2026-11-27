"""Coordinator Agent: turns the other agents' findings into buy ideas.

Each day, after the US market closes:
  1. Market Regime Agent labels the market; the market filter checks the
     S&P 500 against its 200-day average.
  2. Quant Agent scores every ticker: INVEST, WAIT or AVOID.
  3. For each INVEST: the News Agent may block it (earnings, Fed day, bad
     news), then the Risk Manager sizes it or vetoes it.
  4. What survives becomes an idea: an exact order for you to place by hand,
     with a plain-English reason. Nothing is sent to any broker.

All wording comes from templates filled with the real numbers.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

import pandas as pd

from app import alert_gate, alerts, models, plan, settings, store
from app.agents import history, macro, news, quant, regime as regime_agent, review as review_agent
from app.agents.risk import check_ticket, size_position, stop_and_target
from app.backtest.engine import Params
from app.config import DATA_DIR, FX_TICKER, Limits
from app.portfolio import ledger
from app.watchlist import WATCHLIST

DEFAULT_PARAMS = Params(stop_mult=2.5, reward_to_risk=3.0, max_hold=30, setups="both")


def live_params() -> Params:
    """The active swing model version (see app/models.py); before the first
    version exists, the settings the walk-forward test chose for its most
    recent window."""
    v = models.active("swing")
    if v:
        return Params(**v["params"])
    try:
        report = json.loads((DATA_DIR / "backtest" / "report_tuning.json").read_text())
        w = report["versions"]["hand_picked"]["walk_forward_choices"][-1]
        return Params(w["stop_mult"], w["reward_to_risk"], w["max_hold"], w["setups"])
    except (OSError, KeyError, IndexError, ValueError):
        return DEFAULT_PARAMS


def name_of(ticker: str) -> str:
    return WATCHLIST[ticker][0] if ticker in WATCHLIST else ticker


def risk_level(atr_pct: float, regime_code: int) -> str:
    level = 0 if atr_pct < 0.015 else 1 if atr_pct < 0.03 else 2
    return ["low", "medium", "high"][min(level + (regime_code == regime_agent.CHOPPY), 2)]


def build_idea(ticker: str, row: pd.Series, decision: dict, params: Params, pot: dict, regime_code: int,
               limits: Limits, day_loss_pct: float = 0.0, day: str | None = None,
               fx: float = 1.0) -> tuple[dict | None, str | None]:
    """One sized order, or the Risk Manager's veto reason. The pot, the amount and the
    risk are in pounds; share prices are in dollars. `fx` is dollars per pound."""
    ref, atr = float(row["close"]), float(row["atr"])
    stop, target = stop_and_target(ref, atr, params.stop_mult, params.reward_to_risk)
    amount, veto = size_position(pot["equity"], pot["cash"], pot["invested"], ref, stop, regime_code, limits)
    if veto:
        return None, veto
    rr = limits.min_reward_to_risk
    entry_low = ref - 0.5 * atr
    entry_high = min(ref + 0.5 * atr, (target + rr * stop) / (1 + rr))  # highest price that still gives 1:2
    veto = check_ticket(entry_high, stop, target, 1.0, limits, day_loss_pct)
    if veto:
        return None, veto
    units = amount * fx / ref
    risk = amount * (ref - stop) / ref
    setup = decision["setup"]
    why = ("broke above its 55-day high on volume {:.1f}x normal".format(row["vol_ratio"]) if setup == "breakout"
           else "pulled back inside an uptrend (RSI dipped below 45) and closed above yesterday's high")
    reason = (
        f"{name_of(ticker)} {why}. It scores {decision['score']:.0f}/100: the price (${ref:,.2f}) is above its "
        f"200-day average (${row['sma200']:,.2f}), RSI is {row['rsi']:.0f}, and a typical day's move is "
        f"{row['atr_pct'] * 100:.1f}%. The market is {regime_agent.NAMES[regime_code]} and the S&P 500 is above its "
        f"200-day average. The stop sits {params.stop_mult:g} ATR (${ref - stop:,.2f}) below the price and the "
        f"target {params.reward_to_risk:g} times that distance above it. The amount is set so a stop-out costs "
        f"about £{risk:,.0f}, which is {risk / pot['equity'] * 100:.1f}% of the active pot."
    )
    dont = (f"it opens above ${entry_high:,.2f} or below ${entry_low:,.2f}; an earnings date appears within "
            f"{limits.earnings_skip_days} days; or the S&P 500 closes below its 200-day average")
    return {"ticker": ticker, "setup": setup, "ref_price": ref, "entry_low": entry_low, "entry_high": entry_high,
            "stop": stop, "target": target, "amount": amount, "units": units, "risk": risk,
            "score": decision["score"], "risk_level": risk_level(float(row["atr_pct"]), regime_code),
            "reason": reason, "dont": dont, "stop_dist": ref - stop, "target_dist": target - ref,
            "max_hold": params.max_hold,
            **dict(zip(("buy_on", "sell_by"), plan.dates_for_idea(day or date.today().isoformat(), params.max_hold)))}, None


def market_state(prices: dict[str, pd.DataFrame]) -> dict:
    reg = regime_agent.classify(prices["SPY"]).iloc[-1]
    close = float(prices["SPY"]["Close"].iloc[-1])
    ok = bool(close > reg["sma200"]) if not pd.isna(reg["sma200"]) else False
    return {"day": prices["SPY"].index[-1].date().isoformat(), "regime": int(reg["regime"]),
            "regime_name": regime_agent.NAMES[int(reg["regime"])], "market_ok": ok, "spy": close,
            "spy_sma200": None if pd.isna(reg["sma200"]) else float(reg["sma200"]),
            "description": regime_agent.describe(reg)}


def macro_state(day: str, loader=None) -> dict:
    """Monetary policy lines for the dashboard and the macro block on new swing buys."""
    from app.data import fred
    try:
        f = macro.features((loader or fred.load_all)(), pd.DatetimeIndex([pd.Timestamp(day)]))
    except Exception as e:  # FRED down: say so, and do not block on unknown data
        return {"macro": [f"Monetary policy data unavailable ({type(e).__name__})."], "macro_block": None}
    row = f.iloc[-1]
    return {"macro": macro.describe(row), "macro_block": macro.blocking_reason(row),
            "macro_values": {k: (None if pd.isna(v) else float(v)) for k, v in row.items()}}


def log_alert(db, kind: str, bot: str, idea: dict, day: str, sent: bool, held_back: str | None,
              max_hold: int | None) -> int:
    cur = db.execute(
        "INSERT INTO alert_log (at, day, kind, bot, ticker, side, setup, price, entry, stop, target, amount_gbp, "
        "pct_of_pot, confidence, backtest_win_rate, reasons, cancel_if, sent, held_back, max_hold) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (store.now(), day, kind, bot, idea["ticker"], "BUY", idea.get("setup"), idea.get("ref_price") or idea.get("price"),
         idea.get("entry") or idea.get("ref_price"), idea["stop"], idea["target"], idea.get("amount") or idea.get("amount_gbp"),
         idea.get("pct_of_pot"), idea.get("confidence"), idea.get("backtest_win_rate"), idea.get("reason") or idea.get("reasons"),
         idea.get("dont") or idea.get("cancel_if"), int(sent), held_back, max_hold))
    db.commit()
    return cur.lastrowid


def last_prices(prices: dict[str, pd.DataFrame]) -> dict[str, float]:
    return {t: float(df["Close"].iloc[-1]) for t, df in prices.items() if len(df)}


def run_daily(db, prices: dict[str, pd.DataFrame], today: date | None = None, send=alerts.send,
              quote=alert_gate.live_quote, fred_loader=None) -> dict:
    s = settings.get_all(db)
    limits, costs = settings.limits(db), settings.costs(db)
    params = live_params()
    state = market_state(prices)
    day = state["day"]
    state.update(macro_state(day, fred_loader))
    if state.get("macro_block"):
        store.post(db, "Market Regime", "Coordinator", "macro filter", state["macro_block"])
    gate_today = today or alert_gate.today_ny()

    def gated_send(label: str, text: str, problems: list[str], kind: str = "trade", urgent: bool = False) -> tuple[bool, str]:
        """Send only if every safety check passed; otherwise log why it was held back."""
        if problems:
            store.post(db, "Alert Gate", "You", f"{label}: WhatsApp blocked", "; ".join(problems))
            return False, "; ".join(problems)
        ok, detail = alerts.deliver(db, text, kind, urgent=urgent, sender=send)
        store.post(db, "Coordinator", "You", f"{label}: WhatsApp", detail)
        return ok, detail
    fx = float(prices[FX_TICKER]["Close"].iloc[-1])
    last = last_prices(prices)
    settings.put(db, "market_state", state)
    store.post(db, "Market Regime", "Risk Manager", "market state", state["description"])

    # The active pot, the daily loss limit and the kill switch.
    pot = ledger.active_pot(db, last, fx, limits, costs)
    prev = db.execute("SELECT active_value FROM snapshots WHERE day < ? ORDER BY day DESC LIMIT 1", (day,)).fetchone()
    day_loss = pot["equity"] / prev["active_value"] - 1 if prev and prev["active_value"] else 0.0
    peak = max(s["active_peak"] or pot["equity"], pot["equity"])
    settings.put(db, "active_peak", peak)
    drop = pot["equity"] / peak - 1
    if drop <= -limits.kill_switch_drawdown and not s["kill_switch_tripped"]:
        settings.put(db, "kill_switch_tripped", True)
        s["kill_switch_tripped"] = True
        store.post(db, "Risk Manager", "Coordinator", "kill switch",
                   f"Active pot is {abs(drop) * 100:.1f}% below its peak. New ideas are stopped until you switch them back on.")
        if s["alerts_enabled"]:
            gated_send("kill switch", alerts.kill_switch_text(abs(drop) * 100),
                       alert_gate.check_fresh(day, gate_today), kind="info", urgent=True)
    account = ledger.account_value(db, last, fx)
    db.execute("INSERT OR REPLACE INTO snapshots VALUES (?,?,?,?,?,?)",
               (day, account["total"], pot["equity"], account["by_pot"].get("core", 0.0), account["cash"], fx))

    # Quant Agent: a decision for every ticker.
    db.execute("DELETE FROM signals WHERE day = ?", (day,))
    candidates = []
    for t in s["watchlist"]:
        if t not in prices or len(prices[t]) < 30:
            continue
        ind = quant.indicators(prices[t])
        row = ind.iloc[-1]
        d = quant.decide(row)
        db.execute("INSERT INTO signals VALUES (?,?,?,?,?,?,?,?)",
                   (day, t, d["decision"], d["score"], d["setup"], float(row["close"]),
                    None if pd.isna(row["atr"]) else float(row["atr"]), json.dumps(d["reasons"])))
        store.post(db, "Quant", "Coordinator", f"{t}: {d['decision']}",
                   {"score": d["score"], "setup": d["setup"], "why": d["reasons"][0]})
        if d["decision"] == "INVEST":
            candidates.append((d["score"], t, row, d))
    candidates.sort(key=lambda c: -c[0])

    # Reasons that block every new idea today.
    block = ("Trading is paused in Settings." if s["paused"] else
             "The kill switch is on." if s["kill_switch_tripped"] else
             f"The S&P 500 ({state['spy']:,.2f}) is below its 200-day average." if not state["market_ok"] else
             state.get("macro_block"))
    held = {p["symbol"] for p in store.get_portfolio(db)["positions"]}
    db.execute("DELETE FROM ideas WHERE day = ?", (day,))
    db.execute("DELETE FROM vetoes WHERE day = ?", (day,))
    ideas, vetoed = [], []

    def veto(ticker: str, who: str, reason: str) -> None:
        vetoed.append((ticker, reason))
        db.execute("INSERT INTO vetoes (at, day, ticker, reason) VALUES (?,?,?,?)", (store.now(), day, ticker, reason))
        store.post(db, who, "Coordinator", f"{ticker}: vetoed", reason)

    for score, t, row, d in candidates:
        if t in held:
            continue
        if block:
            veto(t, "Risk Manager", block)
            continue
        if params.setups not in ("both", d["setup"]):
            veto(t, "Coordinator", f"This is a {d['setup']} setup. The latest walk-forward settings only trade "
                                   f"{params.setups} setups, because {d['setup']}s tested worse over the last two years.")
            continue
        warning = news.buy_filter(db, t, limits.earnings_skip_days, today)
        if warning:
            veto(t, "News", warning)
            continue
        recent = history.find_events(prices[t].iloc[-300:])
        recent = recent[recent["date"] >= prices[t].index[-10]]
        if len(recent):
            store.post(db, "Market History", "Coordinator", f"{t}: recent unusual days",
                       ", ".join(f"{r.type} on {r.date.date()}" for r in recent.itertuples()))
        idea, reason = build_idea(t, row, d, params, pot, state["regime"], limits, day_loss, day, fx)
        if reason:
            veto(t, "Risk Manager", reason)
            continue
        if idea["risk_level"] not in alert_gate.ALLOWED_RISK:
            veto(t, "Risk Manager", f"Risk is {idea['risk_level']}. Your rules allow low or medium risk only.")
            continue
        pot["cash"] -= idea["amount"]
        pot["invested"] += idea["amount"]
        db.execute("INSERT INTO ideas (day, ticker, setup, ref_price, entry_low, entry_high, stop, target, amount, "
                   "units, risk, score, risk_level, reason, dont, stop_dist, target_dist, max_hold, buy_on, sell_by) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (day, t, idea["setup"], idea["ref_price"], idea["entry_low"], idea["entry_high"], idea["stop"],
                    idea["target"], idea["amount"], idea["units"], idea["risk"], idea["score"], idea["risk_level"],
                    idea["reason"], idea["dont"], idea["stop_dist"], idea["target_dist"], idea["max_hold"],
                    idea["buy_on"], idea["sell_by"]))
        store.post(db, "Risk Manager", "Coordinator", f"{t}: approved",
                   f"Amount £{idea['amount']:,.0f}, risk £{idea['risk']:,.0f}, stop ${idea['stop']:,.2f}.")
        store.post(db, "Coordinator", "You", f"{t}: buy idea", idea["reason"])
        ideas.append(idea)
        numbers = (models.active("swing") or {}).get("alert", {}).get(idea["setup"], {})
        idea.update(confidence=idea["score"], backtest_win_rate=numbers.get("win_rate"), fx=fx,
                    pct_of_pot=idea["amount"] / pot["equity"] * 100 if pot["equity"] else None)
        problems = alert_gate.check_accuracy_rules(db, "swing", idea["setup"], idea["score"])
        if s["alerts_enabled"]:
            problems = alert_gate.check_idea(idea, day, gate_today, quote) + problems
        else:
            problems = ["WhatsApp alerts are switched off in Settings"] + problems
        ok, detail = gated_send(f"{t} buy idea", alerts.idea_text(idea), problems)
        log_alert(db, "swing", "Coordinator", idea, day, ok, None if ok else detail, params.max_hold)
    if s["alerts_enabled"]:  # sell reminders, sent the evening before they are needed
        tomorrow = plan.next_trading_day(date.fromisoformat(day))
        for p in store.get_portfolio(db)["positions"]:
            if p["pot"] != "active":
                continue
            sp = plan.sell_plan(p, last.get(p["symbol"]), date.fromisoformat(day))
            if sp["today"] == "sell" and p.get("sell_by") != day:
                reason = sp["today_text"]
            elif p.get("sell_by") and p["sell_by"] <= tomorrow.isoformat():
                reason = (f"It reaches its sell-by date tomorrow, {plan.day_name(tomorrow)}. Sell it before "
                          f"{plan.local_time(tomorrow, 15, 45)} your time unless the stop or target closes it first.")
            else:
                continue
            problems = alert_gate.check_fresh(day, gate_today)
            if p["symbol"] in last:
                problems += alert_gate.check_price(p["symbol"], last[p["symbol"]], quote)
            gated_send(f"{p['symbol']} sell reminder", alerts.sell_text(p["symbol"], reason), problems, urgent=True)
    db.commit()
    settings.put(db, "last_daily_run", {"day": day, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                        "ideas": len(ideas), "vetoes": len(vetoed), "block": block})
    return {"day": day, "ideas": ideas, "vetoes": vetoed, "block": block, "state": state}


def run_reviews(db, prices: dict[str, pd.DataFrame], trigger: str = "weekly", only: set[str] | None = None,
                today: date | None = None, send=alerts.send) -> list[dict]:
    """Hold / trim / add / exit for each open position."""
    s = settings.get_all(db)
    limits, costs = settings.limits(db), settings.costs(db)
    fx = float(prices[FX_TICKER]["Close"].iloc[-1])
    pot = ledger.active_pot(db, last_prices(prices), fx, limits, costs)
    today = today or date.today()
    out = []
    for p in store.get_portfolio(db)["positions"]:
        if only is not None and p["symbol"] not in only:
            continue
        row = quant.indicators(prices[p["symbol"]]).iloc[-1] if p["symbol"] in prices else None
        warning = news.buy_filter(db, p["symbol"], limits.earnings_skip_days, today) if p["pot"] == "active" else None
        held = (today - date.fromisoformat(p["opened"][:10])).days if p["opened"] else None
        room = pot["invested"] < pot["equity"] * limits.max_invested
        r = review_agent.review(p, row, pot["equity"], limits, warning, held, room, today, fx)
        db.execute("INSERT INTO reviews (day, position_id, ticker, action, reasons, trigger) VALUES (?,?,?,?,?,?)",
                   (today.isoformat(), p["id"], p["symbol"], r["action"], json.dumps(r["reasons"]), trigger))
        store.post(db, "Position Review", "You", f"{p['symbol']}: {r['action']}", " ".join(r["reasons"]))
        if s["alerts_enabled"] and r["action"] != "hold":
            data_day = prices["SPY"].index[-1].date().isoformat() if "SPY" in prices else "unknown"
            problems = alert_gate.check_fresh(data_day, today)
            if "review" in (s.get("paused_bots") or []):
                problems.append("position review alerts are paused (red on the accuracy report)")
            if problems:
                store.post(db, "Alert Gate", "You", f"{p['symbol']} review: WhatsApp blocked", "; ".join(problems))
            else:
                alerts.deliver(db, alerts.review_text(p["symbol"], r["action"], r["reasons"]), "review",
                               urgent=r["action"] == "exit", sender=send)
        out.append({"ticker": p["symbol"], **r})
    db.commit()
    return out
