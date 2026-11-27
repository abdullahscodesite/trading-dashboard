"""The private dashboard. Runs on this computer only, behind a password."""
from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import markdown
import pandas as pd
from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from app import (accuracy, alerts, day_live, freshness, jobs, models, plan, retrain, scheduler, security, settings,
                 store, tracking)
from app.agents import coordinator, history, news, pattern, regime as regime_agent
from app.data import events as econ
from app.agents.risk import stop_and_target
from app.backtest.benchmarks import lump_sum, monthly
from app.backtest.metrics import expectancy
from app.config import CORE_MIX, CORE_NAMES, DATA_DIR, FX_TICKER, HOLDOUT_START, LAZY_MONTHS, ROOT, Costs
from app.portfolio import importer, ledger
from app.web import charts
from app.watchlist import WATCHLIST

logging.getLogger("httpx").setLevel(logging.WARNING)  # request URLs can contain keys: never log them
HERE = Path(__file__).parent
templates = Jinja2Templates(directory=HERE / "templates")
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
PAGES = [("/", "Today"), ("/advisor", "Ask the advisor"), ("/rules", "Strategy"), ("/shortlist", "Shortlist"), ("/signals", "Signals"),
         ("/history", "Market history"), ("/news", "News feed"), ("/trades", "Trades"),
         ("/day", "Day trading: today's setup"), ("/day/watchlist", "· Live watchlist"), ("/day/chart", "· Intraday charts"),
         ("/day/calendar", "· Economic calendar"), ("/day/backtest", "· Day-trading backtest"), ("/day/trades", "· My day trades"),
         ("/alerts", "Alerts"), ("/accuracy", "Accuracy"), ("/patterns", "Patterns"),
         ("/risk", "Risk"), ("/log", "Agent log"), ("/backtest", "Backtest report"), ("/settings", "Settings"),
         ("/guide", "Guide")]
POUND_BUY = Costs(fx_mode="per_trade")


@app.middleware("http")
async def login_required(request: Request, call_next):
    path = request.url.path
    if not (path.startswith("/static") or path == "/login" or request.session.get("user")):
        return RedirectResponse("/login", status_code=303)
    return await call_next(request)


app.add_middleware(SessionMiddleware, secret_key=security.session_secret(), same_site="strict", max_age=12 * 3600)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")


@app.on_event("startup")
def start_scheduler() -> None:
    if os.getenv("DASHBOARD_NO_SCHEDULER") != "1":
        scheduler.start()


# --- formatting --------------------------------------------------------------
def money(v, prefix="$", digits=2):
    return "n/a" if v is None else f"{'-' if v < 0 else ''}{prefix}{abs(v):,.{digits}f}"


def pct(v, digits=1, scale=1.0, sign=False):
    return "n/a" if v is None else f"{v * scale:{'+' if sign else ''}.{digits}f}%"


templates.env.filters.update(money=money, pct=pct, gbp=lambda v, d=2: money(v, "£", d), age=news.age,
                             tickers=lambda s: ", ".join(t for t in (s or "").split(",") if t),
                             loads=lambda s: json.loads(s) if s else [], when=lambda s: (s or "")[:16].replace("T", " "))


def flash(request: Request, text: str, kind: str = "ok") -> None:
    request.session["flash"] = [text, kind]


def back(request: Request, to: str, text: str | None = None, kind: str = "ok") -> RedirectResponse:
    if text:
        flash(request, text, kind)
    return RedirectResponse(to, status_code=303)


def page(request: Request, template: str, db, **ctx) -> HTMLResponse:
    s = settings.get_all(db)
    ctx.update(request=request, pages=PAGES, here=request.url.path, flash=request.session.pop("flash", None),
               paused=s["paused"], killed=s["kill_switch_tripped"], s=s, fresh=freshness.check(db))
    return templates.TemplateResponse(request, template, ctx)


def live(db) -> dict:
    """Everything most pages need about the current state."""
    prices = jobs.prices(db)
    limits, costs = settings.limits(db), settings.costs(db)
    ready = "SPY" in prices and FX_TICKER in prices
    fx = float(prices[FX_TICKER]["Close"].iloc[-1]) if ready else 1.3
    last = coordinator.last_prices(prices)
    day = db.execute("SELECT MAX(day) FROM signals").fetchone()[0]
    return {"prices": prices, "ready": ready, "fx": fx, "last": last, "limits": limits, "costs": costs,
            "pot": ledger.active_pot(db, last, fx, limits, costs), "account": ledger.account_value(db, last, fx),
            "state": settings.get(db, "market_state"), "day": day, "run": settings.get(db, "last_daily_run")}


def position_rows(db, L: dict) -> list[dict]:
    out = []
    for p in store.get_portfolio(db)["positions"]:
        price = L["last"].get(p["symbol"])
        cost = ledger.cost_gbp(p, L["fx"])
        value = ledger.value_gbp(p, price, L["fx"]) if price else None
        r = db.execute("SELECT * FROM reviews WHERE position_id = ? ORDER BY id DESC LIMIT 1", (p["id"],)).fetchone()
        out.append({**p, "price": price, "cost": cost, "value": value, "pnl": value - cost if price else None,
                    "plan": plan.sell_plan(p, price),
                    "pnl_pct": (value / cost - 1) * 100 if price and cost else None,
                    "sign": "£" if p["currency"] == "GBP" else "$", "review": dict(r) if r else None})
    return out


def report(kind: str = "tuning") -> dict | None:
    f = DATA_DIR / "backtest" / f"report_{kind}.json"
    return json.loads(f.read_text()) if f.exists() else None


# --- login -------------------------------------------------------------------
@app.get("/login")
def login_form(request: Request):
    db = store.connect()
    return templates.TemplateResponse(request, "login.html", {"new": not security.has_password(db), "error": None})


