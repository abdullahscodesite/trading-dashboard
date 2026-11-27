"""Checks added after the 16 Nov 2026 PG alert (prices arrived $100 short, and a high-risk idea was sent)."""
from datetime import date

import pytest

from app import alert_gate, alerts, settings
from app.agents import coordinator
from app.plan import buy_plan
from tests.test_live import breakout_prices, db, run  # noqa: F401  (db is a fixture)

TODAY = date(2026, 11, 16)

# The real PG idea from 16 Nov 2026, as stored in the database.
PG = {"ticker": "PG", "setup": "breakout", "ref_price": 173.02000427246094, "entry_low": 171.3852846224472,
      "entry_high": 174.6547239224747, "stop": 164.84640602239216, "target": 197.5407990226673,
      "amount": 567.63, "units": 4.32, "risk": 26.82, "score": 90.0, "risk_level": "medium",
      "reason": "the price ($173.02) is above its 200-day average ($148.12)", "dont": "",
      "stop_dist": 8.173598250068778, "target_dist": 24.520794750206363, "max_hold": 30,
      "buy_on": "2026-11-17", "sell_by": "2026-12-31"}


def quote_of(price):
    return lambda ticker: price


# --- Stop and target match their percentages ---------------------------------
def test_pg_stop_and_target_match_their_percentages():
    p = buy_plan(PG)
    assert p["stop_pct"] == pytest.approx(4.724, abs=0.001)
    assert p["target_pct"] == pytest.approx(14.172, abs=0.001)
    assert p["stop"] == pytest.approx(p["ref_price"] * (1 - p["stop_pct"] / 100))
    assert p["target"] == pytest.approx(p["ref_price"] * (1 + p["target_pct"] / 100))
    assert alert_gate.check_stop_target(p) == []


def test_every_generated_idea_has_matching_stop_and_target(db, monkeypatch):  # noqa: F811
    out, _ = run(db, breakout_prices(), monkeypatch)
    for idea in out["ideas"]:
        p = buy_plan(idea)
        assert p["stop"] == pytest.approx(p["ref_price"] * (1 - p["stop_pct"] / 100))
        assert p["target"] == pytest.approx(p["ref_price"] * (1 + p["target_pct"] / 100))


def test_mismatched_stop_or_target_is_caught():
    assert alert_gate.check_stop_target(buy_plan({**PG, "stop": 69.6}))
    assert alert_gate.check_stop_target(buy_plan({**PG, "target": 300.0}))


# --- The message text itself ----------------------------------------------------
def test_alert_text_keeps_every_digit():
    text = alerts.safe_text(alerts.idea_text(PG))
    assert not any(c == "$" and text[i + 1:i + 2].isdigit() for i, c in enumerate(text))
    for number in ("173.02", "148.12", "164.85", "197.54", "171.39", "174.65", "4.7%", "14.2%"):
        assert number in text, number
    assert alerts.safe_text("$1,234.50 and $ 7") == "USD 1,234.50 and USD 7"


# --- The gate --------------------------------------------------------------------
def test_gate_passes_a_good_idea():
    assert alert_gate.check_idea(PG, "2026-11-16", TODAY, quote_of(172.0)) == []


@pytest.mark.parametrize("idea,data_day,quote,expected", [
    (PG, "2026-11-13", quote_of(173.0), "not today"),
    ({**PG, "risk_level": "high"}, "2026-11-16", quote_of(173.0), "only low or medium"),
    (PG, "2026-11-16", quote_of(176.6), "away from the live quote"),   # 2.1% off
    (PG, "2026-11-16", quote_of(None), "could not get a live quote"),
    ({**PG, "ref_price": 73.02, "stop_dist": 8.17, "target_dist": 24.52}, "2026-11-16", quote_of(173.0), "away"),
])
def test_gate_blocks(idea, data_day, quote, expected):
    problems = alert_gate.check_idea(idea, data_day, TODAY, quote)
    assert any(expected in p for p in problems), problems


def test_alert_blocked_when_live_quote_disagrees(db, monkeypatch):  # noqa: F811
    settings.put(db, "alerts_enabled", True)
    out, sent = run(db, breakout_prices(), monkeypatch, quote=lambda t: 1.0)
    assert out["ideas"] and sent == []


def test_alert_blocked_when_data_is_old(db, monkeypatch):  # noqa: F811
    settings.put(db, "alerts_enabled", True)
    monkeypatch.setattr(coordinator, "live_params", lambda: coordinator.DEFAULT_PARAMS)
    sent = []
    prices = breakout_prices()
    coordinator.run_daily(db, prices, today=date(2026, 11, 16), send=lambda t: (sent.append(t), (True, "sent"))[1],
                          quote=lambda t: float(prices[t]["Close"].iloc[-1]))
    assert sent == []


def test_high_risk_idea_is_vetoed(db, monkeypatch):  # noqa: F811
    settings.put(db, "alerts_enabled", True)
    monkeypatch.setattr(coordinator, "risk_level", lambda atr_pct, regime: "high")
    out, sent = run(db, breakout_prices(), monkeypatch)
    assert out["ideas"] == [] and sent == [] and "low or medium" in out["vetoes"][0][1]
