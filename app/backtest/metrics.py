"""Performance numbers and the Monte Carlo test."""
from __future__ import annotations

import numpy as np
import pandas as pd


def max_drawdown(equity: np.ndarray) -> float:
    peak = np.maximum.accumulate(equity)
    return float((equity / peak - 1).min())


def curve_stats(equity: np.ndarray, dates: pd.DatetimeIndex, start_value: float) -> dict:
    eq = np.concatenate([[start_value], equity])
    r = np.diff(eq) / eq[:-1]
    years = (dates[-1] - dates[0]).days / 365.25
    total = eq[-1] / eq[0] - 1
    sd = r.std(ddof=1)
    return {
        "total_return": float(total),
        "annual_return": float((1 + total) ** (1 / years) - 1) if years > 0 else None,
        "max_drawdown": max_drawdown(eq),
        "sharpe": float(r.mean() / sd * np.sqrt(252)) if sd > 0 else 0.0,
        "annual_volatility": float(sd * np.sqrt(252)),
        "worst_day": float(r.min()), "final_value": float(eq[-1]), "years": years,
    }


def yearly_returns(equity: np.ndarray, dates: pd.DatetimeIndex, start_value: float) -> dict[int, float]:
    s = pd.Series(equity, index=dates)
    ends = s.groupby(s.index.year).last()
    prev = ends.shift(1).fillna(start_value)
    return {int(y): float(v) for y, v in (ends / prev - 1).items()}


def trade_stats(trades: list[dict]) -> dict:
    closed = [t for t in trades if t["exit_reason"] != "still open at end of test"]
    wins = [t for t in closed if t["net_profit"] > 0]
    losses = [t for t in closed if t["net_profit"] <= 0]
    reasons: dict[str, int] = {}
    for t in closed:
        reasons[t["exit_reason"]] = reasons.get(t["exit_reason"], 0) + 1
    gross_loss = -sum(t["net_profit"] for t in losses)
    return {
        "trades": len(closed), "still_open": len(trades) - len(closed),
        "win_rate": len(wins) / len(closed) * 100 if closed else None,
        "avg_win": float(np.mean([t["net_profit"] for t in wins])) if wins else None,
        "avg_loss": float(np.mean([t["net_profit"] for t in losses])) if losses else None,
        "avg_win_pct": float(np.mean([t["return_pct"] for t in wins])) if wins else None,
        "avg_loss_pct": float(np.mean([t["return_pct"] for t in losses])) if losses else None,
        "profit_factor": sum(t["net_profit"] for t in wins) / gross_loss if gross_loss > 0 else None,
        "avg_hold_days": float(np.mean([t["hold_days"] for t in closed])) if closed else None,
        "net_profit": float(sum(t["net_profit"] for t in closed)),
        "exit_reasons": reasons,
        **expectancy(closed),
    }


def expectancy(trades: list[dict], min_trades: int = 50) -> dict:
    """Average result per trade after costs: in money, as a percentage of the
    amount invested, and in R (multiples of the amount risked at the stop)."""
    n = len(trades)
    r = [t["r_multiple"] for t in trades if t.get("r_multiple") is not None]
    pct = [t["return_pct"] for t in trades if t.get("return_pct") is not None]
    return {
        "expectancy": float(np.mean([t["net_profit"] for t in trades])) if n else None,
        "expectancy_pct": float(np.mean(pct)) if pct else None,
        "expectancy_r": float(np.mean(r)) if r else None,
        "expectancy_warning": None if n >= min_trades else
        f"Only {n} closed trade{'' if n == 1 else 's'} so far. Expectancy is not reliable until there are at least {min_trades}.",
    }


def monte_carlo(trades: list[dict], runs: int = 1000, seed: int = 7) -> dict:
    """Two tests on the trades' effect on the account (profit / account value).

    Reshuffle: same trades, random order. The end result is the same by
    construction, so this shows how deep the worst losing stretch could have
    been with different luck in the ordering.
    Resample: draw the same number of trades at random with repeats. This
    shows the range of end results if the future resembles the past."""
    r = np.array([t["account_return"] for t in trades], dtype=float)
    if len(r) < 2:
        return {"runs": 0}
    rng = np.random.default_rng(seed)

    def dd(path_returns: np.ndarray) -> float:
        return max_drawdown(np.concatenate([[1.0], np.cumprod(1 + path_returns)]))

    shuffled = np.array([dd(rng.permutation(r)) for _ in range(runs)])
    samples = [rng.choice(r, size=len(r), replace=True) for _ in range(runs)]
    finals = np.array([np.prod(1 + s) - 1 for s in samples])
    sample_dd = np.array([dd(s) for s in samples])
    q = lambda a, p: float(np.percentile(a, p))
    return {
        "runs": runs, "trades": int(len(r)), "actual_order_drawdown": dd(r),
        "reshuffle": {"median_drawdown": q(shuffled, 50), "bad_case_drawdown": q(shuffled, 5),
                      "worst_drawdown": float(shuffled.min())},
        "resample": {"median_return": q(finals, 50), "poor_case_return": q(finals, 5),
                     "good_case_return": q(finals, 95), "chance_of_loss": float((finals < 0).mean() * 100),
                     "bad_case_drawdown": q(sample_dd, 5)},
    }