@app.post("/login")
def login(request: Request, password: str = Form(...), again: str = Form("")):
    db = store.connect()
    error = None
    if not security.has_password(db):
        if password != again:
            error = "The two passwords do not match."
        else:
            try:
                security.set_password(db, password)
            except ValueError as e:
                error = str(e)
    elif security.locked_out():
        error = "Too many wrong attempts. Wait five minutes."
    elif not security.check_password(db, password):
        error = "Wrong password."
    if error:
        return templates.TemplateResponse(request, "login.html", {"new": not security.has_password(db), "error": error})
    request.session["user"] = "owner"
    return RedirectResponse("/", status_code=303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# --- Today -------------------------------------------------------------------
def tracking_chart(db, L: dict):
    snaps = store.rows(db, "SELECT * FROM snapshots ORDER BY day")
    if len(snaps) < 2 or not all(t in L["prices"] for t in CORE_MIX):
        return None
    dates = pd.DatetimeIndex([s["day"] for s in snaps])
    start = snaps[0]["account_value"]
    lazy = monthly(L["prices"], CORE_MIX, start, dates, POUND_BUY, LAZY_MONTHS)
    spx = lump_sum(L["prices"], {"VUSA.L": 1.0}, start, dates, POUND_BUY)
    return charts.line_chart([s["day"] for s in snaps], [
        ("Your account", [s["account_value"] for s in snaps]), ("Lazy portfolio", lazy.tolist()),
        ("S&P 500 ETF", spx.tolist())], "£", title="Account value against doing nothing")


@app.get("/")
def today(request: Request):
    db = store.connect()
    L = live(db)
    s = settings.get_all(db)
    ideas = store.rows(db, "SELECT * FROM ideas WHERE day = ? ORDER BY score DESC", (L["day"],)) if L["day"] else []
    vetoes = store.rows(db, "SELECT * FROM vetoes WHERE day = ? ORDER BY id", (L["day"],)) if L["day"] else []
    counts = {r["decision"]: r["n"] for r in store.rows(
        db, "SELECT decision, COUNT(*) n FROM signals WHERE day = ? GROUP BY decision", (L["day"],))} if L["day"] else {}
    state, reasons = L["state"], []
    if not L["run"]:
        answer, cls, headline = "Not analysed yet", "", "Press “Run the analysis now” to get today’s answer."
    else:
        block = L["run"].get("block")
        if s["paused"]:
            block = "Trading is paused in Settings."
        elif s["kill_switch_tripped"]:
            block = "The kill switch is on."
        if block:
            answer, cls, headline = "No", "no", block
        elif ideas:
            answer, cls = "Yes", "yes"
            headline = f"{len(ideas)} buy idea{'s' if len(ideas) != 1 else ''} passed every check: " + \
                       ", ".join(i["ticker"] for i in ideas) + "."
        else:
            answer, cls, headline = "No", "no", "No ticker has a buy setup that passed every check today."
        if state:
            reasons.append(state["description"])
            if state.get("spy_sma200"):
                reasons.append(f"The S&P 500 ({state['spy']:,.2f}) is {'above' if state['market_ok'] else 'below'} "
                               f"its 200-day average ({state['spy_sma200']:,.2f}).")
        reasons.append(f"Signals: {counts.get('INVEST', 0)} INVEST, {counts.get('WAIT', 0)} WAIT, "
                       f"{counts.get('AVOID', 0)} AVOID.")
        if vetoes:
            reasons.append(f"{len(vetoes)} idea{'s were' if len(vetoes) != 1 else ' was'} vetoed; see the Risk page.")
    events = news.upcoming(db, 7)
    snaps = store.rows(db, "SELECT * FROM snapshots ORDER BY day DESC LIMIT 2")
    day_change = L["account"]["total"] - snaps[1]["account_value"] if len(snaps) == 2 else None
    positions = position_rows(db, L)
    plans = [plan.buy_plan({**i, "name": coordinator.name_of(i["ticker"])}) for i in ideas
             if i.get("buy_on") and i["status"] == "new"]
    todo = {"buy": plans,
            "sell": [p for p in positions if p["plan"]["today"] == "sell"
                     or (p["review"] and p["review"]["action"] == "exit" and p["review"]["day"] >= (L["day"] or ""))],
            "fix": [p for p in positions if p["plan"]["today"] == "fix"]}
    return page(request, "today.html", db, L=L, answer=answer, cls=cls, headline=headline, reasons=reasons,
                ideas=ideas, plans=plans, todo=todo, events=events, day_change=day_change, positions=positions,
                chart=tracking_chart(db, L), params=coordinator.live_params())


# --- Rules -------------------------------------------------------------------
# --- Ask the advisor -------------------------------------------------------------
def advisor_ctx(db) -> dict:
    L = live(db)
    s = settings.get_all(db)
    run = L["run"]
    block = None
    if run:
        block = ("Trading is paused in Settings." if s["paused"] else
                 "The kill switch is on." if s["kill_switch_tripped"] else run.get("block"))
    day = L["day"]
    ideas = store.rows(db, "SELECT * FROM ideas WHERE day = ? AND status = 'new' ORDER BY score DESC", (day,)) if day else []
    plans = [plan.buy_plan({**i, "name": coordinator.name_of(i["ticker"])}) for i in ideas if i.get("buy_on")]
    signals = {}
    for r in store.rows(db, "SELECT * FROM signals WHERE day = ?", (day,)) if day else []:
        signals[r["ticker"]] = {**r, "reasons": json.loads(r["reasons"])}
    rep = report()
    honest = honest_dollar = None
    if rep and "versions" in rep:
        v = rep["versions"]["fixed_2017"]
        honest = {"annual": v["active"]["stats"]["annual_return"], "drawdown": v["active"]["stats"]["max_drawdown"],
                  **{k: v["trade_stats"][k] for k in ("trades", "win_rate", "expectancy_pct", "avg_hold_days")}}
        if "dollar_balance" in v:
            honest_dollar = v["dollar_balance"]["active"]["stats"]["annual_return"]
    return {"prices": L["prices"], "limits": L["limits"], "positions": position_rows(db, L), "plans": plans, "run": run,
            "block": block, "state": L["state"], "params": coordinator.live_params(), "shortlist": shortlist_rows(db, L),
            "signals": signals, "events": news.upcoming(db, 14),
            "vetoes": store.rows(db, "SELECT * FROM vetoes WHERE day = ? ORDER BY id", (day,)) if day else [],
            "news": lambda t: store.rows(db, "SELECT * FROM news WHERE ticker = ? ORDER BY at DESC LIMIT 4", (t,)),
            "honest": honest, "honest_dollar": honest_dollar, "next_update": freshness.check(db)["next_update"]}


@app.get("/advisor")
def advisor_page(request: Request, mode: str = "short"):
    from app import advisor
    db = store.connect()
    mode = "long" if mode == "long" else "short"
    history = request.session.get("advisor", {}).get(mode, [])
    ctx = advisor_ctx(db)
    answer = advisor.answer_long if mode == "long" else advisor.answer_short
    chat = [(q, answer(q, ctx)) for q in history]
    suggestions = advisor.LONG_SUGGESTIONS if mode == "long" else advisor.SHORT_SUGGESTIONS
    if not chat:
        opener = "Should I buy anything today?" if mode == "short" else "Where should I leave my money long term?"
        chat = [(opener, answer(opener, ctx))]
    return page(request, "advisor.html", db, mode=mode, chat=chat, suggestions=suggestions)


@app.post("/advisor")
def advisor_ask(request: Request, q: str = Form(""), mode: str = Form("short"), clear: str = Form("")):
    mode = "long" if mode == "long" else "short"
    store_ = dict(request.session.get("advisor", {}))
    if clear:
        store_[mode] = []
    elif q.strip():
        store_[mode] = (store_.get(mode, []) + [q.strip()[:200]])[-6:]
    request.session["advisor"] = store_
    return RedirectResponse(f"/advisor?mode={mode}#last", status_code=303)


@app.get("/rules")
def rules(request: Request):
    db = store.connect()
    L = live(db)
    examples = {"recovered": [], "kept_falling": []}
    f = DATA_DIR / "backtest" / "history_events.csv"
    if f.exists():
        ev = pd.read_csv(f)
        dips = ev[(ev["type"] == "dip") & ev["fwd_60"].notna()].sort_values("day_return")
        examples["recovered"] = dips[dips["fwd_60"] > 0.05].head(4).to_dict("records")
        examples["kept_falling"] = dips[dips["fwd_60"] < -0.05].head(4).to_dict("records")
    mine = ledger.my_trades(db)
    r = report()
    honest = r["versions"]["fixed_2017"]["trade_stats"] if r and "versions" in r else None
    return page(request, "rules.html", db, L=L, examples=examples, params=coordinator.live_params(), honest=honest,
                open_time=plan.local_time(date.today(), 9, 30), close_time=plan.local_time(date.today(), 16, 0),
                best=max(mine, key=lambda t: t["net_profit"]) if mine else None,
                worst=min(mine, key=lambda t: t["net_profit"]) if mine else None,
                base=r.get("history_base_rates") if r else None, ordinary=r.get("ordinary_days_20") if r else None)


# --- Shortlist and signals ----------------------------------------------------
def shortlist_rows(db, L: dict) -> list[dict]:
    if not L["day"]:
        return []
    params = coordinator.live_params()
    regime_code = L["state"]["regime"] if L["state"] else regime_agent.CHOPPY
    ideas = {i["ticker"]: i for i in store.rows(db, "SELECT * FROM ideas WHERE day = ?", (L["day"],))}
    vetoes = {v["ticker"]: v["reason"] for v in store.rows(db, "SELECT * FROM vetoes WHERE day = ?", (L["day"],))}
    out = []
    for sig in store.rows(db, "SELECT * FROM signals WHERE day = ? AND score IS NOT NULL ORDER BY score DESC", (L["day"],)):
        t, reasons = sig["ticker"], json.loads(sig["reasons"])
        if sig["decision"] == "AVOID" or not sig["atr"]:
            continue
        if t in ideas:
            i = ideas[t]
            row = {**i, "status": "Buy idea", "rank": 0, "why": i["reason"], "dont": "Skip it if " + i["dont"] + ".",
                   "plan": plan.buy_plan({**i, "name": coordinator.name_of(t)}) if i.get("buy_on") else None}
        else:
            stop, target = stop_and_target(sig["close"], sig["atr"], params.stop_mult, params.reward_to_risk)
            blocked = t in vetoes
            row = {"ticker": t, "score": sig["score"], "setup": sig["setup"], "ref_price": sig["close"],
                   "entry_low": sig["close"] - 0.5 * sig["atr"], "entry_high": sig["close"] + 0.5 * sig["atr"],
                   "stop": stop, "target": target, "amount": None,
                   "risk_level": coordinator.risk_level(sig["atr"] / sig["close"], regime_code),
                   "status": "Blocked" if blocked else "Watching", "rank": 1 if blocked else 2,
                   "why": " ".join(reasons[:3]),
                   "dont": ("Don’t invest now: " + vetoes[t]) if blocked else
                           "Don’t invest yet: there is no entry setup. It becomes an idea only if it breaks its "
                           "55-day high on strong volume, or turns up after a pullback, and passes the risk checks."}
        row["name"] = coordinator.name_of(t)
        out.append(row)
    out.sort(key=lambda r: (r["rank"], -r["score"]))
    return out[:10]


@app.get("/shortlist")
def shortlist(request: Request):
    db = store.connect()
    L = live(db)
    return page(request, "shortlist.html", db, L=L, rows=shortlist_rows(db, L))


@app.get("/signals")
def signals(request: Request):
    db = store.connect()
    L = live(db)
    rows = store.rows(db, "SELECT * FROM signals WHERE day = ? ORDER BY CASE decision WHEN 'INVEST' THEN 0 "
                          "WHEN 'WAIT' THEN 1 ELSE 2 END, score DESC", (L["day"],)) if L["day"] else []
    for r in rows:
        r["name"] = coordinator.name_of(r["ticker"])
    return page(request, "signals.html", db, L=L, rows=rows)


# --- Market history -----------------------------------------------------------
@app.get("/history")
def market_history(request: Request, ticker: str = "", span: str = "3y", event: str = "", kind: str = ""):
    db = store.connect()
    L = live(db)
    watch = [t for t in settings.get(db, "watchlist") if t in L["prices"]]
    ticker = ticker if ticker in watch else (watch[0] if watch else "")
    chart, events, detail, base = None, [], None, []
    if ticker:
        df = L["prices"][ticker]
        days = {"6m": 126, "3y": 756, "all": len(df)}.get(span, 756)
        view = df.iloc[-days:]
        all_events = history.find_events(df)
        base = history.base_rates(all_events)
        shown = all_events[all_events["date"] >= view.index[0]]
        events = shown.sort_values("date", ascending=False).to_dict("records")
        for e in events:
            e["day"] = e["date"].date().isoformat()
        markers = [{"date": e["day"], "kind": e["type"], "title": f"{e['day']}: {e['type'].replace('_', ' ')}",
                    "href": f"/history?ticker={ticker}&span={span}&event={e['day']}&kind={e['type']}#event"}
                   for e in events]
        chart = charts.line_chart([d.date().isoformat() for d in view.index],
                                  [(ticker, view["Close"].round(2).tolist())], "$", markers,
                                  title=f"{ticker} price with unusual days marked")
        if event:
            match = [e for e in events if e["day"] == event and (not kind or e["type"] == kind)] or \
                    [e for e in events if e["day"] == event]
            if match:
                detail = match[0]
                items = [n for n in news.news_on(db, ticker, event) if news.about(n, ticker)]
                recent = date.fromisoformat(event) > date.today() - timedelta(days=360)
                if not items and recent:
                    try:  # the free feed keeps about a year: fetch that day on demand
                        d = date.fromisoformat(event)
                        news.save_items(db, ticker, news._finnhub("company-news", symbol=ticker.replace("-", "."),
                                                                  **{"from": (d - timedelta(days=1)).isoformat(),
                                                                     "to": d.isoformat()}))
                        items = [n for n in news.news_on(db, ticker, event) if news.about(n, ticker)]
                    except RuntimeError:
                        pass
                detail["news"] = items[:8]
                detail["cause"] = news.label_cause(db, ticker, event)
                detail["too_old"] = not recent
    return page(request, "history.html", db, L=L, watch=watch, ticker=ticker, span=span, chart=chart,
                events=events, detail=detail, base=base, name=coordinator.name_of(ticker) if ticker else "")


# --- News ---------------------------------------------------------------------
@app.get("/news")
def news_feed(request: Request, ticker: str = "", importance: str = ""):
    db = store.connect()
    q, args = "SELECT * FROM news WHERE 1=1", []
    if ticker:
        q, args = q + " AND tickers LIKE ?", args + [f"%,{ticker},%"]
    if importance:
        q, args = q + " AND importance = ?", args + [importance]
    items = store.rows(db, q + " ORDER BY at DESC LIMIT 200", tuple(args))
    tickers = [r["ticker"] for r in store.rows(db, "SELECT DISTINCT ticker FROM news ORDER BY ticker")]
    return page(request, "news.html", db, items=items, tickers=tickers, ticker=ticker, importance=importance,
                events=news.upcoming(db, 30), refreshed=settings.get(db, "last_news_refresh"))


# --- Trades -------------------------------------------------------------------
@app.get("/trades")
def trades(request: Request, idea: int = 0):
    db = store.connect()
    L = live(db)
    pre = db.execute("SELECT * FROM ideas WHERE id = ?", (idea,)).fetchone() if idea else None
    closed = ledger.my_trades(db)
    return page(request, "trades.html", db, L=L, positions=position_rows(db, L), closed=closed,
                pre=dict(pre) if pre else None, today=date.today().isoformat(),
                exp=expectancy(ledger.my_trades(db, "active")), core=CORE_NAMES)


def _num(text: str) -> float | None:
    text = (text or "").replace(",", "").replace("$", "").replace("£", "").replace("%", "").strip()
    return float(text) if text else None


@app.post("/trades/open")
def trade_open(request: Request, symbol: str = Form(""), units: str = Form(""), price: str = Form(""),
               stop: str = Form(""), target: str = Form(""), pot: str = Form("active"), opened: str = Form(""),
               reason: str = Form(""), setup: str = Form(""), idea_id: str = Form("")):
    db = store.connect()
    try:
        u, p = _num(units), _num(price)
        if not symbol.strip() or not u or not p or u <= 0 or p <= 0:
            raise ValueError
        st, tg = _num(stop), _num(target)
    except ValueError:
        return back(request, "/trades", "Could not record that: check the ticker, units and price.", "bad")
    symbol = symbol.strip().upper()
    currency = "GBP" if symbol.endswith(".L") else "USD"
    pot = "core" if pot == "core" else "active"
    idea = db.execute("SELECT * FROM ideas WHERE id = ?", (int(idea_id),)).fetchone() if idea_id.isdigit() else None
    sell_by = None
    if pot == "active":
        start = date.fromisoformat(opened) if opened else date.today()
        if idea and idea["stop_dist"]:
            st = st or round(p - idea["stop_dist"], 2)
            tg = tg or round(p + idea["target_dist"], 2)
            sell_by = idea["sell_by"] if not opened or opened <= (idea["buy_on"] or "") else                 plan.add_trading_days(start, idea["max_hold"]).isoformat()
        else:
            sell_by = plan.add_trading_days(start, coordinator.live_params().max_hold).isoformat()
    ledger.open_position(db, symbol, u, p, live(db)["fx"], st, tg, pot, currency,
                         opened or None, reason.strip(), setup or None, sell_by)
    if idea_id.isdigit():
        db.execute("UPDATE ideas SET status = 'taken' WHERE id = ?", (int(idea_id),))
        db.commit()
    store.post(db, "You", "All", f"{symbol}: position recorded", f"{u:g} units at {p:,.2f}.")
    warn = "" if st or pot == "core" else " It has no stop-loss: set one on eToro."
    extra = (f" Stop-loss {st:,.2f}, take-profit {tg:,.2f}, sell by {sell_by} if neither is hit."
             if pot == "active" and st and tg and sell_by else "")
    return back(request, "/" if idea else "/trades", f"Recorded {symbol}.{extra}{warn}", "ok" if not warn else "warn")


@app.post("/trades/close")
def trade_close(request: Request, position_id: int = Form(...), price: str = Form(""), fees: str = Form(""),
                closed: str = Form("")):
    db = store.connect()
    try:
        p = _num(price)
        if not p or p <= 0:
            raise ValueError
        state = settings.get(db, "market_state") or {}
        out = ledger.close_position(db, position_id, p, live(db)["fx"], _num(fees) or 0.0, closed or None,
                                    state.get("regime_name"))
    except ValueError:
        return back(request, "/trades", "Could not close that: check the exit price.", "bad")
    store.post(db, "You", "All", f"{out['symbol']}: position closed", f"Profit £{out['net_profit']:,.2f}.")
    return back(request, "/trades", f"Closed {out['symbol']}: profit £{out['net_profit']:,.2f}.")


@app.post("/trades/import")
async def trade_import(request: Request, file: UploadFile):
    db = store.connect()
    folder = ROOT / "uploads"
    folder.mkdir(exist_ok=True)
    name = Path(file.filename or "upload.csv").name
    if Path(name).suffix.lower() not in (".csv", ".xlsx", ".tsv", ".txt"):
        return back(request, "/trades", "Upload a .csv or .xlsx file.", "bad")
    target = folder / name
    target.write_bytes(await file.read())
    added, notes = 0, []
    try:
        for sheet, rows in importer.read_tables(target).items():
            if importer.classify(rows) != "trades":
                continue
            found, problems = importer.parse_trades(rows)
            notes += problems[:3]
            for t in found:
                db.execute("INSERT INTO my_trades (symbol, side, opened, closed, open_rate, close_rate, units, amount, "
                           "net_profit, fees, stop_loss, take_profit, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (t["symbol"], t["side"], t["opened"], t["closed"], t["open_rate"], t["close_rate"],
                            t["units"], t["investment"], t["net_profit"], t["fees"], t["stop_loss"] or None,
                            t["take_profit"] or None, "Imported from " + name))
                added += 1
        db.commit()
    except Exception as e:
        return back(request, "/trades", f"Could not read that file ({type(e).__name__}).", "bad")
    text = f"Imported {added} closed trades from {name}." + (" Notes: " + " ".join(notes) if notes else "")
    return back(request, "/trades", text if added else "No closed trades were found in that file.", "ok" if added else "bad")


