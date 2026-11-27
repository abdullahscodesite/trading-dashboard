"""Settings. API keys come from the .env file and never live in code."""
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
# Your Obsidian vault sits next to this project folder. The accuracy report is added to this note.
VAULT_ACCURACY_NOTE = ROOT.parent / "Boodzmap" / "Projects" / "Trading Assistant - Accuracy Reports.md"
load_dotenv(ROOT / ".env")

# A fixed year of data is locked away (decided 19 Nov 2026, option A). Nothing
# is tuned or retrained on it; it is tested once, at the very end, and
# reported separately. Data from the day after HOLDOUT_END onwards is new
# data: the retrainer may use it.
HOLDOUT_START = "2025-11-14"
HOLDOUT_END = "2026-11-13"

# Free intraday data only starts in August 2026 (inside the year above), so
# day trading has its own fixed holdout: the last 10 sessions up to 18 Nov 2026.
INTRADAY_HOLDOUT = ("2026-11-05", "2026-11-18")


def in_holdout(day: str) -> bool:
    return HOLDOUT_START <= day[:10] <= HOLDOUT_END


def in_intraday_holdout(day: str) -> bool:
    return INTRADAY_HOLDOUT[0] <= day[:10] <= INTRADAY_HOLDOUT[1]

# Long-term "core" holdings and the lazy-portfolio benchmark: London-listed
# index ETFs that UK investors can hold as real shares, priced in pounds.
# VUSA = Vanguard S&P 500 (0.07% a year), VWRL = Vanguard FTSE All-World
# (0.19% a year). Those yearly charges are already inside the prices.
CORE_MIX = {"VUSA.L": 0.5, "VWRL.L": 0.5}
CORE_NAMES = {"VUSA.L": "Vanguard S&P 500 (VUSA)", "VWRL.L": "Vanguard FTSE All-World (VWRL)"}
FX_TICKER = "GBPUSD=X"  # dollars per pound
LAZY_MONTHS = 12  # the lazy portfolio drips the pot in over this many monthly buys


@dataclass(frozen=True)
class Limits:
    """Risk limits. The percentage limits are fractions of the ACTIVE pot."""
    start_balance: float = 75_685.90   # demo account balance
    currency: str = "GBP"
    real_pot_size: float | None = None  # set this to size trades as if for a real pot
    core_pct: float = 0.85             # share kept in long-term index ETFs
    risk_per_trade: float = 0.01
    max_position: float = 0.10
    max_invested: float = 0.60
    daily_loss_limit: float = 0.02     # no new trades the day after a 2% loss
    kill_switch_drawdown: float = 0.10  # active pot down 10% from its peak: stop
    kill_cooloff_days: int = 63        # backtest only: assume you switch it back on after 3 months
    min_reward_to_risk: float = 2.0
    min_position: float = 0.01
    max_leverage: float = 1.0          # real shares only
    earnings_skip_days: int = 2

    @property
    def pot(self) -> float:
        return self.real_pot_size or self.start_balance

    @property
    def core_pot(self) -> float:
        return self.pot * self.core_pct

    @property
    def active_pot(self) -> float:
        return self.pot * (1 - self.core_pct)


@dataclass(frozen=True)
class Costs:
    """Costs for real shares (no CFDs, so no overnight fees)."""
    pct_per_side: float = 0.001   # half the spread plus slippage on each buy and sell
    commission: float = 0.0       # eToro's fee page says "$1 or $2 may apply" per open and close depending on
                                  # country; you see no fee before ordering, so 0 (tested at $1 as a check)
    fx_pct: float = 0.0075        # pound/dollar conversion: 0.75% on each buy and each sell for a UK GBP account
                                  # (etoro.com/trading/fees/conversion, "Local currency account <> USD", checked 19 Nov 2026)
    fx_mode: str = "per_trade"    # 'per_trade': you trade from a pound balance, so every buy and sell
                                  # of a US share is converted (the default: you trade in pounds)
                                  # 'once': converted once into a dollar balance

    @property
    def side(self) -> float:
        return self.pct_per_side + (self.fx_pct if self.fx_mode == "per_trade" else 0.0)

    @property
    def deposit(self) -> float:
        return self.fx_pct if self.fx_mode == "once" else 0.0


LIMITS = Limits()
COSTS = Costs()


def require(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise SystemExit(
            f"Missing {name}. Open {ROOT / '.env'} and paste your key after '{name}='."
        )
    return value
