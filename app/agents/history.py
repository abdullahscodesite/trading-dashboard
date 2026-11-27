"""Market History Agent: finds unusual days and measures what happened next.

Input:  daily prices for one ticker.
Output: a list of events (big dips, spikes, gaps, unusual volume, deep
        drawdowns) with the return 5, 20 and 60 trading days later, and
        whether the price recovered. The cause of each event is filled in by
        the News Agent where news exists for that day.

An event is detected using only data up to that day. The "what happened
next" columns are measured afterwards and are blank for recent events.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

HORIZONS = (5, 20, 60)


def find_events(df: pd.DataFrame, z: float = 2.5) -> pd.DataFrame:
    c, o = df["Close"], df["Open"]
    ret = c.pct_change()
    sd = ret.rolling(60).std().shift(1)
    gap = o / c.shift(1) - 1
    vol_ratio = df["Volume"] / df["Volume"].rolling(20).mean().shift(1)
    dd = c / c.rolling(252, min_periods=60).max() - 1

    flags = {
        "dip": ret / sd <= -z,
        "spike": ret / sd >= z,
        "gap_down": gap / sd <= -z,
        "gap_up": gap / sd >= z,
        "volume_spike": vol_ratio >= 3,
        "drawdown_20": (dd <= -0.20) & (dd.shift(1) > -0.20),
    }
    rows = []
    for kind, mask in flags.items():
        for day in df.index[mask.fillna(False).to_numpy()]:
            i = df.index.get_loc(day)
            before = c.iloc[i - 1] if i else np.nan
            row = {"date": day, "type": kind, "close": c.iloc[i], "day_return": ret.iloc[i],
                   "gap": gap.iloc[i], "volume_ratio": vol_ratio.iloc[i], "drawdown": dd.iloc[i], "cause": None}
            for n in HORIZONS:
                done = i + n < len(c)
                row[f"fwd_{n}"] = c.iloc[i + n] / c.iloc[i] - 1 if done else np.nan
                row[f"recovered_{n}"] = bool(c.iloc[i + 1:i + n + 1].max() >= before) if done else None
            rows.append(row)
    cols = (["date", "type", "close", "day_return", "gap", "volume_ratio", "drawdown", "cause"]
            + [f"{p}_{n}" for n in HORIZONS for p in ("fwd", "recovered")])
    return pd.DataFrame(rows, columns=cols).sort_values("date").reset_index(drop=True)


def base_rates(events: pd.DataFrame) -> list[dict]:
    """For each event type: how often and how much the price rose afterwards."""
    out = []
    for kind, g in events.groupby("type"):
        row = {"type": kind, "count": len(g)}
        for n in HORIZONS:
            f = g[f"fwd_{n}"].dropna()
            rec = g[f"recovered_{n}"].dropna()
            row[f"measured_{n}"] = len(f)
            row[f"median_fwd_{n}"] = float(f.median()) if len(f) else None
            row[f"pct_up_{n}"] = float((f > 0).mean() * 100) if len(f) else None
            row[f"pct_recovered_{n}"] = float(rec.astype(bool).mean() * 100) if len(rec) else None
        out.append(row)
    return out
