"""Walk-forward backtest of the day-trading rules, in GBP and USD, after costs.

    .venv\\Scripts\\python -m scripts.run_daytrade_backtest            (re-downloads intraday bars first)
    .venv\\Scripts\\python -m scripts.run_daytrade_backtest --cached   (uses the archive)
    .venv\\Scripts\\python -m scripts.run_daytrade_backtest --cached --holdout
        Tests the locked-away last 10 sessions ONCE with the final rules.

Two datasets (the only free intraday data, see app/data/intraday.py):
  * 1-hour bars, about 2 years: the main test. The opening range is the
    first hour; exits happen at the close of the 15:30 bar (16:00), a little
    later than the live 15:50 rule.
  * 5-minute bars, about 42 sessions: the precise version. Too short to
    trust; shown as a check only.

Steps, on each dataset and in each currency:
  1. Each setup on its own, and all setups together (the "base").
  2. Each feature switched on, compared with the base. A feature is kept
     only if it raises the average result per trade (R) after costs in BOTH
     currencies and still leaves at least 30 test trades.
  3. Event days: trade normally, half size, or stay out.
  4. The final rules (base + kept features + best event policy), with and
     without the option to stay out of a window, a $1 commission check and
     a Monte Carlo test. "Doing nothing" (no trades, £0) is the comparison.
"""
from __future__ import annotations

import argparse
import json
from dataclasses import replace
from datetime import datetime

import numpy as np
import pandas as pd

from app.agents import daytrade as dt, macro
from app.backtest import intraday as bt
from app.config import DATA_DIR, FX_TICKER, INTRADAY_HOLDOUT, LIMITS, in_intraday_holdout
from app.data import events as ev, fred, intraday, prices as price_data
from app.watchlist import WATCHLIST

OUT = DATA_DIR / "backtest"
MARKER = OUT / "daytrade_holdout_used.json"
HIGH_RISK = ("fomc", "cpi", "jobs", "boe")
SETTINGS = {"1h": {"train": 120, "test": 20, "min_trades": 20},
            "5m": {"train": 15, "test": 5, "min_trades": 10}}


def candidates(interval: str, tickers: list[str]) -> pd.DataFrame:
    data = intraday.load(tickers, interval)
    parts = [dt.candidates(dt.prepare(df), t) for t, df in data.items()]
    c = pd.concat([p for p in parts if len(p)], ignore_index=True)
    c["entry_time"], c["exit_time"] = pd.to_datetime(c["entry_time"]), pd.to_datetime(c["exit_time"])
    return c


def feature_variants(setups: tuple[str, ...]) -> dict[str, dict]:
    base = bt.grid(setups)
    v = {
        "Intraday ATR stop (2 x ATR instead of the range stop)": bt.grid(setups, stop_modes=("range", "atr")),
        "Relative volume at least 1.5": bt.with_fixed(base, rvol_min=1.5),
        "Gap up at least 0.5%": bt.with_fixed(base, gap_min=0.005),
        "Signal above VWAP": bt.with_fixed(base, above_vwap=True),
        "Signal above the pre-market high": bt.with_fixed(base, above_pmh=True),
    }
    for name, (label, _) in macro.FILTERS.items():
        v[f"Macro: {label}"] = bt.with_fixed(base, macro=name)
    return {k: {"configs": cfgs} for k, cfgs in v.items()}


def summarise(trades: pd.DataFrame, log: list[dict], pot: float, sessions: int) -> dict:
    s = bt.stats(trades, pot, sessions)
    s["windows"] = len(log)
    s["windows_stayed_out"] = sum(w["stay_out"] for w in log)
    return s


