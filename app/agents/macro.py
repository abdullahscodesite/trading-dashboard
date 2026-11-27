"""Monetary policy features for the Market Regime Agent.

Four numbers per day, each built only from data that was public on that day:

  ff_trend     change in the effective fed funds rate over the last 91
               days (3 months), in percentage points.
               Below zero: the Fed is cutting. Above zero: hiking.
  curve        10-year minus 2-year Treasury yield. Below zero ("inverted")
               has come before most US recessions (Estrella and Mishkin, 1998).
  cpi_trend    CPI inflation over the last 12 months, minus the same figure
               3 months earlier. Above zero: inflation is speeding up.
  taylor_gap   the actual fed funds rate minus what the Taylor rule says it
               should be (Taylor, 1993):
                   rule rate = r* + inflation + 0.5 x (inflation - 2) + 0.5 x output gap
               with r* = 2% (Taylor's neutral real rate), inflation = core PCE
               over 12 months, and output gap = real GDP vs CBO potential GDP,
               in %. Above zero: policy is tighter than the rule suggests.

Publication lags (to avoid using numbers before they came out):
  daily rates: next day. CPI and PCE for month M: from day 1 of month M+2
  (they come out around the middle of M+1). GDP for quarter Q: 2 months
  after the quarter ends (after the second estimate). GDP is later revised;
  the revised figures are used, which is a small, known look-ahead.

What the user's own study found (Monetary_Policy_Stock_effects.ipynb,
1990-2024 monthly data): the monthly change in the fed funds rate had no
significant effect on S&P 500 excess returns (Newey-West p = 0.66, sign
unstable across checks). These features are therefore tested, not assumed:
each one is kept only if it improves walk-forward results after costs.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

NEUTRAL_REAL_RATE = 2.0
INFLATION_TARGET = 2.0
FEATURES = ("ff_trend", "curve", "cpi_trend", "taylor_gap")


def _monthly_available(s: pd.Series, months_lag: int) -> pd.Series:
    """Re-date a monthly series to the first day it could have been known."""
    out = s.copy()
    out.index = out.index + pd.DateOffset(months=months_lag)
    return out


def taylor_rate(inflation: float, output_gap: float) -> float:
    return NEUTRAL_REAL_RATE + inflation + 0.5 * (inflation - INFLATION_TARGET) + 0.5 * output_gap


def features(fred: dict[str, pd.Series], dates: pd.DatetimeIndex) -> pd.DataFrame:
    """One row per date in `dates` with the four features (NaN when unknown)."""
    idx = pd.DatetimeIndex(dates).tz_localize(None).normalize()
    daily = lambda s: s.shift(1, freq="D").reindex(idx, method="ffill")  # noqa: E731  known the next day
    dff, curve = daily(fred["DFF"]), daily(fred["T10Y2Y"])
    # the 3-month change is taken on the full daily history, so it also works for a single date
    full = fred["DFF"].shift(1, freq="D").asfreq("D").ffill()
    ff_trend = (full - full.shift(91)).reindex(idx, method="ffill")

    cpi_yoy = (fred["CPIAUCSL"] / fred["CPIAUCSL"].shift(12) - 1) * 100
    cpi_trend = _monthly_available(cpi_yoy - cpi_yoy.shift(3), 2).reindex(idx, method="ffill")
    core = (fred["PCEPILFE"] / fred["PCEPILFE"].shift(12) - 1) * 100
    core_known = _monthly_available(core, 2).reindex(idx, method="ffill")

    pot = fred["GDPPOT"].reindex(fred["GDPC1"].index)
    gap = (fred["GDPC1"] / pot - 1) * 100
    gap.index = gap.index + pd.DateOffset(months=5)  # quarter start + 3 months to the end + 2 months
    gap_known = gap.reindex(idx, method="ffill")

    out = pd.DataFrame(index=idx)
    out["fed_funds"] = dff
    out["ff_trend"] = ff_trend
    out["curve"] = curve
    out["cpi_trend"] = cpi_trend
    out["core_inflation"] = core_known
    out["output_gap"] = gap_known
    out["taylor_rate"] = taylor_rate(core_known, gap_known)
    out["taylor_gap"] = dff - out["taylor_rate"]
    return out


# A filter is the "favourable" side of each feature. Each is tested on its own.
FILTERS = {
    "ff_trend": ("Fed not hiking (rate flat or falling over 3 months)", lambda f: f["ff_trend"] <= 0.05),
    "curve": ("Yield curve not inverted (10y above 2y)", lambda f: f["curve"] > 0),
    "cpi_trend": ("Inflation not speeding up", lambda f: f["cpi_trend"] <= 0),
    "taylor_gap": ("Policy not tighter than the Taylor rule", lambda f: f["taylor_gap"] <= 0),
}


def allowed(f: pd.DataFrame, name: str) -> pd.Series:
    """True on days the filter allows trading. Unknown values allow trading."""
    ok = FILTERS[name][1](f)
    return ok | f[name].isna()


# Kept after testing (19 Nov 2026, scripts/run_macro_tests.py): each improved the swing
# strategy's average result after costs in GBP and USD, in both halves of 2017-2025, alone
# and together. Dropped: the yield curve (failed the half-split check) and the Taylor rule
# gap (made results worse). None of the four helped day trading.
SWING_FILTERS = ("ff_trend", "cpi_trend")


def swing_allowed(f: pd.DataFrame, filters=SWING_FILTERS) -> pd.Series:
    ok = pd.Series(True, index=f.index)
    for n in filters:
        ok &= allowed(f, n)
    return ok


def blocking_reason(row: pd.Series, filters=SWING_FILTERS) -> str | None:
    """Why the macro filters block new swing buys today, or None."""
    for n in filters:
        v = row.get(n)
        if v is not None and not pd.isna(v) and not bool(FILTERS[n][1](pd.DataFrame([row])).iloc[0]):
            return {"ff_trend": f"The Fed is raising rates (fed funds {v:+.2f} points over 3 months).",
                    "cpi_trend": f"Inflation is speeding up ({v:+.2f} points vs 3 months ago)."}.get(n, FILTERS[n][0])
    return None


def describe(row: pd.Series) -> list[str]:
    """Plain-English lines for the Today's setup page."""
    out = []
    if not np.isnan(row.get("ff_trend", np.nan)):
        move = row["ff_trend"]
        out.append(f"Fed funds rate {row['fed_funds']:.2f}%: "
                   + ("cutting" if move < -0.05 else "hiking" if move > 0.05 else "on hold")
                   + f" ({move:+.2f} points over 3 months).")
    if not np.isnan(row.get("curve", np.nan)):
        out.append(f"10y-2y yield spread {row['curve']:+.2f} points"
                   + (" (inverted: a recession warning sign)." if row["curve"] < 0 else "."))
    if not np.isnan(row.get("cpi_trend", np.nan)):
        out.append(f"Inflation is {'speeding up' if row['cpi_trend'] > 0 else 'slowing'} "
                   f"({row['cpi_trend']:+.2f} points vs 3 months earlier).")
    if not np.isnan(row.get("taylor_gap", np.nan)):
        out.append(f"Taylor rule says {row['taylor_rate']:.2f}%, actual {row['fed_funds']:.2f}%: policy is "
                   + ("tighter" if row["taylor_gap"] > 0 else "looser") + f" than the rule by {abs(row['taylor_gap']):.2f} points.")
    return out
