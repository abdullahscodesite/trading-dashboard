"""Charts drawn as SVG on the server (no chart library needed).

One y-axis per chart, thin 2px lines, a legend plus labels at the line ends,
quiet gridlines, and a hover read-out added by static/app.js.
"""
from __future__ import annotations

import json
import math
from html import escape

from markupsafe import Markup

SERIES = ["#3987e5", "#d95926", "#199e70", "#c98500"]   # fixed order: colour follows the series
MARKER = {"dip": "#d95926", "gap_down": "#d95926", "drawdown_20": "#d95926",
          "spike": "#199e70", "gap_up": "#199e70", "volume_spike": "#c98500"}
MARKER_LEGEND = [("#d95926", "Dip, gap down or 20% drawdown"), ("#199e70", "Spike or gap up"),
                 ("#c98500", "Unusual volume")]
W, H, LEFT, RIGHT, TOP, BOTTOM = 880, 300, 62, 150, 12, 26


def nice_ticks(lo: float, hi: float, n: int = 5) -> list[float]:
    if hi <= lo:
        hi = lo + 1
    step = 10 ** math.floor(math.log10((hi - lo) / n))
    step *= next(m for m in (1, 2, 2.5, 5, 10) if (hi - lo) / (step * m) <= n)
    first = math.ceil(lo / step) * step
    return [first + i * step for i in range(int((hi - first) / step) + 1)]


def money(v: float, prefix: str) -> str:
    return f"{prefix}{v:,.0f}" if abs(v) >= 1000 else f"{prefix}{v:,.2f}"


def thin(dates: list[str], series: list[tuple[str, list[float]]], limit: int = 420):
    k = max(1, math.ceil(len(dates) / limit))
    keep = sorted(set(range(0, len(dates), k)) | {len(dates) - 1})
    return [dates[i] for i in keep], [(n, [v[i] for i in keep]) for n, v in series], keep