def run_dataset(interval: str, cands: pd.DataFrame, days: list[str], ctx: dict, holdout: bool) -> dict:
    p = SETTINGS[interval]
    pot, fx, windows, event_days, macro_ok = ctx["pot"], ctx["fx"], ctx["windows"], ctx["event_days"], ctx["macro_ok"]
    setups = dt.setups_for(60 if interval == "1h" else 5)
    out: dict = {"sessions": len(days), "from": days[0], "to": days[-1], "setups": list(setups), "currencies": {}}

    def wf(configs, costs, stay_out=False, rules=bt.DayRules(), days_=days, train=p["train"], test=p["test"]):
        return bt.walk_forward(cands, configs, days_, pot, fx, costs, rules, event_days, windows, macro_ok,
                               train=train, test=test, min_trades=p["min_trades"], allow_stay_out=stay_out)

    for cur, costs in bt.cost_sets().items():
        r: dict = {"cost_label": costs.name}
        base_cfgs = bt.grid(setups)
        base_t, base_log = wf(base_cfgs, costs)
        oos_sessions = len(days) - p["train"]
        r["base"] = summarise(base_t, base_log, pot, oos_sessions)
        r["per_setup"] = {s: summarise(*wf(bt.grid((s,)), costs), pot, oos_sessions) for s in setups}
        feats = {}
        for name, item in feature_variants(setups).items():
            t, log = wf(item["configs"], costs)
            feats[name] = summarise(t, log, pot, oos_sessions)
        r["features"] = feats
        r["events"] = {pol: summarise(*wf(bt.with_fixed(base_cfgs, events=pol), costs), pot, oos_sessions)
                       for pol in ("trade", "half", "skip")}
        if not base_t.empty:
            on = base_t["day"].isin(event_days)
            r["event_vs_normal_days"] = {"event_days": bt.stats(base_t[on], pot), "normal_days": bt.stats(base_t[~on], pot)}
            r["by_hour"] = bt.by_hour(base_t)
        out["currencies"][cur] = r

    # keep a feature only if it helps in both currencies with enough trades
    kept, dropped = [], []
    base_exp = {c: out["currencies"][c]["base"]["expectancy_r"] for c in out["currencies"]}
    for name in out["currencies"]["GBP"]["features"]:
        res = {c: out["currencies"][c]["features"][name] for c in out["currencies"]}
        helps = all(res[c]["trades"] >= 30 and res[c]["expectancy_r"] is not None and base_exp[c] is not None
                    and res[c]["expectancy_r"] > base_exp[c] for c in res)
        why = "; ".join(f"{c}: {('n/a' if res[c]['expectancy_r'] is None else format(res[c]['expectancy_r'], '+.3f'))}R "
                        f"vs base {('n/a' if base_exp[c] is None else format(base_exp[c], '+.3f'))}R, {res[c]['trades']} trades"
                        for c in res)
        (kept if helps else dropped).append({"feature": name, "detail": why})
    out["kept_features"], out["dropped_features"] = kept, dropped

    # the event policy with the best GBP result
    pols = out["currencies"]["GBP"]["events"]
    best_pol = max(pols, key=lambda k: -9 if pols[k]["expectancy_r"] is None else pols[k]["expectancy_r"])
    out["event_policy"] = best_pol

    final = bt.grid(setups, stop_modes=("range", "atr") if any(k["feature"].startswith("Intraday ATR") for k in kept) else ("range",))
    for k in kept:
        f = k["feature"]
        if f.startswith("Relative volume"):
            final = bt.with_fixed(final, rvol_min=1.5)
        elif f.startswith("Gap up"):
            final = bt.with_fixed(final, gap_min=0.005)
        elif f.startswith("Signal above VWAP"):
            final = bt.with_fixed(final, above_vwap=True)
        elif f.startswith("Signal above the pre-market"):
            final = bt.with_fixed(final, above_pmh=True)
        elif f.startswith("Macro: "):
            name = next(n for n, (lab, _) in macro.FILTERS.items() if f == f"Macro: {lab}")
            final = bt.with_fixed(final, macro=name)
    final = bt.with_fixed(final, events=best_pol)
    out["final_rules"] = sorted({c.label() for c in final})[:6]
    out["final"] = {}
    for cur, costs in bt.cost_sets().items():
        t_all, log_all = wf(final, costs, stay_out=False)
        t_out, log_out = wf(final, costs, stay_out=True)
        fin = {"always_trading": summarise(t_all, log_all, pot, len(days) - p["train"]),
               "with_stay_out_option": summarise(t_out, log_out, pot, len(days) - p["train"]),
               "monte_carlo_always_trading": bt.monte_carlo_days(t_all, pot),
               "windows": log_out}
        if cur == "GBP":
            t1, l1 = wf(final, replace(costs, commission_usd=1.0), stay_out=False)
            fin["with_1_dollar_commission"] = summarise(t1, l1, pot, len(days) - p["train"])
            if not t_all.empty:
                t_all.to_csv(OUT / f"daytrade_trades_{interval}_GBP.csv", index=False)
        out["final"][cur] = fin
    out["_final_configs"] = final
    return out


