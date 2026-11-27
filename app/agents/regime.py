"""Market Regime Agent: is the whole market calm, choppy or stressed?

Input:  SPY daily prices.
Output: one label per day. The Risk Manager uses it to cut position sizes in
        choppy markets and block new buys in stressed ones.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

CALM, CHOPPY, STRESSED = 0, 1, 2
NAMES = {CALM: "calm", CHOPPY: "choppy", STRESSED: "stressed"}


def classify(spy: pd.DataFrame) -> pd.DataFrame:
    c = spy["Close"]
    out = pd.DataFrame(index=spy.index)
    out["sma200"] = c.rolling(200).mean()
    out["vol20"] = c.pct_change().rolling(20).std() * np.sqrt(252)
    out["drawdown"] = c / c.rolling(252, min_periods=60).max() - 1
    above = c > out["sma200"]
    stressed = (~above & (out["vol20"] > 0.25)) | (out["drawdown"] < -0.15)
    calm = above & (out["vol20"] < 0.20) & ~stressed
    out["regime"] = np.select([stressed, calm], [STRESSED, CALM], CHOPPY)
    out.loc[out["sma200"].isna(), "regime"] = CHOPPY  # unknown: be cautious
    return out


def describe(row: pd.Series) -> str:
    name = NAMES[int(row.regime)]
    return (f"Market is {name}: S&P 500 volatility is {row.vol20 * 100:.0f}% a year and it is "
            f"{abs(row.drawdown) * 100:.0f}% below its one-year high.")
