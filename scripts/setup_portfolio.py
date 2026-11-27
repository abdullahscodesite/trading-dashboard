"""Creates (or resets the cash in) the portfolio record.

    .venv\\Scripts\\python -m scripts.setup_portfolio --cash 10000
"""
import argparse

from app import store
from app.config import LIMITS


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cash", type=float, default=LIMITS.start_balance)
    args = ap.parse_args()
    db = store.connect()
    store.set_account(db, args.cash)
    p = store.get_portfolio(db)
    c = p["currency"]
    print(f"Portfolio record: {c} {p['cash']:,.2f} cash, {len(p['positions'])} open positions, "
          f"{p['trades_recorded']} trades recorded.")
    print(f"Limits at this balance: risk per trade {c} {p['cash'] * LIMITS.risk_per_trade:,.2f}, "
          f"max in one stock {c} {p['cash'] * LIMITS.max_position:,.2f}, "
          f"max invested {c} {p['cash'] * LIMITS.max_invested:,.2f}.")


if __name__ == "__main__":
    main()
