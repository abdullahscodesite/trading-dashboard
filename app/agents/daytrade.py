"""Day Trading Agent: intraday formulas and long-only setups.

The same code runs the backtest and the live watchlist, so they cannot drift
apart. Long only: shorting on eToro is a CFD, and your rules are real shares
with no leverage.

Formulas (sources are cited in GUIDE.md, section "Day trading formulas"):
  VWAP            sum(typical price x volume) / sum(volume) since 09:30,
                  typical price = (high + low + close) / 3.
  Opening range   highest high and lowest low of the first N minutes after 09:30.
  Intraday ATR    Wilder's average true range over 14 bars of the chosen size.
  Relative volume volume traded so far today / the average volume traded by
                  the same time of day over the previous 10 sessions.
  Gap %           today's 09:30 open / yesterday's 16:00 close - 1.
  Pre-market high/low  highest and lowest price from 04:00 to 09:30.

Setups (a signal is a bar CLOSE; the trade enters at the next bar's open):
  orbN  opening range breakout: first close above the N-minute range high.
        Range stop: the range low.
  vwap  VWAP reclaim after 10:00: a close above VWAP right after a close below it.
        Range stop: the lowest low of the last 3 bars.
  pmh   pre-market high breakout: first close above the pre-market high.
        Range stop: the lowest low of the last 3 bars.
  "atr" stop mode (any setup): entry - 2 x intraday ATR.
  Target: entry + R x (entry - stop). No new entries after 15:30; anything
  still open is sold at 15:50, before the US close. If a bar touches both the
  stop and the target, the stop is assumed (the cautious choice).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

OPEN_MIN, CLOSE_MIN, PRE_MIN = 570, 960, 240        # 09:30, 16:00, 04:00 as minutes after midnight
LAST_ENTRY, FLAT_BY = 930, 950                       # no entries after 15:30, flat from 15:50
ATR_BARS, ATR_STOP, RVOL_DAYS = 14, 2.0, 10
MIN_RISK_PCT = 0.001                                 # ignore stops closer than 0.1%: costs would swamp them
R_VALUES = (1.5, 2.0, 3.0)
STOP_MODES = ("range", "atr")


def setups_for(bar_minutes: int) -> tuple[str, ...]:
    if bar_minutes >= 60:
        return ("orb60", "vwap", "pmh")
    return tuple(f"orb{n}" for n in (5, 15, 30) if n >= bar_minutes) + ("vwap", "pmh")


@dataclass(frozen=True)
class Config:
    setup: str = "orb15"
    stop_mode: str = "range"
    r: float = 2.0
    rvol_min: float = 0.0          # 0 = no relative volume filter
    gap_min: float | None = None   # e.g. 0.005: only stocks that gapped up at least 0.5%
    above_vwap: bool = False       # signal close must be above VWAP
    above_pmh: bool = False        # signal close must be above the pre-market high
    macro: str | None = None       # a filter name from app.agents.macro.FILTERS
    events: str = "trade"          # on high-risk event days: 'trade', 'half' or 'skip'

    def label(self) -> str:
        parts = [self.setup, f"{self.stop_mode} stop", f"target {self.r:g}R"]
        if self.rvol_min:
            parts.append(f"rel. volume >= {self.rvol_min:g}")
        if self.gap_min is not None:
            parts.append(f"gap >= {self.gap_min * 100:.1f}%")
        if self.above_vwap:
            parts.append("above VWAP")
        if self.above_pmh:
            parts.append("above pre-market high")
        if self.macro:
            parts.append(f"macro: {self.macro}")
        if self.events != "trade":
            parts.append(f"event days: {self.events}")
        return ", ".join(parts)


def minutes(index: pd.DatetimeIndex) -> np.ndarray:
    return (index.hour * 60 + index.minute).to_numpy()


def bar_size(df: pd.DataFrame) -> int:
    if len(df) < 3:
        return 5
    d = pd.Series(df.index).diff().dt.total_seconds().div(60).dropna()
    return int(d[d > 0].mode().iloc[0])


def prepare(df: pd.DataFrame) -> pd.DataFrame:
    """Regular-hours bars with every formula added as a column."""
    t = minutes(df.index)
    pre = df[(t >= PRE_MIN) & (t < OPEN_MIN)]
    reg = df[(t >= OPEN_MIN) & (t < CLOSE_MIN)].copy()
    if reg.empty:
        return reg
    reg["t"] = minutes(reg.index)
    reg["day"] = [str(d) for d in reg.index.date]
    tp = (reg["High"] + reg["Low"] + reg["Close"]) / 3
    g = reg.groupby("day", sort=False)
    cum_v = g["Volume"].cumsum()
    cum_pv = (tp * reg["Volume"]).groupby(reg["day"], sort=False).cumsum()
    fallback = tp.groupby(reg["day"], sort=False).expanding().mean().reset_index(level=0, drop=True)
    reg["vwap"] = (cum_pv / cum_v.replace(0, np.nan)).fillna(fallback)
    reg["cum_vol"] = cum_v

    piv = reg.pivot_table(index="day", columns="t", values="cum_vol", aggfunc="last")
    avg = piv.rolling(RVOL_DAYS, min_periods=5).mean().shift(1)
    rv = (piv / avg.replace(0, np.nan)).stack().rename("rvol")
    reg = reg.join(rv, on=["day", "t"])

    closes, opens = g["Close"].last(), g["Open"].first()
    gap = (opens / closes.shift(1) - 1).rename("gap")
    reg = reg.join(gap, on="day")
    if len(pre):
        pm = pre.groupby([str(d) for d in pre.index.date]).agg(pm_high=("High", "max"), pm_low=("Low", "min"))
        reg = reg.join(pm, on="day")
    else:
        reg["pm_high"] = reg["pm_low"] = np.nan

    prev = reg["Close"].shift(1)
    tr = pd.concat([reg["High"] - reg["Low"], (reg["High"] - prev).abs(), (reg["Low"] - prev).abs()], axis=1).max(axis=1)
    reg["atr"] = tr.ewm(alpha=1 / ATR_BARS, adjust=False, min_periods=ATR_BARS).mean()
    reg["atr_pct"] = reg["atr"] / reg["Close"]
    return reg


def opening_range(day_bars: pd.DataFrame, n_minutes: int) -> tuple[float, float, int] | None:
    """(high, low, index of the last bar inside the range) or None."""
    inside = np.flatnonzero(day_bars["t"].to_numpy() < OPEN_MIN + n_minutes)
    if not len(inside) or day_bars["t"].iloc[0] != OPEN_MIN:
        return None
    k = inside[-1]
    return float(day_bars["High"].iloc[:k + 1].max()), float(day_bars["Low"].iloc[:k + 1].min()), int(k)


def signal_index(day_bars: pd.DataFrame, setup: str) -> tuple[int, float] | None:
    """(bar index of the signal close, range stop) for the first signal of the day."""
    c, lo, t = day_bars["Close"].to_numpy(), day_bars["Low"].to_numpy(), day_bars["t"].to_numpy()
    vw = day_bars["vwap"].to_numpy()
    if setup.startswith("orb"):
        rng = opening_range(day_bars, int(setup[3:]))
        if rng is None:
            return None
        hi, low, k = rng
        for i in range(k + 1, len(c)):
            if t[i] >= LAST_ENTRY:
                return None
            if c[i] > hi:
                return i, low
        return None
    if setup == "vwap":
        for i in range(1, len(c)):
            if t[i] >= LAST_ENTRY:
                return None
            if t[i] >= 600 and c[i] > vw[i] and c[i - 1] < vw[i - 1]:
                return i, float(lo[max(0, i - 2):i + 1].min())
        return None
    if setup == "pmh":
        pmh = day_bars["pm_high"].iloc[0]
        if not np.isfinite(pmh):
            return None
        for i in range(0, len(c)):
            if t[i] >= LAST_ENTRY:
                return None
            if c[i] > pmh and (i == 0 or c[i - 1] <= pmh):
                return i, float(lo[max(0, i - 2):i + 1].min())
        return None
    raise ValueError(f"unknown setup {setup}")


def simulate_exit(day_bars: pd.DataFrame, entry_i: int, entry: float, stop: float, target: float) -> tuple[int, float, str]:
    o, h, lo, c = (day_bars[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
    t = day_bars["t"].to_numpy()
    for i in range(entry_i, len(o)):
        if t[i] >= FLAT_BY and i > entry_i:
            return i, float(o[i]), "close before 16:00"
        if i > entry_i and o[i] <= stop:
            return i, float(o[i]), "stop (gap)"
        if lo[i] <= stop:
            return i, stop, "stop"
        if i > entry_i and o[i] >= target:
            return i, float(o[i]), "target (gap)"
        if h[i] >= target:
            return i, target, "target"
    return len(o) - 1, float(c[-1]), "close before 16:00"


def candidates(prep: pd.DataFrame, ticker: str, setups: tuple[str, ...] | None = None) -> pd.DataFrame:
    """Every possible trade for every setup, stop mode and target, one per day each.
    Costs are NOT applied here (see app.backtest.intraday)."""
    if prep.empty:
        return pd.DataFrame()
    setups = setups or setups_for(bar_size(prep))
    rows = []
    for day, bars in prep.groupby("day", sort=True):
        bars = bars.reset_index().rename(columns={bars.index.name or "index": "time"})
        if "time" not in bars:
            bars = bars.rename(columns={bars.columns[0]: "time"})
        for setup in setups:
            sig = signal_index(bars, setup)
            if sig is None:
                continue
            i, range_stop = sig
            if i + 1 >= len(bars) or bars["t"].iloc[i + 1] > LAST_ENTRY:
                continue
            entry = float(bars["Open"].iloc[i + 1])
            row = bars.iloc[i]
            feats = {"rvol": row["rvol"], "gap": row["gap"], "above_vwap": bool(row["Close"] > row["vwap"]),
                     "above_pmh": bool(np.isfinite(row["pm_high"]) and row["Close"] > row["pm_high"]),
                     "atr_pct": row["atr_pct"], "signal_min": int(row["t"])}
            for mode in STOP_MODES:
                stop = range_stop if mode == "range" else entry - ATR_STOP * float(row["atr"]) if np.isfinite(row["atr"]) else np.nan
                if not np.isfinite(stop) or stop >= entry * (1 - MIN_RISK_PCT):
                    continue
                for r in R_VALUES:
                    target = entry + r * (entry - stop)
                    j, exit_px, why = simulate_exit(bars, i + 1, entry, stop, target)
                    rows.append({"ticker": ticker, "day": day, "setup": setup, "stop_mode": mode, "r": r,
                                 "entry_time": bars["time"].iloc[i + 1], "exit_time": bars["time"].iloc[j],
                                 "entry": entry, "stop": stop, "target": target, "exit": exit_px, "exit_reason": why,
                                 "risk_pct": (entry - stop) / entry, **feats})
    return pd.DataFrame(rows)


def passes(c: pd.DataFrame, cfg: Config, macro_ok: dict[str, set[str]] | None = None) -> pd.Series:
    """Which candidate rows a config would take (before the daily risk rules)."""
    m = (c["setup"] == cfg.setup) & (c["stop_mode"] == cfg.stop_mode) & (c["r"] == cfg.r)
    if cfg.rvol_min:
        m &= c["rvol"].fillna(0) >= cfg.rvol_min
    if cfg.gap_min is not None:
        m &= c["gap"].fillna(-1) >= cfg.gap_min
    if cfg.above_vwap:
        m &= c["above_vwap"]
    if cfg.above_pmh:
        m &= c["above_pmh"]
    if cfg.macro and macro_ok is not None:
        m &= c["day"].isin(macro_ok[cfg.macro])
    return m


def live_signal(prep: pd.DataFrame, cfg: Config, day: str) -> dict | None:
    """Today's signal for one ticker under `cfg`, if the newest COMPLETED bar
    triggered it (the trade would enter at the next bar's open)."""
    bars = prep[prep["day"] == day]
    if bars.empty:
        return None
    b = bars.reset_index().rename(columns={bars.index.name or "index": "time"})
    if "time" not in b:
        b = b.rename(columns={b.columns[0]: "time"})
    sig = signal_index(b, cfg.setup)
    if sig is None:
        return None
    i, range_stop = sig
    row = b.iloc[i]
    price = float(b["Close"].iloc[-1])
    stop = range_stop if cfg.stop_mode == "range" else price - ATR_STOP * float(row["atr"])
    if not np.isfinite(stop) or stop >= price * (1 - MIN_RISK_PCT):
        return None
    feats = {"rvol": float(row["rvol"]) if np.isfinite(row["rvol"]) else None,
             "gap": float(row["gap"]) if np.isfinite(row["gap"]) else None,
             "above_vwap": bool(row["Close"] > row["vwap"]),
             "above_pmh": bool(np.isfinite(row["pm_high"]) and row["Close"] > row["pm_high"])}
    if cfg.rvol_min and (feats["rvol"] or 0) < cfg.rvol_min:
        return None
    if cfg.gap_min is not None and (feats["gap"] if feats["gap"] is not None else -1) < cfg.gap_min:
        return None
    if (cfg.above_vwap and not feats["above_vwap"]) or (cfg.above_pmh and not feats["above_pmh"]):
        return None
    return {"signal_time": str(row["time"]), "fresh": i == len(b) - 1, "price": price, "stop": stop,
            "target": price + cfg.r * (price - stop), "setup": cfg.setup, **feats}


def snapshot(prep: pd.DataFrame, day: str) -> dict | None:
    """Watchlist row: price, VWAP, relative volume, gap, opening range (15 min or first bar)."""
    bars = prep[prep["day"] == day]
    if bars.empty:
        return None
    last = bars.iloc[-1]
    b = bars.reset_index(drop=True)
    rng = opening_range(b, max(15, bar_size(bars) if len(bars) > 2 else 15))
    return {"time": str(bars.index[-1]), "price": float(last["Close"]), "vwap": float(last["vwap"]),
            "rvol": None if pd.isna(last["rvol"]) else float(last["rvol"]),
            "gap": None if pd.isna(last["gap"]) else float(last["gap"]),
            "or_high": rng[0] if rng else None, "or_low": rng[1] if rng else None,
            "pm_high": None if pd.isna(last["pm_high"]) else float(last["pm_high"]),
            "pm_low": None if pd.isna(last["pm_low"]) else float(last["pm_low"]),
            "atr_pct": None if pd.isna(last["atr_pct"]) else float(last["atr_pct"])}
