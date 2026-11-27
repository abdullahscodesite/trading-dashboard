"""Accuracy report every 4 trading days: each bot against what actually
happened afterwards, compared with its backtest.

  News             did the sentiment's direction match the price move 1 and 5 trading days later?
                   (no long news history exists, so the comparison is a coin flip: 50%)
  Market History   each unusual day gets the call its history suggests ("buying chance" if most
                   such days rose over the next 5 days, else "warning"). Did it play out?
  Quant            INVEST should beat SPY over the next 5 trading days and AVOID should lag it.
                   WAIT is reported but not scored.
  Pattern          do the patterns found in the backtest still point the same way on new trades?
  Risk Manager     would the vetoed trades have lost? Compared with how often approved trades
                   lost in the backtest (if vetoes were random, they would lose that often).
  Position Review  hold/add right if the price rose over the next 5 days; trim/exit right if it fell.
  Alerts           WhatsApp trade alerts: win rate, expectancy after costs, average R, per setup.
  Day trading      every live intraday signal (alerted or not), same numbers.

Traffic light (on the since-launch numbers, the largest sample):
  grey  fewer than 30 predictions: "too few to trust" (never red)
  green at or above the backtest
  amber below the backtest
  red   30+ predictions and clearly below the backtest (one-sided test, 5% level).
        Alerts that bot drives are paused until you switch them back on.
"""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd

from app import settings, store
from app.config import DATA_DIR

LAUNCH = "2026-11-13"   # first day the live system made calls
MIN_TRUST = 30
HORIZON = 5
BASELINES = DATA_DIR / "backtest" / "accuracy_baselines.json"
# which bots' alerts a red light pauses
ALERT_BOTS = {"quant": "swing buy ideas", "alerts": "swing buy ideas", "daytrade": "day-trading alerts",
              "review": "position review alerts"}
NAMES = {"news": "News Agent", "history": "Market History Agent", "quant": "Quant Agent", "pattern": "Pattern Agent",
         "risk": "Risk Manager", "review": "Portfolio Advisor (position reviews)", "alerts": "Coordinator + WhatsApp alerts",
         "daytrade": "Day trading"}


# --- statistics --------------------------------------------------------------------------
def binom_cdf(k: int, n: int, p: float) -> float:
    """P(at most k hits out of n) at hit rate p. Summed in log space, so it
    stays exact for thousands of predictions (news has that many)."""
    if p <= 0:
        return 1.0
    if p >= 1:
        return 1.0 if k >= n else 0.0
    lp, lq = math.log(p), math.log1p(-p)
    base = math.lgamma(n + 1)
    return min(1.0, sum(math.exp(base - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * lp + (n - i) * lq)
                        for i in range(k + 1)))


def clearly_below_rate(hits: int, n: int, base_pct: float) -> bool:
    return n >= MIN_TRUST and binom_cdf(hits, n, base_pct / 100) < 0.05


def clearly_below_mean(values: list[float], base: float) -> bool:
    if len(values) < MIN_TRUST:
        return False
    v = np.asarray(values, float)
    se = v.std(ddof=1) / np.sqrt(len(v))
    return se > 0 and (v.mean() - base) / se < -1.645


def light(n: int, value: float | None, base: float | None, red: bool) -> str:
    if n < MIN_TRUST or value is None:
        return "grey"
    if red:
        return "red"
    if base is None or value >= base:
        return "green"
    return "amber"


# --- price helpers ------------------------------------------------------------------------
def fwd_return(prices: dict, ticker: str, day: str, h: int) -> float | None:
    """Close of the first trading day on/after `day` to the close h trading days later."""
    df = prices.get(ticker)
    if df is None:
        return None
    i = int(df.index.searchsorted(pd.Timestamp(day[:10])))
    if i + h >= len(df):
        return None
    return float(df["Close"].iloc[i + h] / df["Close"].iloc[i] - 1)


def news_day(at: str) -> str:
    """News after the 16:00 New York close counts from the next day."""
    from zoneinfo import ZoneInfo
    ny = datetime.fromisoformat(at).astimezone(ZoneInfo("America/New_York"))
    d = ny.date() + timedelta(days=1) if (ny.hour, ny.minute) >= (16, 0) else ny.date()
    return d.isoformat()


