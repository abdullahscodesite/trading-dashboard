"""Walk-forward backtest of the full system against do-nothing portfolios.

    .venv\\Scripts\\python -m scripts.run_backtest            (downloads prices first)
    .venv\\Scripts\\python -m scripts.run_backtest --cached   (reuses saved prices)
    .venv\\Scripts\\python -m scripts.run_backtest --cached --holdout
        Tests the locked-away final year. This can be run ONCE only.

Without --holdout, every price from HOLDOUT_START onwards is removed before
anything is calculated, so the final year cannot influence any choice.

Everything is reported in pounds. The active pot is converted to dollars
once at the start (paying the conversion fee), traded in dollars, and
valued back in pounds at each day's exchange rate.
"""
import argparse
import json
from dataclasses import replace
from datetime import datetime

import numpy as np
import pandas as pd

from app.agents import history, macro, pattern
from app.backtest.benchmarks import lump_sum, monthly
from app.backtest.engine import build_panel, walk_forward
from app.backtest.metrics import curve_stats, monte_carlo, trade_stats, yearly_returns
from app.config import CORE_MIX, COSTS, DATA_DIR, FX_TICKER, HOLDOUT_START, LAZY_MONTHS, LIMITS
from app.data import earnings as earnings_data
from app.data import fred
from app.data import prices as price_data
from app.watchlist import STOCKS_2017, WATCHLIST

OOS_START = "2017-01-01"
OUT = DATA_DIR / "backtest"
MARKER = OUT / "holdout_used.json"
OPEN = "still open at end of test"
POUND_BUY = replace(COSTS, fx_mode="per_trade")   # pounds going into an investment: spread + conversion
DOLLAR = replace(COSTS, fx_mode="once")            # comparison: convert once into a dollar balance
VERSIONS = {
    "fixed_2017": ("Largest 35 US stocks as of January 2017 (did not know the future)", STOCKS_2017),
    "hand_picked": ("Hand-picked watchlist (chosen with hindsight)", list(WATCHLIST)),
}


def stats(eq: np.ndarray, dates, start: float, k: int) -> dict:
    begin = start if k == 0 else eq[k - 1]
    return {"stats": curve_stats(eq[k:], dates[k:], begin), "yearly": yearly_returns(eq[k:], dates[k:], begin)}