# --- Patterns, risk, log --------------------------------------------------------
def pattern_bars(findings: list[dict], groups: tuple[str, ...]):
    rows = [(f"{f['group']}: {f['value']}", f["first_part"]["avg_return"],
             f"{f['first_part']['n']} trades, {f['first_part']['win_rate']:.0f}% won; {f['verdict']}")
            for f in findings if f["group"] in groups and f["first_part"]["n"] >= 30]
    return charts.bars(sorted(rows, key=lambda r: -r[1]))


@app.get("/patterns")
def patterns(request: Request):
    db = store.connect()
    r = report()
    bt = r["versions"]["fixed_2017"] if r else None
    mine = ledger.my_trades(db, "active")
    own = pattern.analyse(mine, source="my trades")
    groups = ("setup", "market", "holding period", "weekday bought")
    return page(request, "patterns.html", db, bt=bt, own=own, exp=expectancy(mine),
                bt_bars=pattern_bars(bt["patterns"]["findings"], groups) if bt else None,
                own_bars=pattern_bars(own["findings"], groups) if own["trades"] else None)


@app.get("/risk")
def risk(request: Request):
    db = store.connect()
    L = live(db)
    s = settings.get_all(db)
    pot, lim = L["pot"], L["limits"]
    prev = db.execute("SELECT active_value FROM snapshots ORDER BY day DESC LIMIT 1 OFFSET 1").fetchone()
    day_move = pot["equity"] / prev["active_value"] - 1 if prev and prev["active_value"] else 0.0
    peak = max(s["active_peak"] or pot["equity"], pot["equity"])
    vetoes = store.rows(db, "SELECT * FROM vetoes ORDER BY id DESC LIMIT 60")
    biggest = max((ledger.value_gbp(p, L["last"].get(p["symbol"]), L["fx"]) for p in pot["positions"]), default=0.0)
    return page(request, "risk.html", db, L=L, pot=pot, lim=lim, day_move=day_move, peak=peak,
                drop=pot["equity"] / peak - 1 if peak else 0.0, vetoes=vetoes, biggest=biggest)


