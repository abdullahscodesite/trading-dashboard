"""Starts the dashboard on this computer only.

    .venv\\Scripts\\python run.py

Then open http://127.0.0.1:8000 in your browser.
"""
import socket
import sys
from pathlib import Path

import uvicorn

HOST, PORT = "127.0.0.1", 8000


def already_running() -> bool:
    """True if a dashboard is already serving on this computer. Windows Task
    Scheduler checks every 5 minutes and starts the dashboard if it stopped;
    this stops a second copy (which would run every job twice)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex((HOST, PORT)) == 0


if __name__ == "__main__":
    if already_running():
        sys.exit(0)
    if sys.stdout is None or sys.stderr is None:  # started without a window (pythonw): log to a file
        log = Path(__file__).resolve().parent / "data" / "server.log"
        log.parent.mkdir(exist_ok=True)
        sys.stdout = sys.stderr = open(log, "a", buffering=1, encoding="utf-8")
    uvicorn.run("app.web.main:app", host=HOST, port=PORT, log_level="warning")
