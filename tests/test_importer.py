from datetime import datetime
from pathlib import Path

import openpyxl
import pytest

from app.portfolio.importer import (classify, import_folder, parse_positions, parse_trades,
                                    read_tables, to_datetime, to_number)
from app.portfolio.summary import summarise_positions, summarise_trades
from app.watchlist import WATCHLIST, resolve_symbol

TEMPLATES = Path(__file__).resolve().parent.parent / "uploads" / "templates"

ETORO_HEADER = ["Position ID", "Action", "Long / Short", "Amount", "Units", "Open Date", "Close Date",
                "Leverage", "Spread Fees (USD)", "Profit(USD)", "Open Rate", "Close Rate",
                "Take profit rate", "Stop loss rate", "Overnight Fees and Dividends"]
ETORO_ROWS = [
    [101, "Buy Apple", "Long", 500, 2.5, "03/02/2026 14:31:00", "10/02/2026 15:00:00", 1, 0.5, 25.0,
     200, 210, 230, 190, -0.3],
    [102, "Sell Tesla Motors, Inc.", "Short", 300, 1, "04/03/2026 10:00:00", "05/03/2026 10:00:00", 2,
     0.2, "(12.50)", 300, 312.5, 0, 0, 0.1],
    [103, "Buy Obscure Biotech", "Long", 100, 10, "01/04/2026 10:00:00", "02/04/2026 10:00:00", 1, 0, 0,
     10, 10, 0, 0, 0],
]


def make_statement(path: Path) -> Path:
    wb = openpyxl.Workbook()
    wb.active.title = "Account Summary"
    wb.active.append(["Name", "Demo User"])
    ws = wb.create_sheet("Closed Positions")
    ws.append(ETORO_HEADER)
    for r in ETORO_ROWS:
        ws.append(r)
    wb.save(path)
    return path


def test_numbers_and_dates():
    assert to_number("$1,234.50") == 1234.5 and to_number("(12.5)") == -12.5
    assert to_number("") is None and to_number("abc") is None and to_number(3) == 3.0
    assert to_datetime("03/02/2026 14:31:00") == datetime(2026, 2, 3, 14, 31)  # day first
    assert to_datetime("2026-02-03") == datetime(2026, 2, 3)
    assert to_datetime("not a date") is None and to_datetime(None) is None


def test_symbol_resolution():
    assert resolve_symbol("Apple") == "AAPL" and resolve_symbol("aapl") == "AAPL"
    assert resolve_symbol("Tesla Motors, Inc.") == "TSLA"
    assert resolve_symbol("Obscure Biotech") is None and resolve_symbol("") is None
    assert len(WATCHLIST) >= 30 and "SPY" in WATCHLIST


def test_etoro_statement_trades(tmp_path):
    tables = read_tables(make_statement(tmp_path / "statement.xlsx"))
    assert classify(tables["Account Summary"]) is None
    rows = tables["Closed Positions"]
    assert classify(rows) == "trades"
    trades, problems = parse_trades(rows)
    assert len(trades) == 3
    by = {t["position_id"]: t for t in trades}
    a, t, o = by["101"], by["102"], by["103"]
    assert a["symbol"] == "AAPL" and a["side"] == "BUY" and a["net_profit"] == 25
    assert a["opened"].startswith("2026-02-03") and a["return_pct"] == 5
    assert a["fees"] == pytest.approx(0.8) and a["stop_loss"] == 190
    assert t["symbol"] == "TSLA" and t["side"] == "SELL" and t["net_profit"] == -12.5 and t["leverage"] == 2
    assert t["fees"] == pytest.approx(0.2)  # a positive overnight figure is a dividend, not a fee
    assert o["symbol"] == "Obscure Biotech" and not o["symbol_known"]
    assert any("Obscure Biotech" in p for p in problems)
    assert trades[0]["closed"] > trades[-1]["closed"]