def line_chart(dates: list[str], series: list[tuple[str, list[float]]], prefix: str = "£",
               markers: list[dict] | None = None, title: str = "", time_axis: bool = False, suffix: str = "") -> Markup:
    """`markers`: [{"date", "kind", "href", "title"}] drawn on the first series.
    `time_axis`: dates are 'YYYY-MM-DD HH:MM' within one day; label each hour.
    `suffix`: for values that are not money, e.g. '%' (then `prefix` should be '')."""
    if len(dates) < 2:
        return Markup('<p class="muted">Not enough data for a chart yet.</p>')
    full_dates = dates
    dates, series, _ = thin(dates, series)
    fmt = (lambda v: f"{v:,.1f}{suffix}") if suffix else (lambda v: money(v, prefix))  # noqa: E731
    values = [v for _, vs in series for v in vs if v is not None and not math.isnan(v)]
    ticks = nice_ticks(min(values), max(values))
    lo, hi = min(ticks[0], min(values)), max(ticks[-1], max(values))
    pw, ph = W - LEFT - RIGHT, H - TOP - BOTTOM
    x = lambda i: LEFT + pw * i / (len(dates) - 1)  # noqa: E731
    y = lambda v: TOP + ph * (1 - (v - lo) / (hi - lo))  # noqa: E731

    out = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{escape(title)}">']
    for t in ticks:
        out.append(f'<line class="grid" x1="{LEFT}" x2="{W - RIGHT}" y1="{y(t):.1f}" y2="{y(t):.1f}"/>'
                   f'<text class="axis" x="{LEFT - 8}" y="{y(t) + 4:.1f}" text-anchor="end">{fmt(t)}</text>')
    last_label = None
    for i, d in enumerate(dates):  # a label at each new year, or each new month on short charts
        label = (d[11:13] + ":00") if time_axis else d[:4] if len(dates) > 300 or dates[0][:4] != dates[-1][:4] else d[:7]
        if label != last_label and i:
            if x(i) < W - RIGHT - 20:
                out.append(f'<text class="axis" x="{x(i):.1f}" y="{H - 8}" text-anchor="middle">{label}</text>')
        last_label = label
    ends = []
    for k, (name, vs) in enumerate(series):
        color = SERIES[k % len(SERIES)]
        pts = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(vs) if v is not None and not math.isnan(v))
        out.append(f'<polyline class="line" stroke="{color}" points="{pts}"/>')
        last_v = next((v for v in reversed(vs) if v is not None and not math.isnan(v)), None)
        if last_v is not None:
            ends.append([y(last_v), name, color, last_v])
    ends.sort()
    for a, b in zip(ends, ends[1:]):  # keep end labels from overlapping
        b[0] = max(b[0], a[0] + 15)
    for ey, name, color, v in ends:
        out.append(f'<circle cx="{W - RIGHT + 8}" cy="{ey - 4:.1f}" r="4" fill="{color}"/>'
                   f'<text class="endlabel" x="{W - RIGHT + 16}" y="{ey:.1f}">{escape(name[:14])} {fmt(v)}</text>')
    index = {d: i for i, d in enumerate(dates)}
    for m in markers or []:
        near = min(dates, key=lambda d: abs(_ord(d) - _ord(m["date"]))) if m["date"] not in index else m["date"]
        i = index[near]
        v = series[0][1][i]
        if v is None or math.isnan(v):
            continue
        out.append(f'<a href="{escape(m["href"])}"><circle class="marker" cx="{x(i):.1f}" cy="{y(v):.1f}" r="5" '
                   f'fill="{MARKER.get(m["kind"], SERIES[3])}"><title>{escape(m["title"])}</title></circle></a>')
    out.append(f'<line class="cross" y1="{TOP}" y2="{H - BOTTOM}" x1="0" x2="0"/></svg>')

    legend = ""
    if len(series) > 1:
        legend = '<div class="legend">' + "".join(
            f'<span><i style="background:{SERIES[k % len(SERIES)]}"></i>{escape(n)}</span>'
            for k, (n, _) in enumerate(series)) + "</div>"
    if markers:
        legend += '<div class="legend">' + "".join(
            f'<span><i class="dot" style="background:{c}"></i>{t}</span>' for c, t in MARKER_LEGEND) + "</div>"
    payload = json.dumps({"dates": dates, "prefix": prefix, "suffix": suffix, "left": LEFT, "right": RIGHT, "width": W,
                          "series": [{"name": n, "color": SERIES[k % len(SERIES)], "values": vs}
                                     for k, (n, vs) in enumerate(series)]})
    return Markup(f'<figure class="chart" data-count="{len(full_dates)}">{legend}{"".join(out)}'
                  f'<div class="tip" hidden></div><script type="application/json">{payload}</script></figure>')


def _ord(d: str) -> int:
    return int(d[:4]) * 372 + int(d[5:7]) * 31 + int(d[8:10])


def bars(items: list[tuple[str, float, str]], unit: str = "%") -> Markup:
    """Horizontal bars around zero. items: (label, value, note). Blue is above zero, orange below."""
    if not items:
        return Markup('<p class="muted">Nothing to show yet.</p>')
    top = max(abs(v) for _, v, _ in items) or 1
    rows = []
    for label, v, note in items:
        width = abs(v) / top * 50
        side = f"left:50%;width:{width:.1f}%;background:{SERIES[0]}" if v >= 0 else \
               f"right:50%;width:{width:.1f}%;background:{SERIES[1]}"
        rows.append(f'<div class="bar-row" title="{escape(note)}"><span class="bar-label">{escape(label)}</span>'
                    f'<span class="bar-track"><i class="{"pos" if v >= 0 else "neg"}" style="{side}"></i></span>'
                    f'<span class="bar-value">{v:+.2f}{unit}</span><span class="muted bar-note">{escape(note)}</span></div>')
    return Markup('<div class="bars">' + "".join(rows) + "</div>")
