"""Monetary policy features, the economic calendar and the FRED cache."""
from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from app.agents import macro
from app.data import events as ev, fred


def fake_fred(cpi_step=0.2, ff=(5.0, 5.0)):
    m = pd.date_range("2020-01-01", "2026-10-01", freq="MS")
    d = pd.date_range("2020-01-01", "2026-11-18", freq="D")
    q = pd.date_range("2020-01-01", "2026-07-01", freq="QS")
    return {"DFF": pd.Series(np.linspace(*ff, len(d)), d), "T10Y2Y": pd.Series(0.5, d), "DGS2": pd.Series(4.0, d),
            "CPIAUCSL": pd.Series(100 * np.cumprod(np.full(len(m), 1 + cpi_step / 100)), m),
            "PCEPILFE": pd.Series(100 * np.cumprod(np.full(len(m), 1.0025)), m),
            "GDPC1": pd.Series(101.0, q), "GDPPOT": pd.Series(100.0, pd.date_range("2020-01-01", "2030-01-01", freq="QS"))}


def test_taylor_rule_formula():
    # Taylor (1993): r* 2 + inflation 3 + 0.5 x (3 - 2) + 0.5 x output gap 1 = 6
    assert macro.taylor_rate(3.0, 1.0) == pytest.approx(6.0)
    assert macro.taylor_rate(2.0, 0.0) == pytest.approx(4.0)


def test_features_and_taylor_gap():
    f = macro.features(fake_fred(), pd.DatetimeIndex(["2026-11-18"])).iloc[-1]
    core = (1.0025 ** 12 - 1) * 100
    assert f["output_gap"] == pytest.approx(1.0)
    assert f["taylor_rate"] == pytest.approx(macro.taylor_rate(core, 1.0))
    assert f["taylor_gap"] == pytest.approx(5.0 - f["taylor_rate"])
    assert f["curve"] == 0.5 and abs(f["ff_trend"]) < 1e-9 and abs(f["cpi_trend"]) < 1e-9


def test_no_look_ahead_on_monthly_data():
    """CPI for October is not known on 1 November: it only counts from 1 December."""
    s = fake_fred()
    s["CPIAUCSL"].loc["2026-10-01"] *= 1.5      # a huge October number
    before = macro.features(s, pd.DatetimeIndex(["2026-11-30"])).iloc[-1]["cpi_trend"]
    after = macro.features(s, pd.DatetimeIndex(["2026-12-01"])).iloc[-1]["cpi_trend"]
    assert abs(before) < 1 and after > 10


def test_filters_and_blocking_reason():
    hiking = macro.features(fake_fred(ff=(1.0, 5.0)), pd.DatetimeIndex(["2026-11-18"]))
    assert not macro.swing_allowed(hiking).iloc[-1]
    assert "raising rates" in macro.blocking_reason(hiking.iloc[-1])
    calm = macro.features(fake_fred(), pd.DatetimeIndex(["2026-11-18"]))
    assert macro.swing_allowed(calm).iloc[-1] and macro.blocking_reason(calm.iloc[-1]) is None
    unknown = calm.copy()
    unknown[:] = np.nan
    assert macro.swing_allowed(unknown).iloc[-1]      # unknown data never blocks


def test_describe_is_plain_english():
    lines = macro.describe(macro.features(fake_fred(), pd.DatetimeIndex(["2026-11-18"])).iloc[-1])
    assert any("Taylor rule" in x for x in lines) and any("yield spread" in x for x in lines)


# --- calendar ---------------------------------------------------------------------------------------
FED = '''<h4><a id="1">2026 FOMC Meetings</a></h4>
<div class="fomc-meeting__month"><strong>March</strong></div><div class="fomc-meeting__date">17-18*</div>
<div class="fomc-meeting__month"><strong>Apr/May</strong></div><div class="fomc-meeting__date">30-1</div>
<div class="fomc-meeting__month"><strong>August</strong></div><div class="fomc-meeting__date">22 (notation vote)</div>'''
BOE = ("<p>2026 confirmed dates</p><p>Thursday&nbsp;5 February</p><p>Thursday 17 December</p>"
       "<p>2027 confirmed dates</p><p>Thursday 4 February</p><p>Monetary Policy Committee Reports</p>")


def test_parse_fed_and_boe_calendars():
    assert ev.parse_fed_calendar(FED) == [date(2026, 3, 18), date(2026, 5, 1)]     # notation votes skipped
    assert ev.parse_fed_history('<h5 class="x">June 24-25 Meeting - 2008</h5>', 2008) == [date(2008, 6, 25)]
    assert ev.parse_boe(BOE) == [date(2026, 2, 5), date(2026, 12, 17), date(2027, 2, 4)]


def test_event_due_within_30_minutes():
    events = [{"day": "2026-12-09", "time_ny": "14:00", "kind": "fomc", "title": "Fed", "risk": "high"},
              {"day": "2026-12-09", "time_ny": "08:30", "kind": "gdp", "title": "GDP", "risk": "medium"}]
    at = lambda h, m: datetime(2026, 12, 9, h, m, tzinfo=ev.NY)  # noqa: E731
    assert ev.due_within(events, at(13, 35))["title"] == "Fed"
    assert ev.due_within(events, at(14, 4)) is not None           # just after: still wild
    assert ev.due_within(events, at(13, 20)) is None and ev.due_within(events, at(14, 10)) is None
    assert ev.due_within(events, at(8, 15)) is None               # medium risk never blocks


def test_boe_noon_london_is_converted_to_new_york_time():
    assert ev._ny_time(date(2026, 12, 17), 12, 0, ev.LONDON) == "07:00"


def test_calendar_cache_keeps_old_copy_when_a_rebuild_fails(tmp_path):
    from tests.conftest import REAL_EVENTS_LOAD as load
    path = tmp_path / "events.json"
    first = load(max_age_days=0, path=path, builder=lambda: ([{"day": "2026-12-09", "time_ny": "14:00", "kind": "fomc",
                                                                "title": "Fed", "risk": "high"}], []))
    again = load(max_age_days=0, path=path, builder=lambda: ([], ["everything failed"]))
    assert first == again and len(again) == 1


# --- FRED cache ----------------------------------------------------------------------------------------
def test_fred_cache_and_fallback(tmp_path):
    calls = []

    def fetch(sid, start):
        calls.append(sid)
        return pd.Series([1.0, 2.0], pd.to_datetime(["2026-01-01", "2026-02-01"]), name=sid)

    s = fred.load("DFF", folder=tmp_path, fetch=fetch)
    assert list(s) == [1.0, 2.0] and calls == ["DFF"]
    fred.load("DFF", folder=tmp_path, fetch=fetch)                 # fresh cache: no download
    assert calls == ["DFF"]

    def broken(sid, start):
        raise RuntimeError("FRED down")

    assert list(fred.load("DFF", folder=tmp_path, max_age_hours=0, fetch=broken)) == [1.0, 2.0]
    with pytest.raises(RuntimeError):
        fred.load("T10Y2Y", folder=tmp_path, fetch=broken)          # no copy at all: say so
