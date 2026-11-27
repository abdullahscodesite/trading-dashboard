"""Pattern Agent: looks for repeatable patterns in a list of closed trades.

Input:  trades (from the backtest, or the ones you record yourself), each
        tagged with its source.
Output: for each grouping (ticker, weekday, holding period, market regime,
        setup type, stock vs ETF) the win rate and average return, plus a
        verdict on whether the pattern is real.

To avoid "finding" noise, trades are split by date: the first 70% are used
to spot a pattern and the last 30% to check it. A pattern only "holds up"
if it is statistically clear in the first part and points the same way in
the second.
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime

from app.watchlist import WATCHLIST

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MIN_TRAIN, MIN_TEST, T_CUTOFF = 30, 15, 2.0


def _day(s) -> datetime | None:
    try:
        return datetime.fromisoformat(str(s)[:19])
    except (ValueError, TypeError):
        return None


def features(t: dict) -> dict[str, str]:
    f = {"ticker": t["symbol"]}
    if t["symbol"] in WATCHLIST:
        f["type"] = WATCHLIST[t["symbol"]][1]
    opened, closed = _day(t.get("opened")), _day(t.get("closed"))
    if opened:
        f["weekday bought"] = WEEKDAYS[opened.weekday()]
    days = t.get("hold_days")
    if days is None and opened and closed:
        days = (closed - opened).days
    if days is not None:
        f["holding period"] = "1-3 days" if days <= 3 else "4-10 days" if days <= 10 else "over 10 days"
    for key, label in (("regime", "market"), ("setup", "setup")):
        if t.get(key):
            f[label] = str(t[key])
    return f


def _stats(values: list[float]) -> dict:
    n = len(values)
    if not n:
        return {"n": 0, "win_rate": None, "avg_return": None}
    return {"n": n, "win_rate": sum(v > 0 for v in values) / n * 100, "avg_return": sum(values) / n}


def _t_stat(a: list[float], b: list[float]) -> float:
    if len(a) < 2 or len(b) < 2:
        return 0.0
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va = sum((x - ma) ** 2 for x in a) / (len(a) - 1)
    vb = sum((x - mb) ** 2 for x in b) / (len(b) - 1)
    se = math.sqrt(va / len(a) + vb / len(b))
    return (ma - mb) / se if se else 0.0


def analyse(trades: list[dict], source: str, split: float = 0.7) -> dict:
    """`trades` need: symbol, opened, return_pct. Optional: closed, hold_days,
    regime, setup. `source` is 'backtest' or 'my trades' and labels the output."""
    rows = sorted((t for t in trades if t.get("return_pct") is not None and t.get("opened")),
                  key=lambda t: str(t["opened"]))
    cut = int(len(rows) * split)
    parts = {"train": rows[:cut], "test": rows[cut:]}
    groups: dict[tuple, dict[str, list[float]]] = defaultdict(lambda: {"train": [], "test": []})
    for part, items in parts.items():
        for t in items:
            for dim, value in features(t).items():
                groups[(dim, value)][part].append(t["return_pct"])

    all_train = [t["return_pct"] for t in parts["train"]]
    all_test = [t["return_pct"] for t in parts["test"]]
    findings = []
    for (dim, value), g in groups.items():
        tr, te = g["train"], g["test"]
        # compare the group with every other trade in the same part
        rest_tr, rest_te = _without(all_train, tr), _without(all_test, te)
        t_stat = _t_stat(tr, rest_tr)
        edge_tr = _mean(tr) - _mean(rest_tr) if tr and rest_tr else 0.0
        edge_te = _mean(te) - _mean(rest_te) if te and rest_te else 0.0
        if len(tr) < MIN_TRAIN or len(te) < MIN_TEST:
            verdict = "not enough trades"
        elif abs(t_stat) < T_CUTOFF:
            verdict = "no clear effect"
        elif edge_tr * edge_te > 0:
            verdict = "holds up"
        else:
            verdict = "noise (did not repeat)"
        findings.append({"source": source, "group": dim, "value": value, "verdict": verdict,
                         "direction": "better" if edge_tr > 0 else "worse",
                         "t_stat": round(t_stat, 2), "edge_first_part": edge_tr, "edge_second_part": edge_te,
                         "first_part": _stats(tr), "second_part": _stats(te)})
    order = {"holds up": 0, "noise (did not repeat)": 1, "no clear effect": 2, "not enough trades": 3}
    findings.sort(key=lambda f: (order[f["verdict"]], -abs(f["t_stat"])))
    return {"source": source, "trades": len(rows), "first_part": _stats(all_train),
            "second_part": _stats(all_test), "findings": findings,
            "note": None if len(rows) >= 100 else "Fewer than 100 trades: treat everything here as unproven."}


def _mean(v: list[float]) -> float:
    return sum(v) / len(v) if v else 0.0


def _without(all_values: list[float], group: list[float]) -> list[float]:
    """All values minus one copy of each group value."""
    rest, remove = [], defaultdict(int)
    for v in group:
        remove[v] += 1
    for v in all_values:
        if remove[v]:
            remove[v] -= 1
        else:
            rest.append(v)
    return rest