def holdout_test(interval: str, cands: pd.DataFrame, train_days: list[str], test_days: list[str], final, ctx) -> dict:
    """Pick the config on the last training window, trade the held-out sessions once."""
    p = SETTINGS[interval]
    res = {}
    for cur, costs in bt.cost_sets().items():
        t, log = bt.walk_forward(cands, final, train_days[-p["train"]:] + test_days, ctx["pot"], ctx["fx"], costs,
                                 bt.DayRules(), ctx["event_days"], ctx["windows"], ctx["macro_ok"],
                                 train=p["train"], test=len(test_days), min_trades=p["min_trades"], allow_stay_out=False)
        res[cur] = summarise(t, log, ctx["pot"], len(test_days))
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cached", action="store_true")
    ap.add_argument("--holdout", action="store_true")
    args = ap.parse_args()
    if args.holdout and MARKER.exists():
        raise SystemExit("The day-trading holdout was already used on " + json.loads(MARKER.read_text())["at"])
    tickers = list(WATCHLIST)
    if not args.cached:
        for iv in ("1h", "5m", "1m"):
            intraday.update_archive(tickers, iv)
    events = ev.load(max_age_days=0 if not args.cached else 7)
    high = [e for e in events if e["kind"] in HIGH_RISK]
    fxs = price_data.load([FX_TICKER])[FX_TICKER]["Close"]
    fx = {d.date().isoformat(): float(v) for d, v in fxs.items()}
    pot = LIMITS.active_pot
    report = {"kind": "holdout" if args.holdout else "tuning", "run_at": datetime.now().isoformat(timespec="seconds"),
              "active_pot_gbp": pot, "rules": bt.DayRules().__dict__,
              "costs": {k: {"per_side": v.side, "label": v.name} for k, v in bt.cost_sets().items()},
              "intraday_holdout": INTRADAY_HOLDOUT, "datasets": {}}
    for iv in ("1h", "5m"):
        print(f"Building candidate trades from {iv} bars...")
        cands = candidates(iv, tickers)
        all_days = sorted(cands["day"].unique())
        days = [d for d in all_days if not in_intraday_holdout(d)]
        hold_days = [d for d in all_days if in_intraday_holdout(d)]
        mf = macro.features(fred.load_all(), pd.DatetimeIndex(all_days))
        macro_ok = {n: {d.date().isoformat() for d, ok in macro.allowed(mf, n).items() if ok} for n in macro.FILTERS}
        ctx = {"pot": pot, "fx": fx, "windows": bt.event_windows(high, bt.DayRules()),
               "event_days": {e["day"] for e in high}, "macro_ok": macro_ok}
        print(f"  {len(cands):,} candidate trades over {len(days)} sessions ({len(hold_days)} held out)")
        res = run_dataset(iv, cands, days, ctx, args.holdout)
        final = res.pop("_final_configs")
        if args.holdout and hold_days:
            res["holdout"] = holdout_test(iv, cands, days, hold_days, final, ctx)
        report["datasets"][iv] = res
        print_dataset(iv, res)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"report_daytrade_{report['kind']}.json").write_text(json.dumps(report, indent=2, default=str))
    if args.holdout:
        MARKER.write_text(json.dumps({"at": datetime.now().isoformat(timespec="seconds")}))
    print(f"\nSaved to {OUT}")


def fmt(s: dict) -> str:
    if not s or not s.get("trades"):
        return "no trades"
    return (f"{s['trades']:>4} trades, win {s['win_rate']:5.1f}%, {s['expectancy_r']:+.3f}R/trade "
            f"(costs {s['avg_cost_r']:.2f}R), total £{s['total_gbp']:+,.0f} ({s['total_pct']:+.2f}% of pot), "
            f"max drop {s['max_drawdown_pct']:.2f}%")


def print_dataset(iv: str, r: dict) -> None:
    print(f"\n=== {iv} bars: {r['sessions']} sessions {r['from']} to {r['to']} ===")
    for cur, c in r["currencies"].items():
        print(f"--- {cur}: {c['cost_label']}")
        print("  Base (all setups)       ", fmt(c["base"]))
        for s, v in c["per_setup"].items():
            print(f"  Setup {s:18}", fmt(v))
        for name, v in c["features"].items():
            print(f"  + {name[:52]:52}", fmt(v))
        for pol, v in c["events"].items():
            print(f"  Event days: {pol:12}", fmt(v))
        if "event_vs_normal_days" in c:
            print("  Base trades on event days ", fmt(c["event_vs_normal_days"]["event_days"]))
            print("  Base trades on other days ", fmt(c["event_vs_normal_days"]["normal_days"]))
    print("Kept:", [k["feature"] for k in r["kept_features"]] or "none")
    print("Event policy:", r["event_policy"])
    for cur, f in r["final"].items():
        print(f"FINAL {cur} always trading   ", fmt(f["always_trading"]))
        print(f"FINAL {cur} with stay-out    ", fmt(f["with_stay_out_option"]),
              f"(stayed out of {f['with_stay_out_option']['windows_stayed_out']}/{f['with_stay_out_option']['windows']} windows)")
        mc = f["monte_carlo_always_trading"]
        if mc.get("runs"):
            print(f"  Monte Carlo: median {mc['median_total_pct']:+.2f}%, poor {mc['poor_case_total_pct']:+.2f}%, "
                  f"good {mc['good_case_total_pct']:+.2f}%, chance of beating doing nothing {mc['chance_beats_doing_nothing_pct']:.0f}%")
        if "with_1_dollar_commission" in f:
            print(f"  With $1 commission per side   ", fmt(f["with_1_dollar_commission"]))
    if "holdout" in r:
        for cur, s in r["holdout"].items():
            print(f"HOLDOUT {cur}: ", fmt(s))


if __name__ == "__main__":
    main()
