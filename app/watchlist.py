"""The instruments the system covers. Editable later from the Settings page.

Each entry: ticker -> (display name, kind, keywords used to recognise the
instrument in an eToro export, where rows say e.g. "Buy Apple").
"""

WATCHLIST: dict[str, tuple[str, str, tuple[str, ...]]] = {
    # ETFs
    "SPY": ("SPDR S&P 500 ETF", "etf", ("spdr s&p 500", "s&p 500 etf")),
    "QQQ": ("Invesco QQQ (Nasdaq 100)", "etf", ("invesco qqq", "powershares qqq")),
    "IWM": ("iShares Russell 2000", "etf", ("russell 2000",)),
    "DIA": ("SPDR Dow Jones Industrial Average", "etf", ("dow jones industrial",)),
    "EFA": ("iShares MSCI EAFE", "etf", ("msci eafe",)),
    "EEM": ("iShares MSCI Emerging Markets", "etf", ("msci emerging",)),
    "XLF": ("Financial Select Sector SPDR", "etf", ("financial select",)),
    "XLE": ("Energy Select Sector SPDR", "etf", ("energy select",)),
    "XLV": ("Health Care Select Sector SPDR", "etf", ("health care select",)),
    "XLK": ("Technology Select Sector SPDR", "etf", ("technology select",)),
    "XLI": ("Industrial Select Sector SPDR", "etf", ("industrial select",)),
    "XLP": ("Consumer Staples Select Sector SPDR", "etf", ("consumer staples select",)),
    "XLY": ("Consumer Discretionary Select Sector SPDR", "etf", ("consumer discretionary select",)),
    "XLU": ("Utilities Select Sector SPDR", "etf", ("utilities select",)),
    "GLD": ("SPDR Gold Shares", "etf", ("spdr gold",)),
    "TLT": ("iShares 20+ Year Treasury Bond", "etf", ("20+ year treasury",)),
    # Stocks
    "AAPL": ("Apple", "stock", ("apple",)),
    "MSFT": ("Microsoft", "stock", ("microsoft",)),
    "NVDA": ("NVIDIA", "stock", ("nvidia",)),
    "AMZN": ("Amazon", "stock", ("amazon",)),
    "GOOGL": ("Alphabet", "stock", ("alphabet", "google")),
    "META": ("Meta Platforms", "stock", ("meta platforms", "facebook")),
    "TSLA": ("Tesla", "stock", ("tesla",)),
    "AMD": ("Advanced Micro Devices", "stock", ("advanced micro devices",)),
    "JPM": ("JPMorgan Chase", "stock", ("jpmorgan", "jp morgan")),
    "BAC": ("Bank of America", "stock", ("bank of america",)),
    "V": ("Visa", "stock", ("visa",)),
    "JNJ": ("Johnson & Johnson", "stock", ("johnson & johnson", "johnson and johnson")),
    "UNH": ("UnitedHealth", "stock", ("unitedhealth",)),
    "PG": ("Procter & Gamble", "stock", ("procter",)),
    "KO": ("Coca-Cola", "stock", ("coca-cola", "coca cola")),
    "WMT": ("Walmart", "stock", ("walmart", "wal-mart")),
    "COST": ("Costco", "stock", ("costco",)),
    "HD": ("Home Depot", "stock", ("home depot",)),
    "XOM": ("Exxon Mobil", "stock", ("exxon",)),
}

# Roughly the 35 largest US companies by market value at the start of 2017,
# written down from memory of the end-2016 rankings (not checked against a
# dataset). Used to test the strategy on a list that "did not know the future".
STOCKS_2017 = ["AAPL", "GOOGL", "MSFT", "BRK-B", "XOM", "AMZN", "META", "JNJ", "JPM", "GE", "WFC", "T",
               "PG", "BAC", "CVX", "VZ", "WMT", "PFE", "V", "KO", "INTC", "C", "DIS", "CMCSA", "HD",
               "MRK", "ORCL", "IBM", "CSCO", "UNH", "PEP", "PM", "MO", "SLB", "MA"]


def resolve_symbol(text: str) -> str | None:
    """Best-effort ticker for a free-text instrument name. None if unsure."""
    t = (text or "").strip()
    if not t:
        return None
    if t.upper() in WATCHLIST:
        return t.upper()
    low = t.lower()
    hits = {sym for sym, (_, _, keys) in WATCHLIST.items() if any(k in low for k in keys)}
    return hits.pop() if len(hits) == 1 else None
