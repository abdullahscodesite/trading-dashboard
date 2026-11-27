"""Day-trading backtest: your day-trading risk rules, costs on every trade,
and walk-forward testing.

Rules applied to every simulated day (the same as live):
  * risk at most 0.5% of the active pot per trade (less if the 10% position
    cap binds); real shares, no leverage, long only
  * at most 3 day trades a day
  * stop for the day after 2 losing trades or a loss of 1.5% of the active pot
  * no entries from 30 minutes before to 5 minutes after a high-risk event
  * everything is sold by 15:50 New York time

Costs per trade (both legs):
  * spread and slippage: Costs.pct_per_side on each buy and each sell
  * pound/dollar conversion: 0.75% on each buy and each sell when you trade
    from a GBP balance (eToro's fee for a UK "local currency account <> USD")
  * an optional $ commission per side (eToro's page says $1-2 "may apply";
    you see none, so it is $0 unless tested)
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from app.agents.daytrade import Config, passes


@dataclass(frozen=True)
class DayRules:
    risk_per_trade: float = 0.005
    max_trades: int = 3
    max_losses: int = 2
    day_loss: float = 0.015
    max_position: float = 0.10
    event_buffer_before: int = 30
    event_buffer_after: int = 5


@dataclass(frozen=True)
class DayCosts:
    side: float            # fraction per buy and per sell, conversion included
    commission_usd: float = 0.0
    name: str = ""


def cost_sets(spread: float = 0.001, fx_fee: float = 0.0075) -> dict[str, DayCosts]:
    return {"GBP": DayCosts(spread + fx_fee, 0.0, "GBP balance (0.75% conversion on each buy and sell)"),
            "USD": DayCosts(spread, 0.0, "USD balance (converted once)")}


def event_windows(events: list[dict], rules: DayRules) -> dict[str, list[tuple[datetime, datetime]]]:
    out: dict[str, list] = {}
    for e in events:
        h, m = map(int, e["time_ny"].split(":"))
        at = datetime.fromisoformat(e["day"]).replace(hour=h, minute=m)
        out.setdefault(e["day"], []).append((at - timedelta(minutes=rules.event_buffer_before),
                                             at + timedelta(minutes=rules.event_buffer_after)))
    return out


def apply_rules(trades: pd.DataFrame, pot: float, fx: float | dict, costs: DayCosts, rules: DayRules = DayRules(),
                event_days: set[str] | None = None, policy: str = "trade",
                windows: dict[str, list] | None = None) -> pd.DataFrame:
    """Walk through the day in time order and admit trades the rules allow.
    `pot` is in pounds; `fx` is dollars per pound (one number, or by day)."""
    if trades.empty:
        return trades.assign(pnl=[], r_net=[], size_mult=[])
    keep = []
    event_days = event_days or set()
    for day, g in trades.sort_values(["entry_time", "ticker"]).groupby("day", sort=True):
        mult = 1.0
        if day in event_days:
            if policy == "skip":
                continue
            mult = 0.5 if policy == "half" else 1.0
        rate = fx.get(day, np.nan) if isinstance(fx, dict) else fx
        if not np.isfinite(rate):
            rate = float(np.nanmean(list(fx.values()))) if isinstance(fx, dict) else 1.3
        taken: list[dict] = []
        for row in g.itertuples(index=False):
            if len(taken) >= rules.max_trades:
                break
            if windows and any(a <= row.entry_time <= b for a, b in windows.get(day, [])):
                continue
            done = [t for t in taken if t["exit_time"] <= row.entry_time]
            if sum(t["pnl"] < 0 for t in done) >= rules.max_losses or sum(t["pnl"] for t in done) <= -rules.day_loss * pot:
                break
            if any(t["ticker"] == row.ticker and t["exit_time"] > row.entry_time for t in taken):
                continue
            risk_gbp = rules.risk_per_trade * pot * mult
            per_share = row.entry - row.stop
            shares = min(risk_gbp * rate / per_share, rules.max_position * pot * mult * rate / row.entry)
            pnl_usd = shares * (row.exit * (1 - costs.side) - row.entry * (1 + costs.side)) - 2 * costs.commission_usd
            pnl = pnl_usd / rate
            planned = shares * per_share / rate
            cost = (shares * (row.entry + row.exit) * costs.side + 2 * costs.commission_usd) / rate
            taken.append({**row._asdict(), "shares": shares, "amount": shares * row.entry / rate, "pnl": pnl,
                          "r_net": pnl / planned, "cost_r": cost / planned, "size_mult": mult, "fx": rate})
        keep += taken
    return pd.DataFrame(keep)


def stats(t: pd.DataFrame, pot: float, sessions: int | None = None) -> dict:
    if t is None or t.empty:
        return {"trades": 0, "win_rate": None, "expectancy_r": None, "expectancy_gbp": None, "total_gbp": 0.0,
                "total_pct": 0.0, "max_drawdown_pct": 0.0, "avg_hold_min": None, "sessions": sessions,
                "trading_days": 0}
    daily = t.groupby("day")["pnl"].sum()
    eq = np.concatenate([[0.0], daily.cumsum().to_numpy()])
    dd = float((eq - np.maximum.accumulate(eq)).min() / pot * 100)
    hold = (pd.to_datetime(t["exit_time"]) - pd.to_datetime(t["entry_time"])).dt.total_seconds() / 60
    return {"trades": int(len(t)), "win_rate": float((t["pnl"] > 0).mean() * 100),
            "expectancy_r": float(t["r_net"].mean()), "expectancy_gbp": float(t["pnl"].mean()),
            "total_gbp": float(t["pnl"].sum()), "total_pct": float(t["pnl"].sum() / pot * 100),
            "max_drawdown_pct": dd, "avg_hold_min": float(hold.mean()), "sessions": sessions,
            "trading_days": int(t["day"].nunique()), "avg_cost_r": float(t["cost_r"].mean()),
            "gross_expectancy_r": float((t["r_net"] + t["cost_r"]).mean())}


def by_hour(t: pd.DataFrame) -> list[dict]:
    if t is None or t.empty:
        return []
    h = pd.to_datetime(t["entry_time"]).dt.hour
    out = []
    for hour, g in t.groupby(h):
        out.append({"hour_ny": int(hour), "trades": int(len(g)), "win_rate": float((g["pnl"] > 0).mean() * 100),
                    "expectancy_r": float(g["r_net"].mean())})
    return out


def grid(setups: tuple[str, ...], stop_modes=("range",), rs=(1.5, 2.0, 3.0), **fixed) -> list[Config]:
    return [Config(setup=s, stop_mode=m, r=r, **fixed) for s in setups for m in stop_modes for r in rs]


def run_config(cands: pd.DataFrame, cfg: Config, days: list[str], pot: float, fx, costs: DayCosts, rules: DayRules,
               event_days: set[str], windows: dict, macro_ok: dict | None) -> pd.DataFrame:
    sub = cands[cands["day"].isin(days)]
    sub = sub[passes(sub, cfg, macro_ok)]
    return apply_rules(sub, pot, fx, costs, rules, event_days, cfg.events, windows)


def walk_forward(cands: pd.DataFrame, configs: list[Config], days: list[str], pot: float, fx, costs: DayCosts,
                 rules: DayRules = DayRules(), event_days: set[str] | None = None, windows: dict | None = None,
                 macro_ok: dict | None = None, train: int = 120, test: int = 20, min_trades: int = 20,
                 allow_stay_out: bool = True) -> tuple[pd.DataFrame, list[dict]]:
    """Every `test` sessions: pick the config with the best training score
    (average R after costs x square root of the number of trades) over the
    previous `train` sessions, then trade the next `test` sessions with it.
    With `allow_stay_out`, a window whose best training expectancy is not
    above zero is not traded at all (the "do nothing" choice)."""
    event_days = event_days or set()
    out, log = [], []
    by_cfg_cache: dict[Config, pd.DataFrame] = {}
    for start in range(train, len(days), test):
        tr_days, te_days = days[start - train:start], days[start:start + test]
        best, best_score, best_exp = None, -np.inf, None
        for cfg in configs:
            if cfg not in by_cfg_cache:
                sub = cands[passes(cands, cfg, macro_ok)]
                by_cfg_cache[cfg] = sub
            sub = by_cfg_cache[cfg]
            t = apply_rules(sub[sub["day"].isin(tr_days)], pot, fx, costs, rules, event_days, cfg.events, windows)
            if len(t) < min_trades:
                continue
            exp = float(t["r_net"].mean())
            score = exp * np.sqrt(len(t))
            if score > best_score:
                best, best_score, best_exp = cfg, score, exp
        stay_out = best is None or (allow_stay_out and best_exp <= 0)
        log.append({"from": te_days[0], "to": te_days[-1], "config": None if stay_out else best.label(),
                    "train_expectancy_r": None if best_exp is None else round(best_exp, 3), "stay_out": stay_out})
        if stay_out:
            continue
        sub = by_cfg_cache[best]
        t = apply_rules(sub[sub["day"].isin(te_days)], pot, fx, costs, rules, event_days, best.events, windows)
        if len(t):
            out.append(t.assign(config=best.label()))
    return (pd.concat(out, ignore_index=True) if out else pd.DataFrame()), log


def with_fixed(configs: list[Config], **changes) -> list[Config]:
    return [replace(c, **changes) for c in configs]


def monte_carlo_days(trades: pd.DataFrame, pot: float, runs: int = 2000, seed: int = 11) -> dict:
    """Resample whole trading days (keeps the daily rules intact) to see the
    range of outcomes over the same number of days."""
    if trades is None or trades.empty or trades["day"].nunique() < 5:
        return {"runs": 0}
    daily = trades.groupby("day")["pnl"].sum().to_numpy() / pot
    rng = np.random.default_rng(seed)
    totals, dds = [], []
    for _ in range(runs):
        s = rng.choice(daily, size=len(daily), replace=True)
        eq = np.concatenate([[0.0], np.cumsum(s)])
        totals.append(eq[-1])
        dds.append((eq - np.maximum.accumulate(eq)).min())
    totals, dds = np.array(totals) * 100, np.array(dds) * 100
    return {"runs": runs, "days": int(len(daily)), "median_total_pct": float(np.median(totals)),
            "poor_case_total_pct": float(np.percentile(totals, 5)), "good_case_total_pct": float(np.percentile(totals, 95)),
            "chance_of_loss_pct": float((totals < 0).mean() * 100),
            "chance_beats_doing_nothing_pct": float((totals > 0).mean() * 100),
            "bad_case_drawdown_pct": float(np.percentile(dds, 5))}
