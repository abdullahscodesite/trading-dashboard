"""Risk Manager Agent: sizes every trade and can veto it.

Input:  account value, cash, amount already invested, entry and stop prices,
        and the market regime.
Output: the amount to invest, or a veto with the reason.

The backtest and the live system both call this same code.
"""
from __future__ import annotations

from app.agents.regime import CALM, CHOPPY, STRESSED
from app.config import Limits

REGIME_SIZE = {CALM: 1.0, CHOPPY: 0.5, STRESSED: 0.0}


def stop_and_target(entry: float, atr: float, stop_mult: float, reward_to_risk: float) -> tuple[float, float]:
    risk = stop_mult * atr
    return entry - risk, entry + reward_to_risk * risk


def size_position(equity: float, cash: float, invested: float, entry: float, stop: float,
                  regime: int, limits: Limits, commission: float = 0.0) -> tuple[float, str | None]:
    """Returns (amount to invest, veto reason). The amount is 0 when vetoed."""
    mult = REGIME_SIZE[regime]
    if mult == 0:
        return 0.0, "Market is stressed: no new buys."
    if not (0 < stop < entry):
        return 0.0, "Stop-loss must be below the entry price."
    by_risk = equity * limits.risk_per_trade * mult / (entry - stop) * entry
    cap = equity * limits.max_position * mult
    room = equity * limits.max_invested - invested
    amount = min(by_risk, cap, room, cash - commission)
    if amount < equity * limits.min_position:
        if room <= cash - commission and room < equity * limits.min_position:
            return 0.0, f"Already at the {limits.max_invested:.0%} invested limit."
        return 0.0, "Not enough cash or room for a meaningful position."
    return amount, None


def check_ticket(entry: float, stop: float, target: float, leverage: float, limits: Limits,
                 day_loss_pct: float = 0.0, paused: bool = False, event: str | None = None) -> str | None:
    """Rule checks on a proposed order. Returns a veto reason or None."""
    if paused:
        return "Trading is paused."
    if leverage > limits.max_leverage:
        return "No leverage allowed."
    if not (stop < entry < target):
        return "Stop must be below entry and target above it."
    if (target - entry) / (entry - stop) < limits.min_reward_to_risk - 1e-9:
        return f"Reward-to-risk is below 1:{limits.min_reward_to_risk:g}."
    if day_loss_pct <= -limits.daily_loss_limit:
        return f"Daily loss limit of {limits.daily_loss_limit:.0%} was hit: no new trades until tomorrow."
    if event:
        return f"Scheduled event ({event}): new trades are paused around it."
    return None