def evaluate(panel, costs, fx: np.ndarray, i0: int, k: int, core: np.ndarray, period_start: str) -> dict:
    usd0 = LIMITS.active_pot * fx[i0] * (1 - costs.deposit)
    res, log = walk_forward(panel, OOS_START, LIMITS, costs, cash0=usd0)
    pounds = res.equity / fx[i0:]
    trades = [t for t in res.trades if t["opened"] >= period_start]
    closed = [t for t in trades if t["exit_reason"] != OPEN]
    return {
        "active": stats(pounds, res.dates, LIMITS.active_pot, k),
        "system": stats(core + pounds, res.dates, LIMITS.pot, k),
        "trade_stats": trade_stats(trades), "avg_exposure": float(res.exposure[k:].mean()),
        "vetoes": res.vetoes, "kill_switch_dates": [d for d in res.kills if d >= period_start],
        "walk_forward_choices": [w for w in log if w["to"] >= period_start],
        "monte_carlo": monte_carlo(closed, runs=1000),
        "_curves": (core + pounds, pounds), "_trades": trades, "_closed": closed,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cached", action="store_true")
    ap.add_argument("--holdout", action="store_true")
    args = ap.parse_args()
    if args.holdout and MARKER.exists():
        raise SystemExit(f"The holdout year was already tested on {json.loads(MARKER.read_text())['at']}. "
                         "It can only be used once; the saved result is in data/backtest/report_holdout.json.")

    traded = sorted(set(WATCHLIST) | set(STOCKS_2017))
    stocks = [t for t in traded if WATCHLIST.get(t, ("", "stock"))[1] == "stock"]
    everything = traded + list(CORE_MIX) + [FX_TICKER]
    if args.cached:
        data, earnings = price_data.load(everything), earnings_data.load()
    else:
        data, earnings = price_data.download(everything), earnings_data.download(stocks)
    notes = price_data.quality_report(data, everything)
    notes += [f"{t}: no earnings dates, so the earnings filter is off for it" for t in stocks if not earnings.get(t)]
    if not args.holdout:
        data = {t: df[df.index < HOLDOUT_START] for t, df in data.items()}
    missing = [t for t in everything if t not in data]
    if missing:
        raise SystemExit(f"No price data for: {', '.join(missing)}")
    print(f"Prices: {len(traded)} instruments, {data['SPY'].index[0].date()} to {data['SPY'].index[-1].date()}"
          + ("" if args.holdout else f"  (final year from {HOLDOUT_START} locked away)"))
    for n in notes:
        print("  data note:", n)

    all_dates = data["SPY"].index
    fx = data[FX_TICKER]["Close"].reindex(all_dates, method="ffill").to_numpy(dtype=float)
    i0 = int(all_dates.searchsorted(pd.Timestamp(OOS_START)))
    dates = all_dates[i0:]
    k = int(dates.searchsorted(pd.Timestamp(HOLDOUT_START))) if args.holdout else 0
    period_start = HOLDOUT_START if args.holdout else dates[0].date().isoformat()
    pot = LIMITS.pot

    core = lump_sum(data, CORE_MIX, LIMITS.core_pot, dates, POUND_BUY)
    bench_curves = {
        "85% core + 15% left in cash": core + LIMITS.active_pot,
        "Lazy portfolio (monthly buys)": monthly(data, CORE_MIX, pot, dates, POUND_BUY, LAZY_MONTHS),
        "S&P 500 ETF bought on day one": lump_sum(data, {"VUSA.L": 1.0}, pot, dates, POUND_BUY),
    }
    report = {
        "kind": "holdout" if args.holdout else "tuning",
        "period": [dates[k].date().isoformat(), dates[-1].date().isoformat()],
        "pot": pot, "active_pot": LIMITS.active_pot, "core_pct": LIMITS.core_pct, "core_mix": CORE_MIX,
        "currency": LIMITS.currency,
        "costs": {"spread_and_slippage_per_side": COSTS.pct_per_side, "commission": COSTS.commission,
                  "currency_fee": COSTS.fx_pct, "currency_mode": COSTS.fx_mode},
        "benchmarks": {name: stats(c, dates, pot, k) for name, c in bench_curves.items()},
        "versions": {}, "data_notes": notes,
    }
    curves = pd.DataFrame({"date": dates[k:], **{n: c[k:] for n, c in bench_curves.items()}})

    try:
        allow = macro.swing_allowed(macro.features(fred.load_all(), data["SPY"].index))
        allow.index = data["SPY"].index
        report["macro_filters"] = {n: macro.FILTERS[n][0] for n in macro.SWING_FILTERS}
        report["macro_filter_days_blocked_pct"] = float((~allow[allow.index >= OOS_START]).mean() * 100)
    except RuntimeError as e:
        allow = None
        report["data_notes"].append(f"Macro filters off: FRED data unavailable ({e})")
    for key, (label, tickers) in VERSIONS.items():
        print(f"Running: {label}...")
        panel = build_panel(data, tickers, earnings=earnings, skip_days=LIMITS.earnings_skip_days, allow=allow)
        main_run = evaluate(panel, COSTS, fx, i0, k, core, period_start)
        fee_run = evaluate(panel, DOLLAR, fx, i0, k, core, period_start)
        if key == "fixed_2017":
            plain = build_panel(data, tickers, earnings=earnings, skip_days=LIMITS.earnings_skip_days)
            main_run["without_macro_filters"] = {
                cur: {m: run[m] for m in ("active", "trade_stats")}
                for cur, run in (("GBP", evaluate(plain, COSTS, fx, i0, k, core, period_start)),
                                 ("USD", evaluate(plain, DOLLAR, fx, i0, k, core, period_start)))}
            dollar_fee = evaluate(panel, replace(COSTS, commission=1.0), fx, i0, k, core, period_start)
            main_run["with_1_dollar_commission"] = {m: dollar_fee[m] for m in ("active", "trade_stats")}
        system, active = main_run.pop("_curves")
        curves[f"system_{key}"], curves[f"active_{key}"] = system[k:], active[k:]
        trades, closed = main_run.pop("_trades"), main_run.pop("_closed")
        main_run["patterns"] = pattern.analyse(closed, source="backtest")
        main_run["dollar_balance"] = {m: fee_run[m] for m in ("active", "system", "trade_stats", "kill_switch_dates")}
        main_run["trades_list"] = trades
        report["versions"][key] = {"label": label, "instruments": tickers, **main_run}

    if not args.holdout:
        live = list(WATCHLIST)
        events = pd.concat([history.find_events(data[t]).assign(symbol=t) for t in live], ignore_index=True)
        ordinary = pd.concat([data[t]["Close"].shift(-20) / data[t]["Close"] - 1 for t in live]).dropna()
        report["history_base_rates"] = history.base_rates(events)
        report["ordinary_days_20"] = {"median": float(ordinary.median()), "pct_up": float((ordinary > 0).mean() * 100)}

    OUT.mkdir(parents=True, exist_ok=True)
    tag = report["kind"]
    for key, v in report["versions"].items():
        pd.DataFrame(v.pop("trades_list")).to_csv(OUT / f"trades_{tag}_{key}.csv", index=False)
    curves.to_csv(OUT / f"equity_{tag}.csv", index=False)
    if not args.holdout:
        events.to_csv(OUT / "history_events.csv", index=False)
    (OUT / f"report_{tag}.json").write_text(json.dumps(report, indent=2, default=str))
    if args.holdout:
        MARKER.write_text(json.dumps({"at": datetime.now().isoformat(timespec="seconds")}))
    print_report(report)
    print(f"\nSaved to {OUT}")


def pc(v, d=1) -> str:
    return "n/a" if v is None else f"{v * 100:.{d}f}%"


def line(name: str, s: dict) -> str:
    return (f"{name:46}{pc(s['total_return']):>9}{pc(s['annual_return']):>10}{pc(s['max_drawdown']):>10}"
            f"{s['sharpe']:>8.2f}{s['final_value']:>13,.0f}")


def print_report(r: dict) -> None:
    title = "HOLDOUT YEAR (never used for tuning)" if r["kind"] == "holdout" else "Walk-forward backtest"
    print(f"\n=== {title}, {r['period'][0]} to {r['period'][1]}, in pounds ===")
    print(f"Pot {r['pot']:,.2f}: {r['core_pct']:.0%} core in {r['core_mix']}, active pot {r['active_pot']:,.2f}")
    print(f"{'':46}{'Total':>9}{'Per year':>10}{'Max drop':>10}{'Sharpe':>8}{'Final value':>13}")
    for name, b in r["benchmarks"].items():
        print(line(name, b["stats"]))
    for key, v in r["versions"].items():
        t, p = v["trade_stats"], v["dollar_balance"]
        print(f"\n--- {v['label']} ---")
        print(line("System (85% core + 15% active)", v["system"]["stats"]))
        print(line("Active pot on its own, pound balance (fee/trade)", v["active"]["stats"]))
        print(line("Active pot on its own, dollar balance (fee once)", p["active"]["stats"]))
        if not t["trades"]:
            print("No active trades in this period.")
            continue
        pf = t["profit_factor"]
        print(f"Trades {t['trades']} (plus {t['still_open']} still open), win rate {t['win_rate']:.1f}%, "
              f"average win ${t['avg_win']:,.2f} ({t['avg_win_pct']:.2f}%), average loss ${t['avg_loss']:,.2f} "
              f"({t['avg_loss_pct']:.2f}%)")
        print(f"Expectancy after costs ${t['expectancy']:,.2f} per trade ({t['expectancy_pct']:.2f}%, "
              f"{t['expectancy_r']:.2f}R), profit factor {'n/a' if pf is None else format(pf, '.2f')}, "
              f"average hold {t['avg_hold_days']:.1f} days, average invested {pc(v['avg_exposure'])} of the active pot")
        if t["expectancy_warning"]:
            print("WARNING:", t["expectancy_warning"])
        pt = p["trade_stats"]
        if pt["trades"]:
            print(f"Dollar balance: {pt['trades']} trades, expectancy {pt['expectancy_r']:.2f}R, "
                  f"kill switch trips {len(p['kill_switch_dates'])}")
        if "without_macro_filters" in v:
            for cur, w in v["without_macro_filters"].items():
                print(line(f"Without macro filters, {cur}", w["active"]["stats"]),
                      f"  {w['trade_stats']['trades']} trades, {w['trade_stats']['expectancy_r'] or 0:+.2f}R")
            c1 = v["with_1_dollar_commission"]
            print(line("GBP with $1 commission per side", c1["active"]["stats"]),
                  f"  {c1['trade_stats']['expectancy_r'] or 0:+.2f}R")
        print("Exits:", t["exit_reasons"])
        print("Vetoes (whole run):", v["vetoes"])
        print("Kill switch tripped on:", v["kill_switch_dates"] or "never")
        m = v["monte_carlo"]
        if m.get("runs"):
            print(f"Monte Carlo, {m['runs']} runs on {m['trades']} trades. Reshuffled: typical max drop "
                  f"{pc(m['reshuffle']['median_drawdown'])}, bad case {pc(m['reshuffle']['bad_case_drawdown'])}, "
                  f"worst {pc(m['reshuffle']['worst_drawdown'])}. Resampled total return: poor "
                  f"{pc(m['resample']['poor_case_return'])}, typical {pc(m['resample']['median_return'])}, good "
                  f"{pc(m['resample']['good_case_return'])}, chance of loss {m['resample']['chance_of_loss']:.1f}%")
        shown = [f for f in v["patterns"]["findings"] if f["verdict"] == "holds up"]
        print("Patterns that held up:", "; ".join(f"{f['group']} = {f['value']} ({f['direction']})" for f in shown) or "none")

    keys = list(r["versions"])
    cols = list(r["benchmarks"]) + [f"System, {k}" for k in keys] + [f"Active, {k}" for k in keys]
    series = ([b["yearly"] for b in r["benchmarks"].values()] + [r["versions"][k]["system"]["yearly"] for k in keys]
              + [r["versions"][k]["active"]["yearly"] for k in keys])
    print("\nYear  " + "".join(f"{c[:21]:>23}" for c in cols))
    for y in series[0]:
        print(f"{y}  " + "".join(f"{pc(s.get(y)):>23}" for s in series))
    if r["kind"] == "holdout":
        return
    print("\nSettings chosen in the last four walk-forward windows (fixed 2017 list):")
    for w in r["versions"][keys[0]]["walk_forward_choices"][-4:]:
        print(f"  {w['from']} to {w['to']}: stop {w['stop_mult']} ATR, target {w['reward_to_risk']}x, "
              f"hold {w['max_hold']}d, {w['setups']} (training Sharpe {w['train_sharpe']})")


if __name__ == "__main__":
    main()