# --- one measure per bot: returns a list of predictions with outcomes ---------------------
def news_preds(db, prices, start, end) -> list[dict]:
    """One prediction per ticker per day: the sign of that day's average
    sentiment (stories with |sentiment| >= 0.3). Ten stories about the same
    ticker on the same day share one price move, so counting them separately
    would make the accuracy test far too confident."""
    calls: dict[tuple[str, str], list[float]] = {}
    for n in store.rows(db, "SELECT at, ticker, tickers, sentiment FROM news WHERE at >= ? AND at < ? AND ABS(sentiment) >= 0.3",
                        (start, _after(end))):
        tick = [t for t in (n["tickers"] or "").split(",") if t and t != "MARKET"] or ["SPY"]
        for t in tick[:3]:
            calls.setdefault((t, news_day(n["at"])), []).append(n["sentiment"])
    out = []
    for (t, d), sents in calls.items():
        s = sum(sents) / len(sents)
        r1, r5 = fwd_return(prices, t, d, 1), fwd_return(prices, t, d, HORIZON)
        if r1 is None or s == 0:
            continue
        out.append({"day": d, "hit": (r1 > 0) == (s > 0), "hit5": None if r5 is None else (r5 > 0) == (s > 0)})
    return out


def history_preds(prices, start, end, base_rates: dict) -> list[dict]:
    from app.agents import history
    out = []
    for t, df in prices.items():
        if t.endswith("=X") or t.endswith(".L"):
            continue
        ev = history.find_events(df.iloc[-400:])
        ev = ev[(ev["date"] >= pd.Timestamp(start)) & (ev["date"] <= pd.Timestamp(end))]
        for e in ev.itertuples():
            r = e.fwd_5  # measured from the prices after the event; NaN while too recent
            if r is None or not np.isfinite(r):
                continue
            up = base_rates.get(e.type, {}).get("pct_up_5", 50) >= 50
            out.append({"day": e.date.date().isoformat(), "hit": (r > 0) == up, "call": "buying chance" if up else "warning"})
    return out


def quant_preds(db, prices, start, end) -> list[dict]:
    out = []
    for s in store.rows(db, "SELECT day, ticker, decision FROM signals WHERE day >= ? AND day <= ? AND decision != 'WAIT'",
                        (start, end)):
        r, m = fwd_return(prices, s["ticker"], s["day"], HORIZON), fwd_return(prices, "SPY", s["day"], HORIZON)
        if r is None or m is None:
            continue
        ex = r - m
        out.append({"day": s["day"], "hit": ex > 0 if s["decision"] == "INVEST" else ex < 0, "decision": s["decision"]})
    return out


def pattern_preds(db, start, end, findings: list[dict]) -> list[dict]:
    """New trades: your recorded trades and resolved swing alerts closed in the period."""
    from app.agents.pattern import features
    trades = store.rows(db, "SELECT symbol, opened, closed, net_profit, amount, setup, regime FROM my_trades "
                            "WHERE closed >= ? AND closed < ? AND day_trade = 0", (start, _after(end)))
    for a in store.rows(db, "SELECT ticker, day, resolved_at, result_r, setup FROM alert_log WHERE kind = 'swing' "
                            "AND result_r IS NOT NULL AND resolved_at >= ? AND resolved_at < ?", (start, _after(end))):
        trades.append({"symbol": a["ticker"], "opened": a["day"], "closed": a["resolved_at"], "setup": a["setup"],
                       "return_pct": a["result_r"]})
    for t in trades:
        if "return_pct" not in t:
            t["return_pct"] = (t["net_profit"] / t["amount"] * 100) if t.get("amount") else None
    trades = [t for t in trades if t.get("return_pct") is not None]
    out = []
    for f in findings:
        group = [t for t in trades if features(t).get(f["group"]) == f["value"]]
        rest = [t for t in trades if t not in group]
        if not group or not rest:
            continue
        edge = np.mean([t["return_pct"] for t in group]) - np.mean([t["return_pct"] for t in rest])
        for t in group:  # one prediction per new trade in the pattern's group
            out.append({"day": str(t["closed"])[:10], "hit": (edge > 0) == (f["direction"] == "better")})
    return out


