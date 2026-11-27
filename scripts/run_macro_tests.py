"""Monetary policy tests on daily data (long history).

    .venv\\Scripts\\python -m scripts.run_macro_tests

1. Event-day study, SPY 1993 onwards (the held-out year is excluded):
   how big are the moves on Fed, CPI and jobs-report days compared with
   other days? This is the long-history answer to "trade, size down or stay
   out on event days".
2. Fed surprises: the user's notebook found that the monthly CHANGE in the
   fed funds rate does not explain stock returns. Markets react to the
   SURPRISE part of a decision (Kuttner, 2001; Bernanke and Kuttner, 2005).
   A free stand-in for the surprise is the change in the 2-year Treasury
   yield on the decision day. This regresses SPY's return on it.
3. Macro filters on the swing strategy: the walk-forward backtest from
   scripts/run_backtest.py, re-run with each Market Regime feature as an
   extra "only buy when..." filter, in GBP and USD.
"""
from __future__ import annotations

import json
from dataclasses import replace

import numpy as np
import pandas as pd

from app.agents import macro
from app.backtest.engine import build_panel, walk_forward
from app.backtest.metrics import curve_stats, trade_stats
from app.config import COSTS, DATA_DIR, FX_TICKER, HOLDOUT_START, LIMITS, in_holdout
from app.data import earnings as earnings_data, events as ev, fred, prices as price_data
from app.watchlist import STOCKS_2017

OUT = DATA_DIR / "backtest"
LONG = DATA_DIR / "prices_long"
OOS_START = "2017-01-01"


def welch_t(a: np.ndarray, b: np.ndarray) -> float:
    if len(a) < 2 or len(b) < 2:
        return float("nan")
    return float((a.mean() - b.mean()) / np.sqrt(a.var(ddof=1) / len(a) + b.var(ddof=1) / len(b)))


def event_study(spy: pd.DataFrame, events: list[dict]) -> dict:
    df = spy.copy()
    df["day"] = [d.date().isoformat() for d in df.index]
    df = df[~df["day"].map(in_holdout)]
    prev = df["Close"].shift(1)
    df["abs_open_close"] = (df["Close"] / df["Open"] - 1).abs() * 100
    df["range"] = (df["High"] - df["Low"]) / prev * 100
    df["close_close"] = (df["Close"] / prev - 1) * 100
    df = df.dropna()
    kinds = ev.days_by_kind(events)
    any_event = set().union(*[kinds.get(k, set()) for k in ("fomc", "cpi", "jobs")])
    normal = df[~df["day"].isin(any_event)]
    out = {"from": df["day"].iloc[0], "to": df["day"].iloc[-1], "normal_days": int(len(normal)), "kinds": {}}
    for k in ("fomc", "cpi", "jobs"):
        e = df[df["day"].isin(kinds.get(k, set()))]
        if len(e) < 5:
            out["kinds"][k] = {"days": int(len(e)), "note": "too few days with price data"}
            continue
        out["kinds"][k] = {
            "days": int(len(e)), "first": e["day"].iloc[0],
            "avg_abs_open_close_pct": float(e["abs_open_close"].mean()),
            "normal_abs_open_close_pct": float(normal["abs_open_close"].mean()),
            "avg_range_pct": float(e["range"].mean()), "normal_range_pct": float(normal["range"].mean()),
            "range_ratio": float(e["range"].mean() / normal["range"].mean()),
            "range_t_stat": welch_t(e["range"].to_numpy(), normal["range"].to_numpy()),
            "avg_return_pct": float(e["close_close"].mean()), "normal_return_pct": float(normal["close_close"].mean()),
            "return_t_stat": welch_t(e["close_close"].to_numpy(), normal["close_close"].to_numpy()),
            "big_move_share_pct": float((e["abs_open_close"] > normal["abs_open_close"].quantile(0.9)).mean() * 100),
        }
    out["boe_note"] = ("Bank of England days: only 2026-27 dates are published on its site, so there is no free "
                       "history to test. They stay on the calendar as high-risk days.")
    return out