def test_templates_import(tmp_path):
    for name in ("positions_template.csv", "trades_template.csv"):
        (tmp_path / name).write_bytes((TEMPLATES / name).read_bytes())
    make_statement(tmp_path / "statement.xlsx")
    (tmp_path / "notes.csv").write_text("a,b,c\n1,2,3\n")
    res = import_folder(tmp_path)
    assert len(res["positions"]) == 2 and len(res["trades"]) == 5
    assert any("notes.csv" in n and "nothing imported" in n for n in res["notes"])
    assert res["positions"][0]["symbol"] == "AAPL" and res["positions"][1]["stop_loss"] is None


def test_duplicate_trades_counted_once(tmp_path):
    make_statement(tmp_path / "a.xlsx")
    make_statement(tmp_path / "b.xlsx")
    assert len(import_folder(tmp_path)["trades"]) == 3


def test_positions_fill_missing_amount_or_units():
    rows = [{"Ticker": "KO", "Units": "10", "Entry Price": "60", "Amount": ""},
            {"Ticker": "PG", "Units": "", "Entry Price": "150", "Amount": "300"},
            {"Ticker": "V", "Units": "", "Entry Price": "", "Amount": ""}]
    pos, problems = parse_positions(rows)
    assert [(p["symbol"], p["amount"], p["units"]) for p in pos] == [("KO", 600, 10), ("PG", 300, 2)]
    assert len(problems) == 1 and "V" in problems[0]


def test_bad_rows_are_reported_not_dropped_silently():
    rows = [{"Ticker": "AAPL", "Profit": "abc", "Open Date": "", "Close Date": "2026-01-02"},
            {"Ticker": "MSFT", "Profit": "5", "Open Date": "2026-01-05", "Close Date": "2026-01-02"}]
    trades, problems = parse_trades(rows)
    assert len(trades) == 1
    assert any("skipped" in p for p in problems) and any("before open date" in p for p in problems)
    assert parse_trades([{"Ticker": "AAPL", "Close Date": "x"}])[0] == []


def test_semicolon_csv(tmp_path):
    f = tmp_path / "t.csv"
    f.write_text("Ticker;Profit;Close Date\nAAPL;10;2026-01-02\n", encoding="utf-8-sig")
    trades, _ = parse_trades(read_tables(f)["t"])
    assert trades[0]["net_profit"] == 10


def test_position_summary():
    pos = [{"symbol": "AAPL", "name": "Apple", "amount": 1500, "units": 10, "leverage": 1, "side": "BUY", "stop_loss": None},
           {"symbol": "AAPL", "name": "Apple", "amount": 500, "units": 2, "leverage": 2, "side": "BUY", "stop_loss": 90},
           {"symbol": "KO", "name": "Coca-Cola", "amount": 500, "units": 8, "leverage": 1, "side": "SELL", "stop_loss": 70}]
    s = summarise_positions(pos, cash=7500)
    assert s["account_at_cost"] == 10000 and s["cash_pct"] == 75 and s["invested_pct"] == 25
    assert s["holdings"][0]["symbol"] == "AAPL" and s["holdings"][0]["pct_of_account"] == 20
    assert s["holdings"][0]["avg_price"] == pytest.approx(2000 / 12)
    assert s["over_10pct"] == ["AAPL"] and s["leveraged_positions"] == 1
    assert s["short_positions"] == 1 and s["positions_without_stop"] == 1
    assert summarise_positions(pos, cash=None)["cash_pct"] is None
    assert summarise_positions([], cash=0)["holdings"] == []


def test_trade_summary():
    trades = [{"symbol": "AAPL", "net_profit": 20, "fees": 1, "closed": "2026-02-01", "leverage": 1},
              {"symbol": "AAPL", "net_profit": -10, "fees": 2, "closed": "2026-03-01", "leverage": 5},
              {"symbol": "KO", "net_profit": 0, "fees": 0, "closed": None, "leverage": 1}]
    s = summarise_trades(trades)
    assert s["count"] == 3 and s["net_profit"] == 10 and s["fees"] == 3
    assert s["win_rate"] == pytest.approx(100 / 3) and s["profit_factor"] == 2
    assert s["avg_win"] == 20 and s["avg_loss"] == -10 and s["leveraged"] == 1
    assert s["by_symbol"][0] == {"symbol": "AAPL", "trades": 2, "wins": 1, "net": 10}
    assert summarise_trades([])["win_rate"] is None