def risk_preds(db, prices, start, end) -> list[dict]:
    from app.agents.risk import stop_and_target
    from app.retrain import swing_params
    from app import models
    p = swing_params(models.active("swing"))
    out = []
    for v in store.rows(db, "SELECT v.day, v.ticker, s.close, s.atr FROM vetoes v JOIN signals s "
                            "ON s.day = v.day AND s.ticker = v.ticker WHERE v.day >= ? AND v.day <= ?", (start, end)):
        if not v["atr"] or v["ticker"] not in prices:
            continue
        stop, target = stop_and_target(v["close"], v["atr"], p.stop_mult, p.reward_to_risk)
        res = first_touch(prices[v["ticker"]], v["day"], stop, target, p.max_hold)
        if res is None:
            continue
        out.append({"day": v["day"], "hit": res < 0})   # a veto is right when the trade would have lost
    return out


def first_touch(df: pd.DataFrame, day: str, stop: float, target: float, max_hold: int) -> float | None:
    """Return of a long trade bought at the next open: stop first, then target, then time exit.
    None while it is still running."""
    i = int(df.index.searchsorted(pd.Timestamp(day))) + 1
    if i >= len(df):
        return None
    entry = float(df["Open"].iloc[i])
    for k in range(i, min(i + max_hold, len(df))):
        if df["Low"].iloc[k] <= stop:
            return stop / entry - 1
        if df["High"].iloc[k] >= target:
            return target / entry - 1
    if i + max_hold >= len(df):
        return None
    return float(df["Close"].iloc[i + max_hold - 1] / entry - 1)


def review_preds(db, prices, start, end) -> list[dict]:
    out = []
    for r in store.rows(db, "SELECT day, ticker, action FROM reviews WHERE day >= ? AND day <= ?", (start, end)):
        f = fwd_return(prices, r["ticker"], r["day"], HORIZON)
        if f is None:
            continue
        out.append({"day": r["day"], "hit": f > 0 if r["action"] in ("hold", "add") else f < 0, "action": r["action"]})
    return out


def alert_preds(db, kind: str, start: str, end: str) -> list[dict]:
    # every idea that reached the alert stage, sent or held back by the gate: with costs this
    # high most are held back, and their outcomes are what tells you if the gate is right
    q = ("SELECT day, setup, result_r FROM alert_log WHERE kind = ? AND result_r IS NOT NULL "
         "AND day >= ? AND day <= ?")
    return [{"day": a["day"], "hit": a["result_r"] > 0, "r": a["result_r"], "setup": a["setup"]}
            for a in store.rows(db, q, (kind, start, end))]


def day_preds(db, start: str, end: str) -> list[dict]:
    return [{"day": s["day"], "hit": s["result_r"] > 0, "r": s["result_r"], "setup": s["setup"]}
            for s in store.rows(db, "SELECT day, setup, result_r FROM day_signals WHERE result_r IS NOT NULL "
                                    "AND day >= ? AND day <= ?", (start, end))]


def _after(day: str) -> str:
    return (date.fromisoformat(day[:10]) + timedelta(days=1)).isoformat()


