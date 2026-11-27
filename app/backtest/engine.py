"""Backtest engine: replays history one day at a time.

No look-ahead: a signal seen at the close of one day is traded at the open
of the next day. Stops and targets are checked against each day's range;
if both could have been hit on the same day, the stop is assumed first.
A price gap through the stop is filled at the (worse) opening price.
Costs, including currency conversion, are charged on every buy and sell.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product
from typing import Callable

import numpy as np
import pandas as pd

from app.agents import quant, regime as regime_agent
from app.agents.regime import NAMES as REGIME_NAMES
from app.agents.risk import size_position, stop_and_target
from app.config import Costs, Limits
from app.data.earnings import near_earnings


@dataclass(frozen=True)
class Params:
    stop_mult: float = 2.0        # stop distance, in ATRs
    reward_to_risk: float = 2.0   # target distance as a multiple of the stop distance
    max_hold: int = 20            # trading days before a time exit
    setups: str = "both"          # 'pullback', 'breakout' or 'both'


GRID = [Params(s, r, h, k) for s, r, h, k in
        product((1.5, 2.0, 2.5), (2.0, 3.0), (10, 20, 30), ("pullback", "breakout", "both"))]


@dataclass
class Panel:
    """Prices and signals as day-by-ticker tables."""
    dates: pd.DatetimeIndex
    tickers: list[str]
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    atr: np.ndarray
    score: np.ndarray
    pullback: np.ndarray
    breakout: np.ndarray
    regime: np.ndarray
    market_ok: np.ndarray | None = None   # per day: SPY above its 200-day average
    earnings: np.ndarray | None = None    # day by ticker: earnings report within 2 days


@dataclass
class Result:
    dates: pd.DatetimeIndex
    equity: np.ndarray
    exposure: np.ndarray
    trades: list[dict] = field(default_factory=list)
    vetoes: dict[str, int] = field(default_factory=dict)
    kills: list[str] = field(default_factory=list)


def build_panel(prices: dict[str, pd.DataFrame], tickers: list[str], market: str = "SPY",
                earnings: dict[str, list[str]] | None = None, skip_days: int = 2,
                allow: pd.Series | None = None) -> Panel:
    """`allow`: optional True/False per date (the macro filters); False days get no new buys."""
    panel = _build_panel(prices, tickers, market, earnings, skip_days)
    if allow is not None:
        panel.market_ok = panel.market_ok & allow.reindex(panel.dates).fillna(True).to_numpy(dtype=bool)
    return panel


def _build_panel(prices: dict[str, pd.DataFrame], tickers: list[str], market: str = "SPY",
                 earnings: dict[str, list[str]] | None = None, skip_days: int = 2) -> Panel:
    dates = prices[market].index
    cols = {k: [] for k in ("open", "high", "low", "close", "atr", "score", "pullback", "breakout")}
    for t in tickers:
        df = prices[t]
        ind = quant.indicators(df).reindex(dates)
        px = df.reindex(dates)
        for k, s in (("open", px["Open"]), ("high", px["High"]), ("low", px["Low"]), ("close", px["Close"]),
                     ("atr", ind["atr"]), ("score", ind["score"])):
            cols[k].append(s.to_numpy(dtype=float))
        cols["pullback"].append(ind["setup_pullback"].fillna(False).to_numpy(dtype=bool))
        cols["breakout"].append(ind["setup_breakout"].fillna(False).to_numpy(dtype=bool))
    reg = regime_agent.classify(prices[market])
    market_ok = (prices[market]["Close"] > reg["sma200"]).to_numpy(dtype=bool)
    near = None
    if earnings is not None:
        near = np.column_stack([near_earnings(dates, earnings.get(t, []), skip_days) for t in tickers])
    return Panel(dates, list(tickers), regime=reg["regime"].to_numpy(dtype=int), market_ok=market_ok,
                 earnings=near, **{k: np.column_stack(v) for k, v in cols.items()})


def simulate(panel: Panel, start: int, end: int, params: Params | Callable[[int], Params],
             limits: Limits, costs: Costs, cash0: float | None = None) -> Result:
    """`cash0` is the pot being traded. All percentage limits apply to it."""
    get = params if callable(params) else (lambda i: params)
    cash = limits.start_balance if cash0 is None else cash0
    positions: dict[int, dict] = {}
    trades: list[dict] = []
    vetoes: dict[str, int] = {}
    kills: list[str] = []
    n = end - start + 1
    equity, exposure = np.empty(n), np.empty(n)
    prev_equity, peak, blocked, killed_until = cash, cash, False, -1

    def veto(reason: str, count: int = 1) -> None:
        vetoes[reason] = vetoes.get(reason, 0) + count

    def close_position(j: int, i: int, price: float, reason: str) -> None:
        nonlocal cash
        p = positions.pop(j)
        proceeds = p["units"] * price * (1 - costs.side) - costs.commission
        cash += proceeds
        pnl = proceeds - p["cost"]
        trades.append({
            "symbol": panel.tickers[j], "setup": p["setup"], "regime": REGIME_NAMES[p["regime"]],
            "opened": panel.dates[p["i"]].date().isoformat(), "closed": panel.dates[i].date().isoformat(),
            "hold_days": i - p["i"], "entry": p["entry"], "exit": price, "stop": p["stop"],
            "target": p["target"], "units": p["units"], "amount": p["cost"], "score": p["score"],
            "net_profit": pnl, "return_pct": pnl / p["cost"] * 100,
            "r_multiple": pnl / p["risk"], "account_return": pnl / p["equity"], "exit_reason": reason,
        })

    for i in range(start, end + 1):
        o, h, l, c = panel.open[i], panel.high[i], panel.low[i], panel.close[i]

        # 1. Entries at today's open, from yesterday's signals.
        if i > 0:
            y, p = i - 1, get(i)
            flags = np.zeros(len(panel.tickers), dtype=bool)
            if p.setups in ("pullback", "both"):
                flags |= panel.pullback[y]
            if p.setups in ("breakout", "both"):
                flags |= panel.breakout[y]
            flags &= (panel.score[y] >= quant.INVEST_SCORE) & ~np.isnan(o) & ~np.isnan(panel.atr[y])
            candidates = [j for j in np.argsort(-np.nan_to_num(panel.score[y])) if flags[j] and j not in positions]
            if candidates and blocked:
                veto("Daily loss limit", len(candidates))
                candidates = []
            if candidates and i <= killed_until:
                veto("Kill switch is on", len(candidates))
                candidates = []
            if candidates and panel.market_ok is not None and not panel.market_ok[y]:
                veto("SPY is below its 200-day average", len(candidates))
                candidates = []
            for j in candidates:
                if panel.earnings is not None and panel.earnings[y, j]:
                    veto("Earnings report within 2 days")
                    continue
                invested = sum(q["units"] * q["last"] for q in positions.values())
                account = cash + invested
                stop, target = stop_and_target(o[j], panel.atr[y, j], p.stop_mult, p.reward_to_risk)
                amount, reason = size_position(account, cash, invested, o[j], stop, int(panel.regime[y]),
                                               limits, costs.commission)
                if reason:
                    veto(reason)
                    continue
                fill = o[j] * (1 + costs.side)
                units = amount / fill
                cash -= amount + costs.commission
                positions[j] = {"i": i, "units": units, "entry": fill, "stop": stop, "target": target,
                                "cost": amount + costs.commission, "last": o[j], "max_hold": p.max_hold,
                                "equity": account, "regime": int(panel.regime[y]),
                                "risk": units * (o[j] - stop), "score": float(panel.score[y, j]),
                                "setup": "breakout" if panel.breakout[y, j] else "pullback"}

        # 2. Exits: stop first (conservative), then target, then time.
        for j in list(positions):
            p = positions[j]
            if np.isnan(c[j]):
                continue
            new = p["i"] == i
            if not new and o[j] <= p["stop"]:
                close_position(j, i, o[j], "stop (gap)")
            elif l[j] <= p["stop"]:
                close_position(j, i, p["stop"], "stop")
            elif not new and o[j] >= p["target"]:
                close_position(j, i, o[j], "target (gap)")
            elif h[j] >= p["target"]:
                close_position(j, i, p["target"], "target")
            elif i - p["i"] >= p["max_hold"]:
                close_position(j, i, c[j], "time")
            else:
                p["last"] = c[j]

        # 3. End-of-day pot value, the daily loss limit and the kill switch.
        invested = sum(q["units"] * q["last"] for q in positions.values())
        value = cash + invested
        equity[i - start] = value
        exposure[i - start] = invested / value
        blocked = value / prev_equity - 1 <= -limits.daily_loss_limit
        prev_equity = value
        if i > killed_until:
            if i == killed_until + 1 and kills:
                peak = value  # switched back on: measure the next fall from here
            peak = max(peak, value)
            if value / peak - 1 <= -limits.kill_switch_drawdown:
                kills.append(panel.dates[i].date().isoformat())
                killed_until = i + limits.kill_cooloff_days

    for j in list(positions):  # still open at the end: value at the last price
        close_position(j, end, positions[j]["last"], "still open at end of test")
    return Result(panel.dates[start:end + 1], equity, exposure, trades, vetoes, kills)


def sharpe(equity: np.ndarray) -> float:
    r = np.diff(equity) / equity[:-1]
    sd = r.std(ddof=1) if len(r) > 1 else 0.0
    return float(r.mean() / sd * np.sqrt(252)) if sd > 0 else 0.0


def walk_forward(panel: Panel, oos_start: str, limits: Limits, costs: Costs, grid: list[Params] | None = None,
                 train_days: int = 504, step: int = 126, min_trades: int = 15,
                 cash0: float | None = None) -> tuple[Result, list[dict]]:
    """Every `step` days: pick the settings that did best over the previous
    `train_days`, then trade the next `step` days with them. The reported
    result only contains days that the chosen settings had never seen."""
    grid = grid or GRID
    i0 = int(panel.dates.searchsorted(pd.Timestamp(oos_start)))
    last = len(panel.dates) - 1
    chosen: list[Params] = []
    log: list[dict] = []
    for r in range(i0, last + 1, step):
        best, best_score = grid[0], -np.inf
        for g in grid:
            res = simulate(panel, max(r - train_days, 0), r - 1, g, limits, costs, cash0)
            s = sharpe(res.equity) if len(res.trades) >= min_trades else -np.inf
            if s > best_score:
                best, best_score = g, s
        chosen.append(best)
        log.append({"from": panel.dates[r].date().isoformat(),
                    "to": panel.dates[min(r + step - 1, last)].date().isoformat(),
                    "stop_mult": best.stop_mult, "reward_to_risk": best.reward_to_risk,
                    "max_hold": best.max_hold, "setups": best.setups,
                    "train_sharpe": None if not np.isfinite(best_score) else round(float(best_score), 2)})
    result = simulate(panel, i0, last, lambda i: chosen[(i - i0) // step], limits, costs, cash0)
    return result, log
