# Trading research dashboard

> Personal learning project. Not financial advice, and not connected to any broker.

A private website that runs on your own computer. A team of rule-based agents analyses a watchlist each day and tells you when to invest and when not to. It gives **advice only**: it never connects to a broker, and you place every trade yourself on your eToro **demo** account.

Honest summary of the backtest: the short-term trading part did not beat buying and holding index funds. See the Backtest report page and "What works and what doesn't" below.

![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white) ![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white) ![pandas](https://img.shields.io/badge/pandas-150458?logo=pandas&logoColor=white) ![Tests](https://img.shields.io/badge/tests-152%20passing-brightgreen)

![The Today page, with demo data](docs/today.png)
*The Today page, shown with made-up demo data.*

## Highlights

- **Multi-agent design.** Separate quant, market-regime, news, history, pattern, risk and review agents each give a view, and a coordinator combines them. Every decision and veto is logged with its reasons.
- **Honest testing.** A walk-forward backtest from 2017 to 2025, including costs and currency fees, with the final year held back and a Monte Carlo check. The results below say plainly where it doesn't work.
- **Risk rules in code.** Position limits, a daily loss limit and a kill switch that trips at a 10% drawdown.
- **152 unit tests** (pytest) that run fully offline.
- **Secure by default.** It runs on your own computer only, behind a hashed-password login, and keeps keys in `.env`, which is never committed.

![The Risk page](docs/risk.png)

## Setup

All commands are run in PowerShell from the `trading-dashboard` folder.

1. **Install the libraries** (already done if this folder has a `.venv` folder):
   ```
   python -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   ```
2. **Add your keys.** Copy `.env.example` to `.env` and paste your keys after the `=` signs. Free keys: Finnhub (news, earnings calendar) and FRED (inflation, jobs and GDP dates). Never share `.env`.
3. **Check the keys:**
   ```
   .venv\Scripts\python -m scripts.check_keys
   ```
4. **Set your starting cash** (pounds):
   ```
   .venv\Scripts\python -m scripts.setup_portfolio --cash 10000
   ```
5. **Start the dashboard:**
   ```
   .venv\Scripts\python run.py
   ```
6. Open **http://127.0.0.1:8000**. On the first visit you choose a dashboard password.

To have it start by itself whenever you log in to Windows (recommended, so it never misses an update), run once:
   ```
   powershell -ExecutionPolicy Bypass -File scripts\autostart.ps1
   ```
   Add `-Remove` to undo it. Otherwise, leave the PowerShell window open while you use the dashboard. While it runs, it refreshes news during US market hours and runs the daily analysis after the US close. Press Ctrl+C to stop it.

When the answer is "invest", the Today page shows a full plan for each idea: when to buy, how much, the stop-loss and take-profit to set, and the date to sell by. `GUIDE.md` (also the Guide page) explains every page and number, the strategy, and your daily routine.

## Other commands

| Command | What it does |
|---|---|
| `.venv\Scripts\python -m scripts.run_now` | Runs the news refresh and daily analysis once, without the website |
| `.venv\Scripts\python -m scripts.run_backtest` | Re-runs the walk-forward backtest (about 10 minutes) |
| `.venv\Scripts\python -m scripts.run_backtest --cached --holdout` | Tests the locked-away final year. Works **once only** |
| `.venv\Scripts\python -m scripts.set_password` | Resets the dashboard password |
| `.venv\Scripts\python -m scripts.import_portfolio --cash 10000` | Summarises CSV or Excel files placed in `uploads` |
| `.venv\Scripts\python -m pytest -q` | Runs the unit tests |

## How it is organised

| Folder or file | Contents |
|---|---|
| `app/agents/` | One file per agent: `quant`, `regime`, `news`, `history`, `pattern`, `risk`, `review`, `coordinator` |
| `app/backtest/` | The backtest engine, benchmarks and performance numbers |
| `app/data/` | Price and earnings-date downloads (Yahoo Finance) |
| `app/portfolio/` | The ledger of trades you record, and the file importer |
| `app/web/` | The website: pages, charts and styling |
| `app/store.py` | The local database, including the shared message log the agents talk through |
| `app/settings.py`, `app/config.py` | Settings and their defaults |
| `app/scheduler.py`, `app/jobs.py` | The background schedule |
| `data/` | Your database, saved prices and backtest results. Not shared, not in git |
| `tests/` | Unit tests for every agent and the website |

## Safety

- No broker connection exists anywhere in the code. Orders are suggestions for you to place by hand.
- The website listens on this computer only (`127.0.0.1`) and needs a password.
- Keys live in `.env`, which is listed in `.gitignore`. They are never printed, logged, or shown on a page.
- Real shares only: no leverage and no CFDs.

## What works and what doesn't

Walk-forward backtest, January 2017 to November 2025, in pounds, after costs. The most recent year is locked away and untested.

**What works**
- The risk rules. The active pot's losses stayed contained, and the kill switch and market filter did their job in 2020 and 2022.
- The plumbing: every decision is explained, every veto is recorded, and nothing uses future data.

**What doesn't**
- The trading edge, when trading in pounds. On a stock list fixed in January 2017, paying the 0.75% conversion fee on every buy and sale, the active pot lost about 3.1% a year with a 32% worst drop. The whole system returned 153% against 157% for leaving that money in cash, and behind both do-nothing portfolios. In the Monte Carlo test, 94% of runs ended in a loss.
- Held in dollars (converted once), the same trades made about 1.6% a year: the conversion fee alone turns a thin edge into a loss.
- A hand-picked stock list looks better (about 0.3% a year lost in pounds, 4.8% made in dollars), but that list was chosen with hindsight.
- Dips are not buying signals. Prices rose as often after ordinary days as after big dips.
- The Pattern Agent found nothing you can act on.

**Biggest risks**
1. **No proven edge.** The honest expectation for the active pot is roughly zero after costs.
2. **Costs.** The spread, slippage and currency fee figures are estimates. If the real ones are higher, results are worse.
3. **Overfitting.** Even with walk-forward testing, rules that looked fine on the past can fail on the future. The locked-away year is the one clean check left.
4. **Small sample.** About 580 simulated trades, short of the 1,000 aimed for, and your own trades start at zero.
5. **Unchecked inputs.** The 2017 stock list was written from memory. News tagging uses simple word lists and was not part of the backtest.
6. **Demo is not real.** Demo fills are kinder than real ones, and real money changes how people behave.