# --- backtest baselines ----------------------------------------------------------------------
def baselines(prices: dict | None = None, refresh: bool = False) -> dict:
    if BASELINES.exists() and not refresh:
        return json.loads(BASELINES.read_text())
    from app import models
    from app.agents import quant
    from app.config import HOLDOUT_START
    tuning = _json(DATA_DIR / "backtest" / "report_tuning.json") or {}
    base_rates = {b["type"]: b for b in tuning.get("history_base_rates", [])}
    hist_hits = sum(max(b.get("pct_up_5") or 50, 100 - (b.get("pct_up_5") or 50)) * b.get("measured_5", 0) for b in base_rates.values())
    hist_n = sum(b.get("measured_5", 0) for b in base_rates.values())
    findings = tuning.get("versions", {}).get("fixed_2017", {}).get("patterns", {}).get("findings", [])
    held = [f for f in findings if f["verdict"] == "holds up"]
    tested = [f for f in findings if f["verdict"] in ("holds up", "noise (did not repeat)")]
    trades = _csv(DATA_DIR / "backtest" / "trades_tuning_fixed_2017.csv")
    loss_rate = float((trades["net_profit"] <= 0).mean() * 100) if trades is not None and len(trades) else None
    quant_hits = quant_n = 0
    if prices:
        spy = prices["SPY"]["Close"]
        spy = spy[spy.index < HOLDOUT_START]
        spy_fwd = spy.shift(-HORIZON) / spy - 1
        for t, df in prices.items():
            if t in ("SPY",) or t.endswith("=X") or t.endswith(".L"):
                continue
            ind = quant.indicators(df[df.index < HOLDOUT_START])
            invest = (ind["setup_pullback"] | ind["setup_breakout"]) & (ind["score"] >= quant.INVEST_SCORE)
            avoid = (ind["trend_down"] | (ind["score"] < quant.AVOID_SCORE)) & ~invest & ind["score"].notna()
            ex = (ind["close"].shift(-HORIZON) / ind["close"] - 1) - spy_fwd.reindex(ind.index)
            quant_hits += int(((ex > 0) & invest).sum() + ((ex < 0) & avoid).sum())
            quant_n += int((invest & ex.notna()).sum() + (avoid & ex.notna()).sum())
    swing = (models.active("swing") or {}).get("alert", {})
    day = (models.active("daytrade") or {}).get("alert", {}).get("setups", {})
    out = {
        "news": {"rate": 50.0, "source": "coin flip (no long news history to backtest)"},
        "history": {"rate": hist_hits / hist_n if hist_n else 50.0, "source": f"{hist_n} unusual days, 2014-2025"},
        "quant": {"rate": quant_hits / quant_n * 100 if quant_n else None, "source": f"{quant_n} INVEST/AVOID calls before the held-out year"},
        "pattern": {"rate": len(held) / len(tested) * 100 if tested else None,
                    "source": f"{len(held)} of {len(tested)} backtest patterns repeated on later trades", "findings": held},
        "risk": {"rate": loss_rate, "source": "how often approved backtest trades lost"},
        "review": {"rate": 50.0, "source": "coin flip (reviews were not part of the backtest)"},
        "alerts": {"rate": _wavg(swing, "win_rate"), "mean": _wavg(swing, "expectancy_r"), "setups": swing,
                   "source": "swing backtest trades after costs"},
        "daytrade": {"rate": _wavg(day, "win_rate"), "mean": _wavg(day, "expectancy_r"), "setups": day,
                     "source": "day-trading walk-forward trades after costs"},
        "built": datetime.now().isoformat(timespec="seconds"),
    }
    BASELINES.parent.mkdir(parents=True, exist_ok=True)
    BASELINES.write_text(json.dumps(out, indent=2, default=str))
    return out


def _wavg(setups: dict, key: str) -> float | None:
    rows = [(v.get(key), v.get("trades", 0)) for v in setups.values() if v.get(key) is not None]
    n = sum(w for _, w in rows)
    return sum(v * w for v, w in rows) / n if n else None


def _json(f):
    return json.loads(f.read_text()) if f.exists() else None


def _csv(f):
    return pd.read_csv(f) if f.exists() else None


# --- the report ----------------------------------------------------------------------------------
def summarise(preds: list[dict]) -> dict:
    n = len(preds)
    hits = sum(1 for p in preds if p["hit"])
    rs = [p["r"] for p in preds if p.get("r") is not None]
    return {"n": n, "hits": hits, "rate": hits / n * 100 if n else None,
            "expectancy_r": float(np.mean(rs)) if rs else None, "avg_r": float(np.mean(rs)) if rs else None,
            "r_values": rs}


def periods(db, today: str) -> dict[str, tuple[str, str]]:
    last = store.rows(db, "SELECT period_start, period_end FROM accuracy_reports ORDER BY id DESC LIMIT 1")
    this_start = _after(last[0]["period_end"]) if last else LAUNCH
    prev = (last[0]["period_start"], last[0]["period_end"]) if last else None
    return {"this": (this_start, today), "previous": prev, "launch": (LAUNCH, today)}


