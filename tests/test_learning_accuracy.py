"""Model versions and roll-back, the retraining rules, alert tracking and
automatic switch-off, the accuracy report, and the four alert conditions."""
import json
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from app import accuracy, alert_gate, models, retrain, settings, store, tracking
from tests.conftest import profitable_swing_model


@pytest.fixture
def db(tmp_path):
    d = store.connect(tmp_path / "t.db")
    store.set_account(d, 75685.90)
    return d


# --- versions ---------------------------------------------------------------------------------------
def test_every_version_is_kept_and_can_be_rolled_back():
    a = models.save("swing", {"params": {"x": 1}}, "first", activate=True)
    b = models.save("swing", {"params": {"x": 2}}, "better", activate=True)
    c = models.save("swing", {"params": {"x": 3}}, "not better", activate=False)
    assert [v["version"] for v in models.versions("swing")] == ["v001", "v002", "v003"]
    assert models.active("swing")["version"] == b["version"]
    assert models.rollback("swing") == a["version"] and models.active("swing")["params"] == {"x": 1}
    assert c["version"] == "v003"
    with pytest.raises(ValueError):
        models.save("nonsense", {}, "", True)


# --- retraining rules ----------------------------------------------------------------------------------
def test_challenger_must_be_clearly_better():
    rng = np.random.default_rng(1)
    old = rng.normal(0, 0.01, 60)
    assert retrain.clearly_better(old + 0.005, old)[0]
    assert not retrain.clearly_better(old - 0.001, old)[0]
    noisy = old + rng.normal(0.0002, 0.01, 60)
    better, why = retrain.clearly_better(noisy, old)
    assert not better and ("noise" in why or "did not" in why)
    assert not retrain.clearly_better(old[:3] + 1, old[:3])[0]      # too few days


def test_holdout_splits_the_training_window():
    assert retrain._runs(list(range(0, 30)) + list(range(50, 60)) + list(range(80, 120))) == [(0, 29), (80, 119)]


def test_confidence_threshold_comes_from_the_backtest():
    conf = np.array([30.0] * 40 + [70.0] * 40)
    r = np.array([-0.5] * 40 + [0.4] * 40)
    assert retrain.threshold(conf, r) == 70.0
    assert retrain.threshold(conf, -np.abs(r)) is None          # no level makes money: never alert


def test_day_confidence_uses_similar_backtest_trades():
    t = pd.DataFrame({"rvol": [2.0] * 20 + [0.5] * 20, "gap": [0.01] * 40, "pnl": [1.0] * 15 + [-1.0] * 5 + [-1.0] * 20,
                      "r_net": [0.5] * 40, "setup": ["orb60"] * 40})
    nums = retrain.day_alert_numbers(t)
    table = nums["confidence_table"]
    assert retrain.confidence(2.2, 0.02, table) == pytest.approx(75.0)
    assert retrain.confidence(0.4, 0.02, table) == pytest.approx(0.0)
    assert retrain.confidence(None, None, None) == 50.0


def test_retraining_never_runs_without_enough_new_data(db, monkeypatch):
    profitable_swing_model()
    idx = pd.bdate_range("2014-01-01", "2026-11-18")
    prices = {"SPY": pd.DataFrame({"Close": 1.0}, index=idx)}
    out = retrain.retrain_swing(db, prices)
    assert not out["switched"] and "held-out year" in out["text"]


def test_retrain_due_every_four_trading_days(db):
    assert retrain.due(db, date(2026, 11, 19))
    settings.put(db, "last_retrain", {"day": "2026-11-19"})
    assert not retrain.due(db, date(2026, 11, 24))       # 3 trading days later
    assert retrain.due(db, date(2026, 11, 25))


