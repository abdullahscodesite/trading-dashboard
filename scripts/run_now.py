"""Runs the daily analysis and a news refresh once, without the website.

    .venv\\Scripts\\python -m scripts.run_now
"""
from app import jobs, store


def main() -> None:
    db = store.connect()
    if store.get_portfolio(db) is None:
        raise SystemExit("Set up the portfolio first: .venv\\Scripts\\python -m scripts.setup_portfolio --cash 10000")
    news = jobs.run_news(db)
    print(f"News: {news['added']} new items, {len(news['errors'])} errors")
    for e in news["errors"][:5]:
        print("  ", e)
    out = jobs.run_daily(db)
    print(f"Analysis for {out['day']}: {out['state']['description']}")
    print(f"Blocked for everyone: {out['block'] or 'no'}")
    for i in out["ideas"]:
        print(f"  IDEA {i['ticker']}: buy ${i['entry_low']:,.2f}-${i['entry_high']:,.2f}, stop ${i['stop']:,.2f}, "
              f"target ${i['target']:,.2f}, amount ${i['amount']:,.0f}")
    for ticker, reason in out["vetoes"]:
        print(f"  VETO {ticker}: {reason}")
    if not out["ideas"] and not out["vetoes"]:
        print("  No ticker had a buy setup today.")


if __name__ == "__main__":
    main()