def build(db, prices: dict, today: str | None = None) -> dict:
    today = today or date.today().isoformat()
    base = baselines(prices)
    per = periods(db, today)
    findings = base["pattern"].get("findings", [])
    hist_rates = {k: v for k, v in ((b["type"], b) for b in (_json(DATA_DIR / "backtest" / "report_tuning.json") or {}).get("history_base_rates", []))}
    measures = {
        "news": lambda a, b: news_preds(db, prices, a, b),
        "history": lambda a, b: history_preds(prices, a, b, hist_rates),
        "quant": lambda a, b: quant_preds(db, prices, a, b),
        "pattern": lambda a, b: pattern_preds(db, a, b, findings),
        "risk": lambda a, b: risk_preds(db, prices, a, b),
        "review": lambda a, b: review_preds(db, prices, a, b),
        "alerts": lambda a, b: alert_preds(db, "swing", a, b),
        "daytrade": lambda a, b: day_preds(db, a, b),
    }
    bots = []
    for key, fn in measures.items():
        row = {"bot": key, "name": NAMES[key], "backtest_rate": base[key].get("rate"),
               "backtest_mean": base[key].get("mean"), "backtest_source": base[key].get("source")}
        for label, span in per.items():
            row[label] = None if span is None else summarise(fn(*span))
        launch = row["launch"]
        if key in ("alerts", "daytrade") and launch["n"]:
            red = (clearly_below_rate(launch["hits"], launch["n"], base[key]["rate"]) if base[key].get("rate") else False) or \
                  (clearly_below_mean(launch["r_values"], base[key]["mean"]) if base[key].get("mean") is not None else False)
            value, ref = launch["expectancy_r"], base[key].get("mean")
        else:
            red = bool(base[key].get("rate")) and clearly_below_rate(launch["hits"], launch["n"], base[key]["rate"])
            value, ref = launch["rate"], base[key].get("rate")
        row["light"] = light(launch["n"], value, ref, red)
        if key == "news":
            row["extra"] = {"hit_rate_5d": _rate5(fn(*per["launch"]))}
        if key in ("alerts", "daytrade"):
            row["per_setup"] = _per_setup(fn(*per["launch"]), base[key].get("setups", {}))
        for p in ("this", "previous", "launch"):
            if row[p]:
                row[p].pop("r_values", None)
        bots.append(row)
    lights = [b["light"] for b in bots]
    verdict = ("Red: at least one bot is clearly below its backtest; its alerts are paused." if "red" in lights else
               "Amber: some bots are below their backtest, but not clearly (could be chance)." if "amber" in lights else
               "Too early to judge: most bots have fewer than 30 checked predictions." if lights.count("grey") > len(lights) / 2 else
               "Green: every bot with enough data is at or above its backtest.")
    return {"at": store.now(), "today": today, "periods": per, "bots": bots, "verdict": verdict,
            "changes": changes_since(db, per["this"][0])}


def _rate5(preds: list[dict]) -> float | None:
    v = [p["hit5"] for p in preds if p.get("hit5") is not None]
    return sum(v) / len(v) * 100 if v else None


def _per_setup(preds: list[dict], base_setups: dict) -> list[dict]:
    out = []
    for setup in sorted({p["setup"] for p in preds} | set(base_setups)):
        s = summarise([p for p in preds if p["setup"] == setup])
        b = base_setups.get(setup, {})
        out.append({"setup": setup, "n": s["n"], "win_rate": s["rate"], "expectancy_r": s["expectancy_r"],
                    "backtest_win_rate": b.get("win_rate"), "backtest_expectancy_r": b.get("expectancy_r")})
    return out


def changes_since(db, start: str) -> list[str]:
    out = [f"{c['at'][:10]}: {c['text']}" for c in settings.get(db, "changelog") or [] if c["at"][:10] >= start]
    for m in store.rows(db, "SELECT at, sender, topic, body FROM messages WHERE at >= ? AND "
                            "(sender = 'Retrainer' OR topic = 'settings changed' OR topic LIKE '%paused%') ORDER BY id", (start,)):
        out.append(f"{m['at'][:10]}: {m['sender']}: {m['topic']}: {m['body'][:160]}")
    return out or ["No retraining switches, settings changes or new features."]


def apply_lights(db, report: dict) -> list[str]:
    """Pause alerts from bots that turned red. Returns plain-English notices."""
    paused = set(settings.get(db, "paused_bots") or [])
    notices = []
    for b in report["bots"]:
        if b["light"] == "red" and b["bot"] in ALERT_BOTS and b["bot"] not in paused:
            paused.add(b["bot"])
            notices.append(f"{b['name']}: {ALERT_BOTS[b['bot']]} paused (clearly below its backtest).")
    settings.put(db, "paused_bots", sorted(paused))
    for n in notices:
        store.post(db, "Accuracy", "You", "alerts paused", n)
    return notices


def fmt(v, kind: str = "rate") -> str:
    if v is None:
        return "n/a"
    return f"{v:.0f}%" if kind == "rate" else f"{v:+.2f}R"