@app.get("/log")
def agent_log(request: Request, sender: str = ""):
    db = store.connect()
    senders = [r["sender"] for r in store.rows(db, "SELECT DISTINCT sender FROM messages ORDER BY sender")]
    return page(request, "log.html", db, messages=store.messages(db, 300, sender or None), senders=senders, sender=sender)


# --- Backtest report -------------------------------------------------------------
@app.get("/backtest")
def backtest(request: Request):
    db = store.connect()
    r, hold = report(), report("holdout")
    chart = active_chart = None
    f = DATA_DIR / "backtest" / "equity_tuning.csv"
    if r and f.exists():
        eq = pd.read_csv(f)
        dates = eq["date"].str[:10].tolist()
        chart = charts.line_chart(dates, [
            ("System", eq["system_fixed_2017"].tolist()), ("Lazy portfolio", eq["Lazy portfolio (monthly buys)"].tolist()),
            ("S&P 500 ETF", eq["S&P 500 ETF bought on day one"].tolist()),
            ("Core + cash", eq["85% core + 15% left in cash"].tolist())], "£", title="Whole account, after costs")
        active_chart = charts.line_chart(dates, [("2017 list", eq["active_fixed_2017"].tolist()),
                                                 ("Hand-picked", eq["active_hand_picked"].tolist())], "£",
                                         title="Active pot on its own")
    return page(request, "backtest.html", db, r=r, hold=hold, chart=chart, active_chart=active_chart,
                holdout_start=HOLDOUT_START)


