"""Quant Agent: trend, momentum, volatility and volume signals per ticker.

Input:  daily prices (Open, High, Low, Close, Volume).
Output: a table with one row per day, and for the latest day a score out of
        100 and a decision: INVEST, WAIT or AVOID, with reasons.

Every row uses only data up to and including that day, so the same code is
safe for backtesting (no look-ahead) and for live use.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

INVEST_SCORE = 60
AVOID_SCORE = 35


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    out = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    return out.mask((loss == 0) & gain.notna(), 100.0)  # no losses at all: RSI is 100


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev = df["Close"].shift(1)
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - prev).abs(), (df["Low"] - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def indicators(df: pd.DataFrame) -> pd.DataFrame:
    c = df["Close"]
    out = pd.DataFrame(index=df.index)
    out["close"] = c
    out["sma20"], out["sma50"], out["sma200"] = (c.rolling(n).mean() for n in (20, 50, 200))
    out["rsi"] = rsi(c)
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    out["macd_hist"] = macd - macd.ewm(span=9, adjust=False).mean()
    out["atr"] = atr(df)
    out["atr_pct"] = out["atr"] / c
    out["vol20"] = c.pct_change().rolling(20).std() * np.sqrt(252)
    out["vol_ratio"] = df["Volume"] / df["Volume"].rolling(20).mean().shift(1)
    out["mom126"] = c / c.shift(126) - 1
    out["high55"] = df["High"].rolling(55).max().shift(1)

    up = (c > out["sma200"]) & (out["sma50"] > out["sma200"])
    down = (c < out["sma200"]) & (out["sma50"] < out["sma200"])
    out["trend_up"], out["trend_down"] = up, down

    score = (15.0 * (c > out["sma200"]) + 15 * (out["sma50"] > out["sma200"]) + 10 * (c > out["sma50"])
             + 10 * (out["macd_hist"] > 0) + 10 * (out["mom126"] > 0) + 10 * out["rsi"].between(40, 70)
             + np.select([out["atr_pct"] < 0.02, out["atr_pct"] < 0.035], [15, 8], 0)
             + np.select([out["vol_ratio"] > 1.2, out["vol_ratio"] > 0.8], [15, 8], 0))
    out["score"] = score.where(out["sma200"].notna() & out["atr"].notna())

    # Two entry setups. Both need an uptrend.
    dipped = out["rsi"].rolling(3).min() < 45
    out["setup_pullback"] = up & dipped & (c > df["High"].shift(1)) & out["score"].notna()
    out["setup_breakout"] = up & (c > out["high55"]) & (out["vol_ratio"] > 1.2) & (out["rsi"] < 80) & out["score"].notna()
    return out


def decide(row: pd.Series) -> dict:
    """Decision and plain-English reasons for one day's indicator row."""
    if pd.isna(row.get("score")):
        return {"decision": "WAIT", "score": None, "setup": None,
                "reasons": ["Not enough price history yet (needs 200 trading days)."]}
    reasons = [
        f"Price is {'above' if row.close > row.sma200 else 'below'} its 200-day average "
        f"({row.close:.2f} vs {row.sma200:.2f}).",
        f"The 50-day average is {'above' if row.sma50 > row.sma200 else 'below'} the 200-day average.",
        f"RSI is {row.rsi:.0f} ({'overbought' if row.rsi > 70 else 'oversold' if row.rsi < 30 else 'neutral'}); "
        f"MACD momentum is {'rising' if row.macd_hist > 0 else 'falling'}.",
        f"Typical daily range (ATR) is {row.atr_pct * 100:.1f}% of the price.",
        f"Volume is {row.vol_ratio:.1f}x its 20-day average.",
    ]
    setup = "breakout" if row.setup_breakout else "pullback" if row.setup_pullback else None
    if setup and row.score >= INVEST_SCORE:
        decision = "INVEST"
        reasons.insert(0, "Broke above its 55-day high on strong volume." if setup == "breakout"
                       else "Pulled back inside an uptrend and has started to turn up.")
    elif row.trend_down or row.score < AVOID_SCORE:
        decision = "AVOID"
        reasons.insert(0, "Downtrend: price and the 50-day average are both below the 200-day average."
                       if row.trend_down else "Weak score across trend, momentum, volatility and volume.")
    else:
        decision = "WAIT"
        reasons.insert(0, "No entry setup today." if not setup else "Setup present but the score is too low.")
    return {"decision": decision, "score": float(row.score), "setup": setup, "reasons": reasons}


def analyse(df: pd.DataFrame) -> dict:
    """Latest decision for one ticker."""
    ind = indicators(df)
    return {"date": ind.index[-1].date().isoformat(), **decide(ind.iloc[-1])}
