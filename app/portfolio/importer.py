"""Reads the portfolio and trade history from files you upload (CSV or Excel).

No broker connection. Accepts the eToro account statement (.xlsx) and the
simple templates in uploads/templates. Column names are matched loosely, and
anything that cannot be read is reported instead of being silently dropped.
"""
from __future__ import annotations

import csv
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from app.watchlist import resolve_symbol

# canonical field -> accepted column names (compared after normalising)
TRADE_COLUMNS = {
    "symbol": ["symbol", "ticker", "instrument", "asset"],
    "action": ["action", "details", "name", "description"],
    "side": ["side", "direction", "longshort", "type", "buysell"],
    "opened": ["opened", "opendate", "opentime", "entrydate", "date", "opendatetime"],
    "closed": ["closed", "closedate", "closetime", "exitdate", "closedatetime"],
    "open_rate": ["openrate", "entry", "entryprice", "openprice", "buyprice"],
    "close_rate": ["closerate", "exit", "exitprice", "closeprice", "sellprice"],
    "units": ["units", "size", "quantity", "shares", "qty"],
    "investment": ["amount", "investment", "invested", "amountusd", "investedusd"],
    "leverage": ["leverage"],
    "net_profit": ["profit", "profitusd", "pnl", "pl", "netprofit", "profitloss", "pnlusd"],
    "spread_fees": ["spreadfeesusd", "spreadfees", "spread", "marketspreadusd"],
    "overnight_fees": ["overnightfeesanddividends", "rolloverfeesanddividends", "overnightfees",
                       "rolloverfees", "fees", "feesusd"],
    "stop_loss": ["stoplossrate", "stoploss", "stop", "sl"],
    "take_profit": ["takeprofitrate", "takeprofit", "target", "tp"],
    "position_id": ["positionid", "id", "tradeid"],
}
POSITION_COLUMNS = {k: v for k, v in TRADE_COLUMNS.items()
                    if k in ("symbol", "action", "side", "opened", "open_rate", "units",
                             "investment", "leverage", "stop_loss", "take_profit", "position_id")}
POSITION_COLUMNS["open_rate"] = TRADE_COLUMNS["open_rate"] + ["avgprice", "averageprice", "price"]

DATE_FORMATS = ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y", "%d-%m-%Y %H:%M:%S",
                "%d-%m-%Y", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y", "%d %b %Y", "%d %B %Y")


def norm(header: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(header or "").lower())