# --- Settings and actions ----------------------------------------------------------
@app.get("/settings")
def settings_page(request: Request):
    db = store.connect()
    L = live(db)
    env = {k: bool(os.getenv(k, "").strip()) for k in
           ("FINNHUB_API_KEY", "ALPHAVANTAGE_API_KEY", "FRED_API_KEY", "CALLMEBOT_PHONE", "CALLMEBOT_APIKEY")}
    return page(request, "settings.html", db, L=L, env=env, known=WATCHLIST,
                refresh={k: settings.get(db, k) for k in ("last_price_refresh", "last_news_refresh", "last_daily_run")},
                versions={b: models.versions(b) for b in models.BOTS}, active={b: models.active(b) for b in models.BOTS},
                downtime=store.rows(db, "SELECT * FROM downtime ORDER BY id DESC LIMIT 10"),
                heartbeat=settings.get(db, "scheduler_heartbeat"), last_retrain=settings.get(db, "last_retrain"))


BOUNDS = {"core_pct": (0, 100), "risk_per_trade": (0.1, 2), "max_position": (1, 25), "max_invested": (5, 100),
          "daily_loss_limit": (0.5, 10), "kill_switch_drawdown": (2, 30)}


@app.post("/settings")
async def settings_save(request: Request):
    db = store.connect()
    form = await request.form()
    old = settings.get_all(db)
    try:
        new = {}
        for key, (lo, hi) in BOUNDS.items():
            v = _num(form.get(key, ""))
            if v is None or not lo <= v <= hi:
                raise ValueError(f"{key.replace('_', ' ')} must be between {lo} and {hi}.")
            new[key] = v / 100
        pot = _num(form.get("real_pot_size", ""))
        if pot is not None and pot <= 0:
            raise ValueError("Real-life pot size must be above zero, or left empty.")
        new["real_pot_size"] = pot
        new["earnings_skip_days"] = int(_num(form.get("earnings_skip_days", "2")) or 0)
        new["news_refresh_minutes"] = max(1, int(_num(form.get("news_refresh_minutes", "1")) or 1))
        day_watch = [t.strip().upper() for t in str(form.get("day_watchlist", "")).replace("\n", ",").split(",") if t.strip()]
        if day_watch:
            new["day_watchlist"] = list(dict.fromkeys(day_watch))[:20]
        new["fx_mode"] = "per_trade" if form.get("fx_mode") == "per_trade" else "once"
        new["alerts_enabled"] = form.get("alerts_enabled") == "on"
        watch = [t.strip().upper() for t in str(form.get("watchlist", "")).replace("\n", ",").split(",") if t.strip()]
        if not watch:
            raise ValueError("The watchlist cannot be empty.")
        new["watchlist"] = list(dict.fromkeys(watch))
        new["fed_days"] = sorted(d.strip() for d in str(form.get("fed_days", "")).replace("\n", ",").split(",")
                                 if d.strip() and date.fromisoformat(d.strip()))
    except ValueError as e:
        return back(request, "/settings", f"Not saved. {e}", "bad")
    note = ""
    if new["alerts_enabled"] and not alerts.configured():
        new["alerts_enabled"] = False
        note = " WhatsApp alerts stay off: CALLMEBOT_PHONE or CALLMEBOT_APIKEY is missing from .env."
    for k, v in new.items():
        settings.put(db, k, v)
    if (new["core_pct"], new["real_pot_size"], new["fx_mode"]) != (old["core_pct"], old["real_pot_size"], old["fx_mode"]):
        settings.put(db, "active_start_gbp", None)  # the active pot is re-sized from the new settings
        settings.put(db, "active_peak", None)
    store.post(db, "You", "All", "settings changed", {k: v for k, v in new.items() if old.get(k) != v})
    return back(request, "/settings", "Settings saved." + note)


