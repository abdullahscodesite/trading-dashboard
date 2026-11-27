"""Step 1: read the portfolio and trade history from the uploads folder.

Put your CSV/Excel files in trading-dashboard\\uploads, then run from the
trading-dashboard folder:
    .venv\\Scripts\\python -m scripts.import_portfolio --cash 8500
"""
import argparse
import json
from datetime import datetime, timezone

from app.config import DATA_DIR, ROOT
from app.portfolio.importer import import_folder
from app.portfolio.summary import summarise_positions, summarise_trades

UPLOADS = ROOT / "uploads"


def money(v) -> str:
    return "n/a" if v is None else f"${v:,.2f}"


def pct(v) -> str:
    return "n/a" if v is None else f"{v:.1f}%"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cash", type=float, default=None, help="available cash in the demo account, in USD")
    args = ap.parse_args()

    UPLOADS.mkdir(exist_ok=True)
    result = import_folder(UPLOADS)
    if not result["files"]:
        raise SystemExit(f"No files found. Put your CSV or Excel files in {UPLOADS}")
    acct = summarise_positions(result["positions"], args.cash)
    tsum = summarise_trades(result["trades"])

    DATA_DIR.mkdir(exist_ok=True)
    out = DATA_DIR / "portfolio_snapshot.json"
    out.write_text(json.dumps({"read_at": datetime.now(timezone.utc).isoformat(), "source": "uploads",
                               "account": acct, "positions": result["positions"],
                               "trade_summary": tsum, "trades": result["trades"],
                               "notes": result["notes"]}, indent=2))

    print("=== Demo portfolio (from your uploads, at cost) ===")
    print(f"Cash             {money(acct['cash'])}  ({pct(acct['cash_pct'])})")
    print(f"Invested at cost {money(acct['invested_at_cost'])}  ({pct(acct['invested_pct'])})")
    print(f"Open positions {acct['open_positions']}, leveraged {acct['leveraged_positions']}, "
          f"short {acct['short_positions']}, without stop-loss {acct['positions_without_stop']}")
    if acct["over_10pct"]:
        print("Above the 10% single-stock limit:", ", ".join(acct["over_10pct"]))
    for h in acct["holdings"]:
        print(f"  {h['symbol']:<8} {money(h['amount']):>12}  {pct(h['pct_of_account']):>6} of account  "
              f"avg price {money(h['avg_price'])}  x{h['positions']}")
    print(f"\n=== Closed trades: {tsum['count']} ===")
    if tsum["count"]:
        print(f"From {tsum['first_close']} to {tsum['last_close']}")
        pf = tsum["profit_factor"]
        print(f"Net profit {money(tsum['net_profit'])}, fees {money(tsum['fees'])}, win rate {pct(tsum['win_rate'])}")
        print(f"Average win {money(tsum['avg_win'])}, average loss {money(tsum['avg_loss'])}, "
              f"profit factor {'n/a' if pf is None else format(pf, '.2f')}, leveraged trades {tsum['leveraged']}")
        for b in tsum["by_symbol"][:15]:
            print(f"  {b['symbol']:<8} {b['trades']:>3} trades  {b['wins']:>3} wins  net {money(b['net'])}")
    print("\n--- Import notes ---")
    for n in result["notes"]:
        print(" -", n)
    print(f"\nSaved to {out}")


if __name__ == "__main__":
    main()
