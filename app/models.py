"""Model versions: every retrained version is kept, so you can roll back.

A "model" here is the set of tunable settings a bot trades with, not a
neural network:
  swing     stop size, target, holding period and setups (app.backtest.engine.Params)
  daytrade  setup, stop mode, target and filters (app.agents.daytrade.Config),
            plus per-setup alert numbers from the backtest
Fixed-rule bots (News, Market History, Pattern, Risk Manager, Position
Review) are not retrained; they are measured in the accuracy report.

Files: data/models/<bot>/v001.json, v002.json, ... and active.json, which
names the version in use. Nothing is ever deleted.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from app.config import DATA_DIR

MODEL_DIR = DATA_DIR / "models"
BOTS = ("swing", "daytrade")


def _dir(bot: str, root: Path | None = None) -> Path:
    if bot not in BOTS:
        raise ValueError(f"unknown bot {bot}")
    return (root or MODEL_DIR) / bot


def versions(bot: str, root: Path | None = None) -> list[dict]:
    d = _dir(bot, root)
    if not d.exists():
        return []
    return [json.loads(f.read_text()) for f in sorted(d.glob("v*.json"))]


def save(bot: str, body: dict, note: str, activate: bool, root: Path | None = None) -> dict:
    d = _dir(bot, root)
    d.mkdir(parents=True, exist_ok=True)
    n = len(list(d.glob("v*.json"))) + 1
    version = {"bot": bot, "version": f"v{n:03d}", "created": datetime.now().isoformat(timespec="seconds"),
               "note": note, **body}
    (d / f"{version['version']}.json").write_text(json.dumps(version, indent=2, default=str))
    if activate:
        set_active(bot, version["version"], note, root)
    return version


def active(bot: str, root: Path | None = None) -> dict | None:
    d = _dir(bot, root)
    f = d / "active.json"
    if not f.exists():
        return None
    name = json.loads(f.read_text())["version"]
    v = d / f"{name}.json"
    return json.loads(v.read_text()) if v.exists() else None


def set_active(bot: str, version: str, why: str, root: Path | None = None) -> None:
    d = _dir(bot, root)
    if not (d / f"{version}.json").exists():
        raise ValueError(f"{bot} has no version {version}")
    history = []
    f = d / "active.json"
    if f.exists():
        history = json.loads(f.read_text()).get("history", [])
    history.append({"version": version, "at": datetime.now().isoformat(timespec="seconds"), "why": why})
    f.write_text(json.dumps({"version": version, "history": history}, indent=2))


def history(bot: str, root: Path | None = None) -> list[dict]:
    f = _dir(bot, root) / "active.json"
    return json.loads(f.read_text()).get("history", []) if f.exists() else []


def rollback(bot: str, root: Path | None = None) -> str:
    """Switch back to the version that was active before the current one."""
    h = history(bot, root)
    current = h[-1]["version"] if h else None
    earlier = [x["version"] for x in reversed(h[:-1]) if x["version"] != current]
    if not earlier:
        raise ValueError("There is no earlier version to roll back to.")
    set_active(bot, earlier[0], "rolled back by hand", root)
    return earlier[0]