@app.post("/actions/{name}")
async def action(request: Request, name: str):
    db = store.connect()
    form = await request.form()
    try:
        if name == "pause":
            now_paused = not settings.get(db, "paused")
            settings.put(db, "paused", now_paused)
            store.post(db, "You", "All", "pause switch", "Paused" if now_paused else "Resumed")
            return back(request, "/settings", "All new ideas are PAUSED." if now_paused else "Ideas are back on.")
        if name == "kill-reset":
            settings.put(db, "kill_switch_tripped", False)
            settings.put(db, "active_peak", live(db)["pot"]["equity"])
            store.post(db, "You", "Risk Manager", "kill switch", "Switched back on by hand.")
            return back(request, "/risk", "Kill switch reset. New ideas are allowed again.")
        if name == "run-daily":
            out = jobs.run_daily(db)
            return back(request, "/", f"Analysis done for {out['day']}: {len(out['ideas'])} ideas, {len(out['vetoes'])} vetoed.")
        if name == "run-news":
            out = jobs.run_news(db)
            text = f"News refreshed: {out['added']} new items." + (f" {len(out['errors'])} errors; see the Agent log." if out["errors"] else "")
            return back(request, "/news", text, "warn" if out["errors"] else "ok")
        if name == "run-accuracy":
            rep = jobs.run_accuracy(db)
            return back(request, "/accuracy", f"Accuracy report done. {rep['verdict']} WhatsApp: {rep['whatsapp'][1]}.")
        if name == "retrain":
            res = retrain.run(db, jobs.prices(db))
            return back(request, "/settings#models", " ".join(r["text"] for r in res))
        if name == "unpause":
            item = str(form.get("item", ""))
            kind, _, key = item.partition(":")
            store_key = "paused_bots" if kind == "bot" else "paused_setups"
            value = key if kind == "bot" else item
            current = [x for x in (settings.get(db, store_key) or []) if x != value]
            settings.put(db, store_key, current)
            store.post(db, "You", "All", "alerts switched back on", item)
            return back(request, request.headers.get("referer", "/settings"), f"{key or item} switched back on.")
        if name == "rollback":
            bot = str(form.get("bot", ""))
            v = models.rollback(bot)
            store.post(db, "You", "Retrainer", f"{bot}: rolled back", f"Now using {v}.")
            return back(request, "/settings#models", f"{bot} rolled back to {v}.")
        if name == "test-alert":
            ok, detail = alerts.send("Test message from your trading dashboard. WhatsApp alerts are working.")
            return back(request, "/settings", "Test message sent. Check WhatsApp." if ok else f"Not sent: {detail}.",
                        "ok" if ok else "bad")
        if name == "cash":
            v = _num(str(form.get("cash", "")))
            if v is None or v < 0:
                raise ValueError("Enter the cash balance in pounds.")
            acct = store.get_portfolio(db)
            start = v if form.get("reset_start") == "on" or not acct else acct["starting_balance"]
            store.set_account(db, v, start)
            return back(request, "/settings", f"Cash set to £{v:,.2f}.")
        if name == "password":
            if not security.check_password(db, str(form.get("current", ""))):
                raise ValueError("The current password is wrong.")
            security.set_password(db, str(form.get("new", "")))
            return back(request, "/settings", "Password changed.")
    except Exception as e:
        return back(request, request.headers.get("referer", "/settings"), f"That did not work. {str(e)[:200]}", "bad")
    return back(request, "/settings")