# --- alert conditions --------------------------------------------------------------------------------------
def test_alert_rules(db):
    assert any("no backtest numbers" in p for p in alert_gate.check_accuracy_rules(db, "swing", "breakout", 90))
    models.save("swing", {"alert": {"breakout": {"win_rate": 40, "expectancy_r": -0.3, "confidence_threshold": None},
                                    "pullback": {"win_rate": 55, "expectancy_r": 0.2, "confidence_threshold": 75}}},
                "t", activate=True)
    bad = alert_gate.check_accuracy_rules(db, "swing", "breakout", 90)
    assert any("lost money after costs" in p for p in bad) and any("no confidence level" in p for p in bad)
    assert any("below the 75" in p for p in alert_gate.check_accuracy_rules(db, "swing", "pullback", 60))
    now = datetime(2026, 12, 9, 13, 40, tzinfo=alert_gate.NY)
    fed = [{"day": "2026-12-09", "time_ny": "14:00", "kind": "fomc", "title": "Fed decision", "risk": "high"}]
    assert any("within 30 minutes" in p for p in alert_gate.check_accuracy_rules(db, "swing", "pullback", 80, now, fed))
    assert alert_gate.check_accuracy_rules(db, "swing", "pullback", 80, now.replace(hour=11), fed) == []
    settings.put(db, "paused_setups", ["swing:pullback"])
    assert any("paused" in p for p in alert_gate.check_accuracy_rules(db, "swing", "pullback", 80, now.replace(hour=11), fed))


# --- tracking ------------------------------------------------------------------------------------------------
def price_path(lows, highs, start="2026-11-16"):
    idx = pd.bdate_range(start, periods=len(lows))
    return pd.DataFrame({"Open": 100.0, "High": highs, "Low": lows, "Close": 100.0}, index=idx)


def test_swing_alerts_are_scored_after_costs(db):
    db.execute("INSERT INTO alert_log (at, day, kind, bot, ticker, side, setup, entry, stop, target, sent, max_hold) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (store.now(), "2026-11-16", "swing", "C", "AAA", "BUY", "breakout",
                                                    100.0, 95.0, 110.0, 1, 30))
    db.commit()
    df = price_path([99, 99, 99, 99], [101, 101, 111, 101])
    assert tracking.resolve_swing(db, {"AAA": df}, 0.0) == 1
    row = store.rows(db, "SELECT * FROM alert_log")[0]
    assert row["status"] == "win" and row["result_r"] == pytest.approx(2.0)


def test_setup_is_switched_off_when_live_accuracy_is_well_below_backtest(db):
    profitable_swing_model()                               # backtest win rate 55%
    for k in range(12):
        db.execute("INSERT INTO alert_log (at, day, kind, bot, ticker, side, setup, sent, status, result_r) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?)", (store.now(), "2026-11-16", "swing", "C", "AAA", "BUY", "pullback", 1,
                                                    "loss", -1.0 if k < 11 else 1.0))
    db.commit()
    sent = []
    notices = tracking.check_setup_pauses(db, send=lambda t: (sent.append(t), (True, "sent"))[1])
    assert "swing:pullback" in settings.get(db, "paused_setups") and notices and sent
    assert "ALERTS PAUSED" in sent[0]


# --- the accuracy report ----------------------------------------------------------------------------------------
def test_lights():
    assert accuracy.light(10, 20.0, 50.0, False) == "grey"          # too few to trust, never red
    assert accuracy.light(40, 60.0, 50.0, False) == "green"
    assert accuracy.light(40, 45.0, 50.0, False) == "amber"
    assert accuracy.light(40, 20.0, 50.0, True) == "red"
    assert accuracy.clearly_below_rate(8, 40, 50.0) and not accuracy.clearly_below_rate(18, 40, 50.0)
    assert not accuracy.clearly_below_rate(0, 10, 50.0)              # under 30: never clearly below


def daily(n=60, drift=0.001, start="2026-10-01"):
    idx = pd.bdate_range(start, periods=n)
    c = 100 * np.cumprod(np.full(n, 1 + drift))
    return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": 1e6}, index=idx)


