"""Tests each API key in .env with a single request. Never prints a key.

    .venv\\Scripts\\python -m scripts.check_keys
"""
import os

import httpx

from app import config  # noqa: F401  (loads .env)

CHECKS = {
    "FINNHUB_API_KEY": ("https://finnhub.io/api/v1/quote", {"symbol": "AAPL"}, "token",
                        lambda j: isinstance(j, dict) and j.get("c", 0) > 0),
    "ALPHAVANTAGE_API_KEY": ("https://www.alphavantage.co/query",
                             {"function": "GLOBAL_QUOTE", "symbol": "IBM"}, "apikey",
                             lambda j: isinstance(j, dict) and bool(j.get("Global Quote"))),
    "FRED_API_KEY": ("https://api.stlouisfed.org/fred/series",
                     {"series_id": "CPIAUCSL", "file_type": "json"}, "api_key",
                     lambda j: isinstance(j, dict) and "seriess" in j),
}


def scrub(text: str, key: str) -> str:
    return text.replace(key, "***") if key else text


def check(name: str) -> tuple[bool, str]:
    key = os.getenv(name, "").strip()
    if not key:
        return False, "not set in .env"
    url, params, key_param, ok = CHECKS[name]
    try:
        r = httpx.get(url, params={**params, key_param: key}, timeout=20)
    except httpx.HTTPError as e:
        return False, f"network error ({type(e).__name__})"
    try:
        body = r.json()
    except ValueError:
        return False, f"HTTP {r.status_code}, unreadable reply"
    if r.status_code == 200 and ok(body):
        return True, "works"
    detail = ""
    if isinstance(body, dict):
        detail = str(body.get("error") or body.get("error_message") or body.get("Information")
                     or body.get("Note") or body.get("Error Message") or "")
    return False, scrub(f"HTTP {r.status_code}. {detail}"[:200], key)


def main() -> None:
    for name in CHECKS:
        good, detail = check(name)
        print(f"{name:<22} {'OK  ' if good else 'FAIL'} {detail}")


if __name__ == "__main__":
    main()