# --- Day trading -------------------------------------------------------------------------
UK = ZoneInfo("Europe/London")
NYZ = ZoneInfo("America/New_York")


def uk_time(day: str, time_ny: str) -> str:
    h, m = map(int, time_ny.split(":"))
    d = date.fromisoformat(day)
    return datetime(d.year, d.month, d.day, h, m, tzinfo=NYZ).astimezone(UK).strftime("%H:%M")


def todays_setup(db, now: datetime | None = None) -> dict:
    """Is today a day-trading day or a stay-out day, and why."""
    now = now or datetime.now(NYZ)
    ny = now.astimezone(NYZ)
    today = ny.date().isoformat()
    model = models.active("daytrade") or {}
    state = settings.get(db, "market_state") or {}
    try:
        evs = [e for e in econ.on_day(econ.load(), today)]
    except Exception:
        evs = []
    stay, notes = [], []
    if ny.weekday() >= 5:
        stay.append("The US market is closed today (weekend).")
    if not model.get("trade"):
        stay.append("The backtest found no day-trading setting that makes money after costs in your currency "
                    "(pounds: 0.75% conversion on each buy and each sell). Signals are tracked, never alerted.")
    if settings.get(db, "paused"):
        stay.append("Trading is paused in Settings.")
    if settings.get(db, "kill_switch_tripped"):
        stay.append("The kill switch is on.")
    if state.get("regime_name") == "stressed":
        stay.append("The market is stressed (high volatility or a deep fall): no new buys.")
    elif state.get("regime_name") == "choppy":
        notes.append("The market is choppy: expect more false breakouts.")
    high = [e for e in evs if e.get("risk") == "high"]
    policy = (model.get("config") or {}).get("events", "trade")
    for e in high:
        line = f"{e['title']} at {e['time_ny']} New York ({uk_time(today, e['time_ny'])} UK)."
        if policy == "skip":
            stay.append(line + " The backtest says to stay out on these days.")
        else:
            notes.append(line + f" No entries from 30 minutes before to 5 minutes after it"
                         + (" and half size all day." if policy == "half" else "."))
    notes += state.get("macro") or []
    verdict = "Stay-out day" if stay else "Day-trading day"
    return {"verdict": verdict, "stay": stay, "notes": notes, "events": evs, "model": model, "today": today,
            "state": state, "uk_times": {e["title"]: uk_time(today, e["time_ny"]) for e in evs}}


@app.get("/day")
def day_setup(request: Request):
    db = store.connect()
    t = todays_setup(db)
    watch = settings.get(db, "day_watch") or {}
    return page(request, "day.html", db, t=t, watch=watch, rules=day_live.RULES)


@app.get("/day/watchlist")
def day_watchlist(request: Request):
    db = store.connect()
    return page(request, "day_watchlist.html", db, watch=settings.get(db, "day_watch") or {},
                tickers=day_live.watchlist(db), market_open=day_live.market_open(datetime.now(timezone.utc)))


@app.get("/day/chart")
def day_chart(request: Request, ticker: str = "", day: str = ""):
    from app.agents import daytrade as dt
    from app.data import intraday
    db = store.connect()
    tickers = day_live.watchlist(db)
    ticker = ticker if ticker in tickers else tickers[0]
    data = intraday.load([ticker], "5m").get(ticker)
    chart, days, trades, snap = None, [], [], None
    if data is not None and len(data):
        prep = dt.prepare(data)
        days = sorted(prep["day"].unique())[-15:]
        day = day if day in days else days[-1]
        bars = prep[prep["day"] == day]
        times = [str(i)[:16] for i in bars.index]
        trades = store.rows(db, "SELECT 'signal' AS src, * FROM day_signals WHERE ticker = ? AND day = ?", (ticker, day)) + \
            store.rows(db, "SELECT 'alert' AS src, * FROM alert_log WHERE kind = 'day' AND ticker = ? AND day = ?", (ticker, day))
        series = [("Price", bars["Close"].round(2).tolist()), ("VWAP", bars["vwap"].round(2).tolist())]
        markers = []
        if trades:
            tr = trades[0]
            series += [("Stop", [round(tr["stop"], 2)] * len(times)), ("Target", [round(tr["target"], 2)] * len(times))]
            for x in trades:
                at = str(x.get("signal_time") or "")[:16]
                if at in times:
                    markers.append({"date": at, "kind": "gap_up", "title": f"{x['setup']} entry {x['entry']:,.2f}",
                                    "href": f"/day/chart?ticker={ticker}&day={day}"})
        chart = charts.line_chart(times, series, "$", markers, title=f"{ticker} on {day}", time_axis=True)
        snap = dt.snapshot(prep, day)
    return page(request, "day_chart.html", db, ticker=ticker, tickers=tickers, day=day, days=days, chart=chart,
                trades=trades, snap=snap)


@app.get("/day/calendar")
def day_calendar(request: Request):
    db = store.connect()
    today = date.today()
    try:
        evs = econ.upcoming(econ.load(), today, 45)
    except Exception:
        evs = []
    for e in evs:
        e["uk"] = uk_time(e["day"], e["time_ny"])
    return page(request, "day_calendar.html", db, events=evs, today=today.isoformat(),
                state=settings.get(db, "market_state") or {}, macro_report=report("macro"))


@app.get("/day/backtest")
def day_backtest(request: Request):
    db = store.connect()
    return page(request, "day_backtest.html", db, r=report("daytrade_tuning"), m=report("macro"),
                model=models.active("daytrade"))


@app.get("/day/trades")
def day_trades(request: Request):
    db = store.connect()
    rows = store.rows(db, "SELECT * FROM my_trades WHERE day_trade = 1 ORDER BY closed DESC")
    return page(request, "day_trades.html", db, rows=rows, st=day_trade_stats(rows), now=datetime.now().strftime("%Y-%m-%dT%H:%M"))