def fed_surprise(spy: pd.DataFrame, dgs2: pd.Series, fomc_days: set[str]) -> dict:
    ret = (spy["Close"].pct_change() * 100).rename("ret")
    dy = (dgs2.diff() * 100).rename("dy_bp")  # basis points
    df = pd.concat([ret, dy], axis=1).dropna()
    df = df[[d.date().isoformat() in fomc_days and not in_holdout(d.date().isoformat()) for d in df.index]]
    if len(df) < 10:
        return {"days": int(len(df))}
    x, y = df["dy_bp"].to_numpy(), df["ret"].to_numpy()
    X = np.column_stack([np.ones_like(x), x])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    e = y - X @ beta
    xtx = np.linalg.inv(X.T @ X)
    hc = xtx @ (X.T * e ** 2) @ X @ xtx  # White (HC0) robust standard errors
    se = np.sqrt(np.diag(hc))
    r2 = 1 - (e @ e) / ((y - y.mean()) @ (y - y.mean()))
    return {"days": int(len(df)), "from": df.index[0].date().isoformat(), "to": df.index[-1].date().isoformat(),
            "slope_pct_per_10bp": float(beta[1] * 10), "t_stat": float(beta[1] / se[1]), "r2": float(r2),
            "note": "SPY's return on Fed decision days regressed on that day's change in the 2-year yield "
                    "(a stand-in for the surprise). A negative slope: a hawkish surprise (yields up) pushes stocks down."}


def swing_filters(fred_all: dict) -> dict:
    tickers = STOCKS_2017
    everything = sorted(set(tickers) | {"SPY", FX_TICKER})
    data = {t: df[df.index < HOLDOUT_START] for t, df in price_data.load(everything).items()}
    earnings = earnings_data.load()
    panel = build_panel(data, tickers, earnings=earnings, skip_days=LIMITS.earnings_skip_days)
    base_ok = panel.market_ok.copy()
    feats = macro.features(fred_all, panel.dates)
    fx = data[FX_TICKER]["Close"].reindex(panel.dates, method="ffill").to_numpy(dtype=float)
    i0 = int(panel.dates.searchsorted(pd.Timestamp(OOS_START)))
    out = {}
    variants = {"base": None, **{n: n for n in macro.FILTERS}}
    for cur, costs in {"GBP": COSTS, "USD": replace(COSTS, fx_mode="once")}.items():
        res_cur = {}
        for name, filt in variants.items():
            panel.market_ok = base_ok & (macro.allowed(feats, filt).to_numpy() if filt else True)
            usd0 = LIMITS.active_pot * fx[i0] * (1 - costs.deposit)
            res, _ = walk_forward(panel, OOS_START, LIMITS, costs, cash0=usd0)
            pounds = res.equity / fx[i0:]
            ts = trade_stats(res.trades)
            cs = curve_stats(pounds, res.dates, LIMITS.active_pot)
            res_cur[name] = {"trades": ts["trades"], "win_rate": ts["win_rate"], "expectancy_r": ts["expectancy_r"],
                             "annual_return": cs["annual_return"], "sharpe": cs["sharpe"], "max_drawdown": cs["max_drawdown"]}
            print(f"  swing {cur} {name:11} trades {ts['trades']:4}  {ts['expectancy_r'] or 0:+.3f}R  "
                  f"{(cs['annual_return'] or 0) * 100:+.2f}%/yr  Sharpe {cs['sharpe']:.2f}")
        out[cur] = res_cur
    panel.market_ok = base_ok
    verdict = {}
    for n in macro.FILTERS:
        helps = all(out[c][n]["expectancy_r"] is not None and out[c]["base"]["expectancy_r"] is not None
                    and out[c][n]["expectancy_r"] > out[c]["base"]["expectancy_r"] and out[c][n]["trades"] >= 100
                    and out[c][n]["sharpe"] > out[c]["base"]["sharpe"] for c in out)
        verdict[n] = "kept" if helps else "dropped"
    out["verdict"] = verdict
    return out


