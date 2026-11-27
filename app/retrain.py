"""Retraining every 4 trading days, with walk-forward testing.

For each retrainable bot:
  1. The newest TEST window is set aside: the last 60 trading days (swing)
     or the last 10 sessions (day trading).
  2. A challenger is tuned on the window just before it (rolling: the most
     recent 504 trading days / 120 sessions), skipping the held-out year
     (swing) or the held-out 10 sessions (day trading). Never trained on.
  3. The current version and the challenger are both scored on the test
     window, which neither has seen (the current version was trained before
     it, because training always stops where the test window starts).
  4. The challenger takes over only if it is clearly better after costs:
     its average daily result is higher by more than one standard error of
     the difference (so a lucky few days do not count). Otherwise the
     current version stays and the reason is logged.
Every challenger is saved as a version, switched on or not.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date

import numpy as np
import pandas as pd

from app import models, store
from app.config import DATA_DIR, FX_TICKER, HOLDOUT_END, LIMITS, in_holdout, in_intraday_holdout

SWING_TEST, SWING_TRAIN = 60, 504
DAY_TEST, DAY_TRAIN = 10, 120


def clearly_better(new: np.ndarray, old: np.ndarray) -> tuple[bool, str]:
    """Paired comparison of daily results (same days, same order)."""
    if len(new) < 5:
        return False, f"only {len(new)} test days"
    d = np.asarray(new, float) - np.asarray(old, float)
    se = d.std(ddof=1) / np.sqrt(len(d)) if len(d) > 1 else np.inf
    if d.mean() <= 0:
        return False, f"the challenger did not do better (difference {d.mean():+.4f} a day)"
    if se > 0 and d.mean() / se <= 1.0:
        return False, f"the challenger was better by {d.mean():+.4f} a day, but within the noise (t = {d.mean() / se:.2f})"
    return True, f"the challenger was better by {d.mean():+.4f} a day (t = {d.mean() / se if se else float('inf'):.2f})"


# --- swing -----------------------------------------------------------------------------
def swing_params(version: dict | None):
    from app.backtest.engine import Params
    from app.agents.coordinator import DEFAULT_PARAMS
    return Params(**version["params"]) if version else DEFAULT_PARAMS


def ensure_swing_v1() -> dict:
    """The first version: the settings the 13 Nov walk-forward backtest chose."""
    v = models.active("swing")
    if v:
        return v
    from app.agents.coordinator import live_params
    p = live_params()
    body = {"params": asdict(p), "trained_until": "2025-11-13", "alert": swing_alert_numbers()}
    return models.save("swing", body, "first version: the last walk-forward choice of the backtest", activate=True)


def swing_alert_numbers(path=None) -> dict:
    """Per-setup win rate and expectancy after costs (GBP) from the backtest trades,
    plus the score threshold above which trades had positive expectancy."""
    f = path or DATA_DIR / "backtest" / "trades_tuning_fixed_2017.csv"
    if not f.exists():
        return {}
    t = pd.read_csv(f)
    t = t[t["exit_reason"] != "still open at end of test"]
    out = {}
    for setup, g in t.groupby("setup"):
        out[setup] = {"trades": int(len(g)), "win_rate": float((g["net_profit"] > 0).mean() * 100),
                      "expectancy_r": float(g["r_multiple"].mean()),
                      "confidence_threshold": threshold(g["score"].to_numpy(), g["r_multiple"].to_numpy())}
    return out


def threshold(conf: np.ndarray, r: np.ndarray, min_trades: int = 30) -> float | None:
    """The lowest confidence above which the backtest trades made money after
    costs (with at least `min_trades` of them). None: no level works."""
    for c in sorted(set(np.round(conf[np.isfinite(conf)], 0))):
        sel = conf >= c
        if sel.sum() >= min_trades and r[sel].mean() > 0:
            return float(c)
    return None


def retrain_swing(db, prices: dict) -> dict:
    from app.backtest.engine import GRID, build_panel, simulate
    from app.watchlist import WATCHLIST
    champion = ensure_swing_v1()
    tickers = [t for t in WATCHLIST if t in prices]
    new_days = [d for d in prices["SPY"].index if d.date().isoformat() > HOLDOUT_END]
    if len(new_days) < SWING_TEST:
        return _log(db, "swing", False, f"Kept {champion['version']}: only {len(new_days)} trading days of new data since "
                    f"the held-out year ended on {HOLDOUT_END}; a fair test needs {SWING_TEST}.")
    panel = build_panel(prices, tickers)
    fx = prices[FX_TICKER]["Close"].reindex(panel.dates, method="ffill").to_numpy(dtype=float)
    n = len(panel.dates)
    test0 = n - SWING_TEST
    ok_days = [i for i in range(test0) if not in_holdout(panel.dates[i].date().isoformat())][-SWING_TRAIN:]
    segments = _runs(ok_days)
    usd0 = LIMITS.active_pot * fx[test0]
    from app import settings
    costs, limits = settings.costs(db), settings.limits(db)

    def daily_returns(params, segs) -> np.ndarray:
        out = []
        for a, b in segs:
            r = simulate(panel, a, b, params, limits, costs, usd0)
            eq = np.concatenate([[usd0], r.equity])
            out.append(np.diff(eq) / eq[:-1])
        return np.concatenate(out) if out else np.array([])

    best, best_score = None, -np.inf
    for g in GRID:
        r = daily_returns(g, segments)
        s = r.mean() / r.std(ddof=1) * np.sqrt(252) if len(r) > 1 and r.std() > 0 else -np.inf
        if s > best_score:
            best, best_score = g, s
    old = daily_returns(swing_params(champion), [(test0, n - 1)])
    new = daily_returns(best, [(test0, n - 1)])
    better, why = clearly_better(new, old)
    body = {"params": asdict(best), "trained_until": panel.dates[test0 - 1].date().isoformat(),
            "train_sharpe": float(best_score), "test_from": panel.dates[test0].date().isoformat(),
            "test_return_challenger": float(np.prod(1 + new) - 1), "test_return_current": float(np.prod(1 + old) - 1),
            "alert": champion.get("alert", {})}
    v = models.save("swing", body, why, activate=better)
    return _log(db, "swing", better, f"{'Switched to' if better else 'Kept ' + champion['version'] + ';'} "
                f"{v['version'] if better else 'challenger ' + v['version'] + ' saved but not used'}: {why}.")


def _runs(idx: list[int]) -> list[tuple[int, int]]:
    """[3,4,5,9,10] -> [(3,5),(9,10)]: contiguous stretches (the holdout splits them)."""
    out = []
    for i in idx:
        if out and i == out[-1][1] + 1:
            out[-1] = (out[-1][0], i)
        else:
            out.append((i, i))
    return [(a, b) for a, b in out if b - a >= 20]


# --- day trading ---------------------------------------------------------------------
def day_config(version: dict | None):
    from app.agents.daytrade import Config
    return Config(**version["config"]) if version else None


def ensure_day_v1() -> dict | None:
    v = models.active("daytrade")
    if v:
        return v
    f = DATA_DIR / "backtest" / "report_daytrade_tuning.json"
    if not f.exists():
        return None
    rep = json.loads(f.read_text())["datasets"]["1h"]
    windows = [w for w in rep["final"]["GBP"]["windows"] if not w["stay_out"]]
    body = day_alert_body(rep, interval="1h")
    # `config` is always tracked live (every signal is logged and scored);
    # `trade` says whether the backtest found it worth trading after costs.
    body["trade"] = bool(windows)
    note = ("first version: the backtest stayed out of every window in GBP (no setting made money after costs), "
            "so signals are tracked but never alerted" if not windows else
            "first version: the last walk-forward choice of the day-trading backtest")
    return models.save("daytrade", body, note, activate=True)


def day_alert_body(report_1h: dict, interval: str) -> dict:
    """Config of the last traded walk-forward window plus per-setup alert numbers."""
    from app.agents.daytrade import Config
    f = DATA_DIR / "backtest" / f"daytrade_trades_{interval}_GBP.csv"
    trades = pd.read_csv(f) if f.exists() else pd.DataFrame()
    # the setting the always-trading walk-forward used in its newest window
    last = trades["config"].iloc[-1] if not trades.empty else None
    cfg = None
    if last is not None and not trades.empty:
        row = trades[trades["config"] == last].iloc[-1]
        cfg = asdict(Config(setup=row["setup"], stop_mode=row["stop_mode"], r=float(row["r"]),
                            events=report_1h.get("event_policy", "trade")))
        cfg.update(_filters_from_label(last))
    return {"interval": interval, "config": cfg, "alert": day_alert_numbers(trades),
            "trained_until": report_1h["to"]}


def _filters_from_label(label: str) -> dict:
    out = {}
    for part in label.split(", "):
        if part.startswith("rel. volume >= "):
            out["rvol_min"] = float(part.split(">= ")[1])
        elif part.startswith("gap >= "):
            out["gap_min"] = float(part.split(">= ")[1].rstrip("%")) / 100
        elif part == "above VWAP":
            out["above_vwap"] = True
        elif part == "above pre-market high":
            out["above_pmh"] = True
        elif part.startswith("macro: "):
            out["macro"] = part[7:]
        elif part.startswith("event days: "):
            out["events"] = part[12:]
    return out


def confidence(rvol: float | None, gap: float | None, table: dict | None) -> float:
    """A day signal's confidence: the backtest win rate of trades with similar
    relative volume and gap direction (0-100). 50 when there is no table."""
    if not table:
        return 50.0
    key = f"{_rvol_bucket(rvol)}|{'up' if (gap or 0) > 0 else 'down'}"
    cell = table.get(key)
    return float(cell["win_rate"]) if cell and cell["trades"] >= 10 else float(table.get("all", {}).get("win_rate", 50.0))


def _rvol_bucket(rv: float | None) -> str:
    if rv is None or not np.isfinite(rv):
        return "unknown"
    return "low" if rv < 0.8 else "normal" if rv < 1.5 else "high"


def day_alert_numbers(trades: pd.DataFrame) -> dict:
    if trades.empty:
        return {}
    t = trades.copy()
    t["bucket"] = [f"{_rvol_bucket(r)}|{'up' if (g if np.isfinite(g) else 0) > 0 else 'down'}"
                   for r, g in zip(t["rvol"], t["gap"].fillna(0))]
    table = {"all": {"trades": int(len(t)), "win_rate": float((t["pnl"] > 0).mean() * 100)}}
    for k, g in t.groupby("bucket"):
        table[k] = {"trades": int(len(g)), "win_rate": float((g["pnl"] > 0).mean() * 100)}
    conf = np.array([confidence(r, g, table) for r, g in zip(t["rvol"], t["gap"])])
    out = {"confidence_table": table, "setups": {}}
    for setup, g in t.groupby("setup"):
        sel = t["setup"] == setup
        out["setups"][setup] = {"trades": int(len(g)), "win_rate": float((g["pnl"] > 0).mean() * 100),
                                "expectancy_r": float(g["r_net"].mean()),
                                "confidence_threshold": threshold(conf[sel.to_numpy()], g["r_net"].to_numpy(), 20)}
    return out


def retrain_day(db) -> dict:
    from app.agents import daytrade as dt
    from app.backtest import intraday as bt
    from app.data import events as ev, intraday
    from app.watchlist import WATCHLIST
    champion = ensure_day_v1()
    if champion is None:
        return _log(db, "daytrade", False, "No day-trading backtest yet, so there is nothing to retrain.")
    interval = champion.get("interval", "1h")
    data = intraday.load(list(WATCHLIST), interval)
    cands = pd.concat([dt.candidates(dt.prepare(df), t) for t, df in data.items()], ignore_index=True)
    cands["entry_time"], cands["exit_time"] = pd.to_datetime(cands["entry_time"]), pd.to_datetime(cands["exit_time"])
    days = [d for d in sorted(cands["day"].unique()) if not in_intraday_holdout(d)]
    if len(days) < DAY_TRAIN + DAY_TEST:
        return _log(db, "daytrade", False, f"Kept {champion['version']}: only {len(days)} sessions of data.")
    test_days, train_days = days[-DAY_TEST:], days[-DAY_TEST - DAY_TRAIN:-DAY_TEST]
    events = [e for e in ev.load() if e.get("risk") == "high"]
    windows, event_days = bt.event_windows(events, bt.DayRules()), {e["day"] for e in events}
    from app.data import prices as price_data
    fxs = price_data.load([FX_TICKER]).get(FX_TICKER)
    fx = {d.date().isoformat(): float(v) for d, v in fxs["Close"].items()} if fxs is not None else 1.3
    from app import settings
    costs = bt.cost_sets()["GBP" if settings.get(db, "fx_mode") == "per_trade" else "USD"]
    setups = dt.setups_for(60 if interval == "1h" else 5)
    base = champion["config"] or {}
    grid = bt.with_fixed(bt.grid(setups, stop_modes=("range", "atr")),
                         rvol_min=base.get("rvol_min", 0.0), gap_min=base.get("gap_min"),
                         above_vwap=base.get("above_vwap", False), above_pmh=base.get("above_pmh", False),
                         events=base.get("events", "trade"))
    best, best_score = None, -np.inf
    for cfg in grid:
        t = bt.run_config(cands, cfg, train_days, LIMITS.active_pot, fx, costs, bt.DayRules(), event_days, windows, None)
        if len(t) >= 20 and t["r_net"].mean() * np.sqrt(len(t)) > best_score:
            best, best_score = cfg, t["r_net"].mean() * np.sqrt(len(t))

    def daily(cfg) -> np.ndarray:
        if cfg is None:
            return np.zeros(len(test_days))
        t = bt.run_config(cands, cfg, test_days, LIMITS.active_pot, fx, costs, bt.DayRules(), event_days, windows, None)
        s = t.groupby("day")["pnl"].sum() if len(t) else pd.Series(dtype=float)
        return np.array([s.get(d, 0.0) for d in test_days]) / LIMITS.active_pot

    if best is None:
        return _log(db, "daytrade", False, f"Kept {champion['version']}: no setting had 20+ training trades.")
    # a version that stays out earns nothing: the challenger must beat doing nothing
    old, new = daily(day_config(champion) if champion.get("trade", True) else None), daily(best)
    better, why = clearly_better(new, old)
    train_t = bt.run_config(cands, best, train_days, LIMITS.active_pot, fx, costs, bt.DayRules(), event_days, windows, None)
    if train_t["r_net"].mean() <= 0:
        better, why = False, f"even the best setting lost money after costs in training ({train_t['r_net'].mean():+.3f}R a trade)"
    body = {"interval": interval, "config": asdict(best), "alert": day_alert_numbers(train_t.assign(config=best.label())),
            "trade": bool(train_t["r_net"].mean() > 0), "trained_until": train_days[-1], "test_from": test_days[0],
            "test_return_challenger_pct": float(new.sum() * 100), "test_return_current_pct": float(old.sum() * 100)}
    v = models.save("daytrade", body, why, activate=better)
    return _log(db, "daytrade", better, f"{'Switched to ' + v['version'] if better else 'Kept ' + champion['version'] + '; challenger ' + v['version'] + ' saved but not used'}: {why}.")


def _log(db, bot: str, switched: bool, text: str) -> dict:
    store.post(db, "Retrainer", "You", f"{bot}: {'new version' if switched else 'no change'}", text)
    return {"bot": bot, "switched": switched, "text": text, "at": store.now()}


def due(db, today: date) -> bool:
    """Every 4 trading days."""
    from app import settings
    from app.freshness import trading_days_between
    last = settings.get(db, "last_retrain")
    return not last or trading_days_between(last["day"], today.isoformat()) >= 4


def run(db, prices: dict, today: date | None = None) -> list[dict]:
    from app import settings
    today = today or date.today()
    out = []
    for name, fn in (("swing", lambda: retrain_swing(db, prices)), ("daytrade", lambda: retrain_day(db))):
        try:
            out.append(fn())
        except Exception as e:  # one bot failing must not stop the other
            out.append(_log(db, name, False, f"Retraining failed ({type(e).__name__}: {str(e)[:150]}); kept the current version."))
    settings.put(db, "last_retrain", {"day": today.isoformat(), "results": out})
    return out