def day_trade_stats(rows: list[dict]) -> dict:
    if not rows:
        return {"n": 0, "win_rate": None, "expectancy": None, "expectancy_r": None, "total": 0.0, "avg_hold": None,
                "by_hour": [], "best_hour": None, "worst_hour": None}
    pnl = [r["net_profit"] for r in rows]
    holds, hours, rs = [], {}, []
    for r in rows:
        try:
            a, b = datetime.fromisoformat(r["opened"]), datetime.fromisoformat(r["closed"])
            holds.append((b - a).total_seconds() / 60)
            hours.setdefault(a.hour, []).append(r["net_profit"])
        except (TypeError, ValueError):
            pass
        if r.get("stop_loss") and r.get("open_rate") and r.get("units") and r["open_rate"] > r["stop_loss"]:
            risk = r["units"] * (r["open_rate"] - r["stop_loss"]) / (r.get("fx_open") or 1.3)
            rs.append(r["net_profit"] / risk if risk else None)
    by_hour = sorted(({"hour": h, "n": len(v), "avg": sum(v) / len(v), "win": sum(x > 0 for x in v) / len(v) * 100}
                      for h, v in hours.items()), key=lambda x: x["hour"])
    ranked = sorted(by_hour, key=lambda x: x["avg"])
    return {"n": len(rows), "win_rate": sum(p > 0 for p in pnl) / len(pnl) * 100, "expectancy": sum(pnl) / len(pnl),
            "expectancy_r": (sum(x for x in rs if x is not None) / len([x for x in rs if x is not None])) if any(x is not None for x in rs) else None,
            "total": sum(pnl), "avg_hold": sum(holds) / len(holds) if holds else None, "by_hour": by_hour,
            "best_hour": ranked[-1] if ranked else None, "worst_hour": ranked[0] if ranked else None}


@app.post("/day/trades")
def day_trade_add(request: Request, symbol: str = Form(""), opened: str = Form(""), closed: str = Form(""),
                  open_rate: str = Form(""), close_rate: str = Form(""), amount: str = Form(""),
                  net_profit: str = Form(""), stop: str = Form(""), setup: str = Form("")):
    db = store.connect()
    try:
        o, c, a, pnl = _num(open_rate), _num(close_rate), _num(amount), _num(net_profit)
        if not symbol.strip() or not opened or not closed or None in (o, c, a, pnl) or o <= 0 or a <= 0:
            raise ValueError
        datetime.fromisoformat(opened), datetime.fromisoformat(closed)
    except ValueError:
        return back(request, "/day/trades", "Not recorded: fill in the ticker, both times, prices, amount and profit.", "bad")
    fx = live(db)["fx"]
    db.execute("INSERT INTO my_trades (symbol, side, opened, closed, open_rate, close_rate, units, amount, net_profit, "
               "stop_loss, pot, currency, setup, fx_open, day_trade) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
               (symbol.strip().upper(), "BUY", opened, closed, o, c, a * fx / o, a, pnl, _num(stop), "active", "USD",
                setup or None, fx))
    db.commit()
    store.post(db, "You", "All", f"{symbol.upper()}: day trade recorded", f"£{pnl:+,.2f}")
    return back(request, "/day/trades", f"Recorded the {symbol.upper()} day trade.")


# --- Alerts and accuracy -----------------------------------------------------------------
@app.get("/alerts")
def alerts_page(request: Request, kind: str = ""):
    db = store.connect()
    q, args = "SELECT * FROM alert_log", ()
    if kind in ("swing", "day"):
        q, args = q + " WHERE kind = ?", (kind,)
    rows = store.rows(db, q + " ORDER BY id DESC LIMIT 200", args)
    setups = []
    for k, bot in (("swing", "swing"), ("day", "daytrade")):
        model = models.active(bot) or {}
        base = (model.get("alert") or {}) if bot == "swing" else (model.get("alert") or {}).get("setups", {})
        live_ = tracking.live_by_setup(db, k)
        for name in sorted(set(base) | set(live_)):
            b, l_ = base.get(name, {}), live_.get(name, {"n": 0, "wins": 0})
            setups.append({"kind": k, "setup": name, "n": l_["n"], "live_win": l_["wins"] / l_["n"] * 100 if l_["n"] else None,
                           "bt_win": b.get("win_rate"), "bt_exp": b.get("expectancy_r"), "threshold": b.get("confidence_threshold"),
                           "paused": f"{k}:{name}" in (settings.get(db, "paused_setups") or [])})
    sent = [r for r in rows if r["sent"]]
    done = [r for r in rows if r["result_r"] is not None]
    summary = {"logged": len(rows), "sent": len(sent), "scored": len(done),
               "win_rate": sum(r["result_r"] > 0 for r in done) / len(done) * 100 if done else None,
               "avg_r": sum(r["result_r"] for r in done) / len(done) if done else None}
    outbox = store.rows(db, "SELECT * FROM outbox ORDER BY id DESC LIMIT 30")
    return page(request, "alerts.html", db, rows=rows, setups=setups, summary=summary, outbox=outbox, kind=kind)


@app.get("/accuracy")
def accuracy_page(request: Request):
    db = store.connect()
    reps = [json.loads(r["body"]) for r in store.rows(db, "SELECT body FROM accuracy_reports ORDER BY id")]
    latest = reps[-1] if reps else None
    charts_by_bot = {}
    if len(reps) >= 2:
        for b in latest["bots"]:
            dates, live_vals, base_vals = [], [], []
            for rep in reps:
                row = next((x for x in rep["bots"] if x["bot"] == b["bot"]), None)
                if row and row["launch"]["rate"] is not None:
                    dates.append(rep["today"])
                    live_vals.append(round(row["launch"]["rate"], 1))
                    base_vals.append(round(row["backtest_rate"], 1) if row["backtest_rate"] is not None else None)
            if len(dates) >= 2:
                series = [("Live (since launch)", live_vals)] + ([("Backtest", base_vals)] if all(v is not None for v in base_vals) else [])
                charts_by_bot[b["bot"]] = charts.line_chart(dates, series, "", title=f"{b['name']} hit rate over time", suffix="%")
    return page(request, "accuracy.html", db, latest=latest, reps=reps, charts_by_bot=charts_by_bot,
                paused_bots=settings.get(db, "paused_bots") or [], min_trust=accuracy.MIN_TRUST)


@app.get("/guide")
def guide(request: Request):
    db = store.connect()
    f = ROOT / "GUIDE.md"
    text = f.read_text(encoding="utf-8") if f.exists() else "The guide has not been written yet."
    html = markdown.markdown(text, extensions=["tables", "fenced_code", "toc"])
    return page(request, "guide.html", db, html=html)
