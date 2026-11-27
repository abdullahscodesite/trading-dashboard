"""Do-nothing comparisons, all after the same costs as the system."""
from __future__ import annotations

import numpy as np
import pandas as pd

from app.config import Costs


def _table(prices: dict[str, pd.DataFrame], tickers, dates, column: str) -> np.ndarray:
    # London and New York have different holidays: carry the last price forward
    return np.column_stack([prices[t][column].reindex(dates, method="ffill").to_numpy(dtype=float)
                            for t in tickers])


def lump_sum(prices: dict[str, pd.DataFrame], mix: dict[str, float], amount: float,
             dates: pd.DatetimeIndex, costs: Costs) -> np.ndarray:
    """Buy the mix at the first day's open and hold."""
    tickers = list(mix)
    opens, closes = _table(prices, tickers, dates, "Open"), _table(prices, tickers, dates, "Close")
    w = np.array([mix[t] for t in tickers])
    units = (w * amount - costs.commission) / (opens[0] * (1 + costs.side))
    return closes @ units


def monthly(prices: dict[str, pd.DataFrame], mix: dict[str, float], amount: float,
            dates: pd.DatetimeIndex, costs: Costs, months: int = 12) -> np.ndarray:
    """The lazy portfolio: split the pot into equal monthly buys of the mix
    (first trading day of each month), then hold. Waiting cash earns nothing."""
    tickers = list(mix)
    opens, closes = _table(prices, tickers, dates, "Open"), _table(prices, tickers, dates, "Close")
    w = np.array([mix[t] for t in tickers])
    first_days = np.flatnonzero(np.r_[True, dates.month[1:] != dates.month[:-1]])[:months]
    part = amount / months
    cash, units = amount, np.zeros(len(tickers))
    out = np.empty(len(dates))
    buy_days = set(first_days.tolist())
    for i in range(len(dates)):
        if i in buy_days:
            units += (w * part - costs.commission) / (opens[i] * (1 + costs.side))
            cash -= part
        out[i] = cash + closes[i] @ units
    return out