def test_report_scores_bots_and_writes_everywhere(db, tmp_path, monkeypatch):
    monkeypatch.setattr(accuracy, "BASELINES", tmp_path / "baselines.json")
    prices = {"SPY": daily(drift=0.0005), "AAA": daily(drift=0.003), "BBB": daily(drift=-0.003)}
    for k, d in enumerate(pd.bdate_range("2026-11-13", periods=4)):
        day = d.date().isoformat()
        db.execute("INSERT INTO signals VALUES (?,?,?,?,?,?,?,?)", (day, "AAA", "INVEST", 80, "breakout", 100, 1, "[]"))
        db.execute("INSERT INTO signals VALUES (?,?,?,?,?,?,?,?)", (day, "BBB", "AVOID", 20, None, 100, 1, "[]"))
    db.execute("INSERT INTO news (id, at, ticker, headline, sentiment, importance, event_type, tickers) VALUES "
               "('n1', '2026-11-13T15:00:00+00:00', 'AAA', 'AAA surges', 0.6, 'medium', 'other', ',AAA,')")
    db.commit()
    sent = []
    note = tmp_path / "Trading Assistant - Accuracy Reports.md"
    settings.put(db, "alerts_enabled", True)
    rep = accuracy.run(db, prices, date(2026, 11, 25), send=lambda t: (sent.append(t), (True, "sent"))[1], vault_note=note)
    quant = next(b for b in rep["bots"] if b["bot"] == "quant")
    assert quant["launch"]["n"] == 8 and quant["launch"]["rate"] == 100.0 and quant["light"] == "grey"
    newsrow = next(b for b in rep["bots"] if b["bot"] == "news")
    assert newsrow["launch"]["n"] == 1 and newsrow["launch"]["hits"] == 1
    assert sent and sent[0].startswith("ACCURACY REPORT") and "VERDICT" in sent[0] and len(sent[0].splitlines()) == 11   # title, 8 bots, verdict, footer
    text = note.read_text(encoding="utf-8")
    assert text.startswith("---\ndate:") and "## 2026-11-25" in text and "too few to trust" in text
    assert "API" not in text and "+44" not in text
    rep2 = accuracy.run(db, prices, date(2026, 12, 1), send=lambda t: (True, "sent"), vault_note=note)
    text = note.read_text(encoding="utf-8")
    assert text.index("## 2026-12-01") < text.index("## 2026-11-25")          # newest report on top
    assert rep2["periods"]["previous"] == (rep["periods"]["this"][0], rep["periods"]["this"][1])
    assert len(store.rows(db, "SELECT * FROM accuracy_reports")) == 2


def test_red_light_pauses_the_bots_alerts(db):
    rep = {"bots": [{"bot": "daytrade", "name": "Day trading", "light": "red"},
                    {"bot": "news", "name": "News Agent", "light": "red"}]}
    notices = accuracy.apply_lights(db, rep)
    assert settings.get(db, "paused_bots") == ["daytrade"] and len(notices) == 1     # news sends no alerts
    assert any("paused" in p for p in alert_gate.check_accuracy_rules(db, "day", "orb60", 99))


def test_accuracy_due_every_four_trading_days(db):
    assert accuracy.due(db, date(2026, 11, 19))
    db.execute("INSERT INTO accuracy_reports (at, period_start, period_end, body) VALUES ('x', '2026-11-13', '2026-11-19', '{}')")
    db.commit()
    assert not accuracy.due(db, date(2026, 11, 24)) and accuracy.due(db, date(2026, 11, 25))


def test_binomial_test_handles_thousands_of_predictions():
    assert accuracy.binom_cdf(2, 4, 0.5) == pytest.approx(11 / 16)
    assert accuracy.clearly_below_rate(2300, 5000, 50.0)          # 46% of 5,000: clearly below
    assert not accuracy.clearly_below_rate(2480, 5000, 50.0)      # 49.6%: could be chance