def robustness(fred_all: dict, kept: list[str]) -> dict:
    """Filters were picked on 2017-2025 and scored on the same years, which
    flatters them. Check each kept filter (and all of them together) in each
    half separately: it must help in both halves, in both currencies."""
    tickers = STOCKS_2017
    everything = sorted(set(tickers) | {"SPY", FX_TICKER})
    data = {t: df[df.index < HOLDOUT_START] for t, df in price_data.load(everything).items()}
    panel = build_panel(data, tickers, earnings=earnings_data.load(), skip_days=LIMITS.earnings_skip_days)
    base_ok = panel.market_ok.copy()
    feats = macro.features(fred_all, panel.dates)
    fx = data[FX_TICKER]["Close"].reindex(panel.dates, method="ffill").to_numpy(dtype=float)
    i0 = int(panel.dates.searchsorted(pd.Timestamp(OOS_START)))
    mid = panel.dates[i0 + (len(panel.dates) - i0) // 2].date().isoformat()
    variants = {"base": [], **{n: [n] for n in kept}}
    if len(kept) > 1:
        variants["all kept together"] = kept
    out = {"split_at": mid, "results": {}}
    for cur, costs in {"GBP": COSTS, "USD": replace(COSTS, fx_mode="once")}.items():
        for name, filters in variants.items():
            mask = base_ok.copy()
            for f in filters:
                mask &= macro.allowed(feats, f).to_numpy()
            panel.market_ok = mask
            res, _ = walk_forward(panel, OOS_START, LIMITS, costs, cash0=LIMITS.active_pot * fx[i0] * (1 - costs.deposit))
            halves = {}
            for label, sel in (("first half", lambda t: t["opened"] < mid), ("second half", lambda t: t["opened"] >= mid)):
                ts = trade_stats([t for t in res.trades if sel(t)])
                halves[label] = {"trades": ts["trades"], "expectancy_r": ts["expectancy_r"]}
            out["results"].setdefault(name, {})[cur] = halves
            print(f"  {cur} {name:18} " + "  ".join(f"{k}: {v['trades']} trades {v['expectancy_r'] or 0:+.3f}R" for k, v in halves.items()))
    panel.market_ok = base_ok
    verdict = {}
    for name in variants:
        if name == "base":
            continue
        verdict[name] = "holds in both halves" if all(
            (out["results"][name][c][h]["expectancy_r"] or -9) > (out["results"]["base"][c][h]["expectancy_r"] or -9)
            for c in ("GBP", "USD") for h in ("first half", "second half")) else "does not hold in both halves"
    out["verdict"] = verdict
    return out


def main() -> None:
    import sys
    if "--robustness" in sys.argv:
        f = OUT / "report_macro.json"
        report = json.loads(f.read_text())
        kept = [n for n, v in report["swing_macro_filters"]["verdict"].items() if v == "kept"]
        report["swing_robustness"] = robustness(fred.load_all(), kept)
        print("Robustness:", report["swing_robustness"]["verdict"])
        f.write_text(json.dumps(report, indent=2, default=str))
        return
    print("Downloading SPY daily history from 1993...")
    spy = price_data.download(["SPY"], start="1993-01-29", folder=LONG)["SPY"]
    events = ev.load()
    fred_all = fred.load_all()
    report = {"event_study": event_study(spy, events),
              "fed_surprise": fed_surprise(spy, fred_all["DGS2"], ev.days_by_kind(events).get("fomc", set()))}
    print(json.dumps(report, indent=1))
    print("Swing strategy with each macro filter (walk-forward 2017 to the holdout)...")
    report["swing_macro_filters"] = swing_filters(fred_all)
    print("Verdict:", report["swing_macro_filters"]["verdict"])
    last = macro.features(fred_all, pd.DatetimeIndex([pd.Timestamp.today().normalize()])).iloc[-1]
    report["today"] = {k: (None if pd.isna(v) else float(v)) for k, v in last.items()}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "report_macro.json").write_text(json.dumps(report, indent=2, default=str))
    print("Saved", OUT / "report_macro.json")


if __name__ == "__main__":
    main()