def whatsapp_text(report: dict) -> str:
    icon = {"green": "GREEN", "amber": "AMBER", "red": "RED", "grey": "TOO FEW"}
    lines = [f"ACCURACY REPORT {report['today']} (every 4 trading days)"]
    for b in report["bots"]:
        L = b["launch"]
        kind = "mean" if b["bot"] in ("alerts", "daytrade") and L["expectancy_r"] is not None else "rate"
        value = L["expectancy_r"] if kind == "mean" else L["rate"]
        ref = b["backtest_mean"] if kind == "mean" else b["backtest_rate"]
        lines.append(f"{icon[b['light']]} {b['name'].split(' (')[0]}: {fmt(value, kind)} vs backtest {fmt(ref, kind)}, "
                     f"{L['n']} checked")
    lines.append(f"VERDICT: {report['verdict']}")
    return "\n".join(lines)


def obsidian_entry(report: dict) -> str:
    rows = ["| Bot | This period | Previous | Since launch | Backtest | Checked | Light |", "|---|---|---|---|---|---|---|"]
    for b in report["bots"]:
        kind = "mean" if b["bot"] in ("alerts", "daytrade") else "rate"
        g = lambda p: "n/a" if not b.get(p) else fmt(b[p]["expectancy_r"] if kind == "mean" and b[p]["expectancy_r"] is not None else b[p]["rate"],  # noqa: E731
                                                     "mean" if kind == "mean" and b[p]["expectancy_r"] is not None else "rate")
        ref = fmt(b["backtest_mean"], "mean") if kind == "mean" and b["backtest_mean"] is not None else fmt(b["backtest_rate"])
        n = b["launch"]["n"]
        rows.append(f"| {b['name']} | {g('this')} | {g('previous')} | {g('launch')} | {ref} | {n}{' (too few to trust)' if n < MIN_TRUST else ''} | {b['light']} |")
    p = report["periods"]
    return "\n".join([
        f"## {report['today']}",
        f"Period {p['this'][0]} to {p['this'][1]}. **Verdict:** {report['verdict']}",
        "",
        *rows,
        "",
        "**What changed since the last report**",
        *[f"- {c}" for c in report["changes"]],
        "",
    ])


def write_obsidian(report: dict, path) -> None:
    """Add the report at the top of the note (below the front matter and intro)."""
    entry = obsidian_entry(report)
    if not path.exists():
        head = ("---\ndate: {d}\ntags: [project, trading, accuracy]\nsource: trading-dashboard (written automatically)\n---\n"
                "# Trading Assistant - Accuracy Reports\n\n"
                "Every 4 trading days the dashboard checks each bot against what actually happened and compares it "
                "with its backtest. Newest report first. Lights: green on track, amber below backtest, red clearly "
                "below (its alerts are paused), grey fewer than 30 predictions (too few to trust). How each bot is "
                "measured: [[Trading Assistant - Agents and Risk Rules]]. Backtests: [[Trading Assistant - Backtest Results]]."
                "\n\n<!-- reports below -->\n").format(d=report["today"])
        path.write_text(head + entry, encoding="utf-8")
        return
    text = path.read_text(encoding="utf-8")
    marker = "<!-- reports below -->\n"
    text = text.replace(marker, marker + entry + "\n", 1) if marker in text else text + "\n" + entry
    path.write_text(text, encoding="utf-8")


def due(db, today: date) -> bool:
    from app.freshness import trading_days_between
    last = store.rows(db, "SELECT period_end FROM accuracy_reports ORDER BY id DESC LIMIT 1")
    return not last or trading_days_between(last[0]["period_end"], today.isoformat()) >= 4


def run(db, prices: dict, today: date | None = None, send=None, vault_note=None) -> dict:
    from app import alerts
    today = today or date.today()
    report = build(db, prices, today.isoformat())
    report["paused_now"] = apply_lights(db, report)
    db.execute("INSERT INTO accuracy_reports (at, period_start, period_end, body) VALUES (?,?,?,?)",
               (report["at"], report["periods"]["this"][0], report["periods"]["this"][1], json.dumps(report, default=str)))
    db.commit()
    text = whatsapp_text(report)
    report["whatsapp"] = (alerts.deliver(db, text, "report", sender=send) if settings.get(db, "alerts_enabled")
                          else (False, "WhatsApp alerts are switched off in Settings"))
    if vault_note is not None:
        try:
            write_obsidian(report, vault_note)
            report["obsidian"] = "written"
        except OSError as e:
            report["obsidian"] = f"not written ({type(e).__name__})"
    store.post(db, "Accuracy", "You", "accuracy report", report["verdict"])
    return report