def to_number(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "").replace("$", "").replace("%", "")
    if s in ("", "-", "n/a", "N/A"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    try:
        n = float(s.strip("()"))
    except ValueError:
        return None
    return -n if neg else n


def to_datetime(v: Any) -> datetime | None:
    """ISO dates first, then day-first formats (eToro writes dd/mm/yyyy)."""
    if isinstance(v, datetime):
        return v
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    s = str(v or "").strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        pass
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def read_tables(path: Path) -> dict[str, list[dict]]:
    """Returns {sheet name: rows}. A CSV counts as one sheet."""
    path = Path(path)
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        return {ws.title: _rows_to_dicts(list(ws.iter_rows(values_only=True))) for ws in wb.worksheets}
    if path.suffix.lower() in (".csv", ".txt", ".tsv"):
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        try:
            dialect = csv.Sniffer().sniff(text[:4000], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        return {path.stem: _rows_to_dicts(list(csv.reader(text.splitlines(), dialect)))}
    raise ValueError(f"Unsupported file type: {path.name}. Use .csv or .xlsx.")


def _rows_to_dicts(rows: list) -> list[dict]:
    rows = [r for r in rows if r and any(c not in (None, "") for c in r)]
    if not rows:
        return []
    # the header is the first row that has at least 3 filled cells
    start = next((i for i, r in enumerate(rows) if sum(c not in (None, "") for c in r) >= 3), 0)
    header = [str(c).strip() if c is not None else "" for c in rows[start]]
    return [dict(zip(header, r)) for r in rows[start + 1:]]


def map_columns(headers: list[str], spec: dict[str, list[str]]) -> dict[str, str]:
    """canonical field -> actual header. Exact names win over later aliases."""
    by_norm = {norm(h): h for h in headers if h}
    mapping, used = {}, set()
    for field, aliases in spec.items():
        for a in aliases:
            if a in by_norm and by_norm[a] not in used:
                mapping[field] = by_norm[a]
                used.add(by_norm[a])
                break
    return mapping


def classify(rows: list[dict]) -> str | None:
    """'trades', 'positions' or None, judged from the column names."""
    if not rows:
        return None
    m = map_columns(list(rows[0].keys()), TRADE_COLUMNS)
    has_instrument = "symbol" in m or "action" in m
    if has_instrument and "net_profit" in m and ("closed" in m or "close_rate" in m):
        return "trades"
    if has_instrument and ("units" in m or "investment" in m) and "closed" not in m:
        return "positions"
    return None


def _instrument(raw: dict, m: dict) -> tuple[str | None, str, str | None]:
    """(symbol, name, side hinted by an eToro-style 'Buy Apple' action)."""
    sym_text = str(raw.get(m.get("symbol", ""), "") or "").strip()
    action = str(raw.get(m.get("action", ""), "") or "").strip()
    hint = None
    match = re.match(r"^(buy|sell)\s+(.+)$", action, re.I)
    if match:
        hint, action = match.group(1).upper(), match.group(2).strip()
    name = action or sym_text
    if re.fullmatch(r"[A-Za-z][A-Za-z.\-]{0,6}", sym_text):
        return sym_text.upper(), name, hint
    return resolve_symbol(sym_text) or resolve_symbol(action), name, hint


def _side(raw: dict, m: dict, hint: str | None) -> str:
    s = str(raw.get(m.get("side", ""), "") or "").strip().lower()
    if s in ("sell", "short", "s"):
        return "SELL"
    if s in ("buy", "long", "b"):
        return "BUY"
    return hint or "BUY"


def parse_trades(rows: list[dict]) -> tuple[list[dict], list[str]]:
    if not rows:
        return [], ["The file has no rows."]
    m = map_columns(list(rows[0].keys()), TRADE_COLUMNS)
    problems = []
    if "net_profit" not in m:
        return [], ["No profit column found. Expected a column such as 'Profit' or 'P&L'."]
    if "closed" not in m:
        problems.append("No close-date column found; weekday and holding-period analysis will be skipped.")
    trades = []
    for n, raw in enumerate(rows, start=2):
        net = to_number(raw.get(m["net_profit"]))
        symbol, name, hint = _instrument(raw, m)
        if net is None or not name:
            if any(v not in (None, "") for v in raw.values()):
                problems.append(f"Row {n}: skipped, no instrument or no profit figure.")
            continue
        opened, closed = (to_datetime(raw.get(m.get(k, ""))) for k in ("opened", "closed"))
        if opened and closed and closed < opened:
            problems.append(f"Row {n} ({name}): close date is before open date; check the date format.")
        spread = to_number(raw.get(m.get("spread_fees", ""))) or 0
        overnight = to_number(raw.get(m.get("overnight_fees", ""))) or 0
        investment = to_number(raw.get(m.get("investment", ""))) or 0
        if symbol is None:
            problems.append(f"Row {n}: could not match '{name}' to a ticker; kept under its name.")
        trades.append({
            "position_id": str(raw.get(m.get("position_id", ""), "") or ""),
            "symbol": symbol or name, "name": name, "symbol_known": symbol is not None,
            "side": _side(raw, m, hint),
            "opened": opened.isoformat() if opened else None,
            "closed": closed.isoformat() if closed else None,
            "open_rate": to_number(raw.get(m.get("open_rate", ""))),
            "close_rate": to_number(raw.get(m.get("close_rate", ""))),
            "units": to_number(raw.get(m.get("units", ""))),
            "investment": investment,
            "leverage": to_number(raw.get(m.get("leverage", ""))) or 1,
            "fees": abs(spread) + abs(min(overnight, 0)),
            "net_profit": net,
            "return_pct": net / investment * 100 if investment else None,
            "stop_loss": to_number(raw.get(m.get("stop_loss", ""))),
            "take_profit": to_number(raw.get(m.get("take_profit", ""))),
        })
    trades.sort(key=lambda t: t["closed"] or "", reverse=True)
    return trades, problems


def parse_positions(rows: list[dict]) -> tuple[list[dict], list[str]]:
    if not rows:
        return [], ["The file has no rows."]
    m = map_columns(list(rows[0].keys()), POSITION_COLUMNS)
    problems, positions = [], []
    for n, raw in enumerate(rows, start=2):
        symbol, name, hint = _instrument(raw, m)
        units = to_number(raw.get(m.get("units", "")))
        rate = to_number(raw.get(m.get("open_rate", "")))
        amount = to_number(raw.get(m.get("investment", "")))
        if not name:
            continue
        if amount is None and units is not None and rate is not None:
            amount = units * rate
        if units is None and amount is not None and rate:
            units = amount / rate
        if amount is None:
            problems.append(f"Row {n} ({name}): skipped, needs an amount or units plus entry price.")
            continue
        if symbol is None:
            problems.append(f"Row {n}: could not match '{name}' to a ticker; kept under its name.")
        opened = to_datetime(raw.get(m.get("opened", "")))
        positions.append({
            "symbol": symbol or name, "name": name, "symbol_known": symbol is not None,
            "side": _side(raw, m, hint), "units": units, "open_rate": rate, "amount": amount,
            "opened": opened.isoformat() if opened else None,
            "leverage": to_number(raw.get(m.get("leverage", ""))) or 1,
            "stop_loss": to_number(raw.get(m.get("stop_loss", ""))),
            "take_profit": to_number(raw.get(m.get("take_profit", ""))),
        })
    return positions, problems


def import_folder(folder: Path) -> dict:
    """Reads every CSV/Excel file in the folder and sorts sheets into trades
    and positions. Duplicate trades (same position id) are counted once."""
    trades, positions, notes, seen = [], [], [], set()
    files = sorted(p for p in Path(folder).iterdir()
                   if p.is_file() and p.suffix.lower() in (".csv", ".xlsx", ".xlsm", ".tsv", ".txt"))
    for path in files:
        try:
            tables = read_tables(path)
        except Exception as e:  # unreadable file: report it and carry on
            notes.append(f"{path.name}: could not be read ({e}).")
            continue
        recognised = False
        for sheet, rows in tables.items():
            kind = classify(rows)
            label = path.name if len(tables) == 1 else f"{path.name} / {sheet}"
            if kind == "trades":
                found, problems = parse_trades(rows)
                for t in found:
                    key = t["position_id"] or (t["symbol"], t["opened"], t["closed"], t["net_profit"])
                    if key not in seen:
                        seen.add(key)
                        trades.append(t)
                notes.append(f"{label}: {len(found)} closed trades read.")
            elif kind == "positions":
                found, problems = parse_positions(rows)
                positions.extend(found)
                notes.append(f"{label}: {len(found)} open positions read.")
            else:
                continue
            recognised = True
            notes.extend(f"{label}: {p}" for p in problems)
        if not recognised:
            notes.append(f"{path.name}: no sheet looked like trades or positions; nothing imported.")
    trades.sort(key=lambda t: t["closed"] or "", reverse=True)
    return {"files": [p.name for p in files], "trades": trades, "positions": positions, "notes": notes}
