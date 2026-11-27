"""Every test runs offline and away from the real data folder:
no FRED, no economic calendar download, an empty model registry, no WhatsApp."""
import pytest

from app import alerts, models
from app.data import events, fred

# the real functions, for the tests of those functions themselves
REAL_EVENTS_LOAD = events.load
REAL_SEND = alerts.send
REAL_QUIET = alerts.quiet


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(models, "MODEL_DIR", tmp_path / "models")

    def no_fred(*a, **k):
        raise RuntimeError("FRED is off in tests")

    monkeypatch.setattr(fred, "load_all", no_fred)
    monkeypatch.setattr(events, "load", lambda *a, **k: [])
    monkeypatch.setattr(alerts, "send", lambda text: (False, "WhatsApp is off in tests"))
    monkeypatch.setattr(alerts, "quiet", lambda now: False)   # tests decide quiet hours explicitly
    from app import alert_gate
    monkeypatch.setattr(alert_gate, "live_quote", lambda t: None)
    yield


def profitable_swing_model(setups=("breakout", "pullback")) -> dict:
    """A swing model whose backtest numbers allow alerts (positive expectancy, low threshold)."""
    return models.save("swing", {"params": {"stop_mult": 2.5, "reward_to_risk": 3.0, "max_hold": 30, "setups": "both"},
                                 "alert": {s: {"trades": 100, "win_rate": 55.0, "expectancy_r": 0.2,
                                               "confidence_threshold": 0.0} for s in setups}},
                       "test model", activate=True)
