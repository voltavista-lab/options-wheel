"""Roll decision engine for open short options."""
from __future__ import annotations

from enum import Enum
from typing import Optional

import pandas as pd

from .greeks import find_strike_by_delta
from .vol_regime import Regime
from data.models import Position, RollSignal


class RollAction(Enum):
    HOLD = "HOLD"
    TAKE_PROFIT = "TAKE_PROFIT"
    ROLL_TIME = "ROLL_TIME"
    ROLL_DEFENSIVE = "ROLL_DEFENSIVE"
    HARD_STOP = "HARD_STOP"
    ASSIGN_ACCEPT = "ASSIGN_ACCEPT"
    ASSIGN_AVOID = "ASSIGN_AVOID"


class RollEngine:
    """Evaluates open positions and generates roll signals."""

    def __init__(self, cfg: dict):
        self.cfg = cfg

    def evaluate(
        self,
        pos: Position,
        spot: float,
        chain: pd.DataFrame,
        regime: Regime,
    ) -> Optional[RollSignal]:
        """Evaluate a position and return a RollSignal if action is needed.

        Priority order (checked top-down, first match wins):
        1. loss_multiplier >= max_loss_multiplier → HARD_STOP (never roll down)
        2. pnl_as_pct_of_max >= profit_target_pct → TAKE_PROFIT
        3. abs(current_delta) >= delta_roll_trigger → ROLL_DEFENSIVE
        4. dte <= dte_exit_early → ROLL_TIME
        5. Default → None (HOLD)
        """
        if pos.option_type == "shares" or not pos.is_short:
            return None

        max_loss_mult = self.cfg.get("max_loss_multiplier", 2.0)
        profit_target = self.cfg.get("profit_target_pct", 0.50)
        delta_trigger = self.cfg.get("delta_roll_trigger", 0.50)
        dte_exit_early = self.cfg.get("dte_exit_early", 21)
        dte_target = self.cfg.get("dte_target", 45)

        # 1. Hard stop – NEVER suggest rolling down
        if pos.loss_multiplier >= max_loss_mult:
            return RollSignal(
                ticker=pos.ticker,
                position_id=pos.position_id,
                action=RollAction.HARD_STOP.value,
                current_strike=pos.strike,
                new_strike=None,      # NEVER suggest a roll down
                new_dte=None,
                reason=(
                    f"Loss multiplier {pos.loss_multiplier:.2f}x >= {max_loss_mult}x limit. "
                    "Close position immediately."
                ),
                urgency="critical",
            )

        # 2. Take profit
        if pos.pnl_as_pct_of_max >= profit_target:
            return RollSignal(
                ticker=pos.ticker,
                position_id=pos.position_id,
                action=RollAction.TAKE_PROFIT.value,
                current_strike=pos.strike,
                new_strike=None,
                new_dte=None,
                reason=(
                    f"P&L {pos.pnl_as_pct_of_max:.0%} of max profit reached "
                    f"(target {profit_target:.0%})."
                ),
                urgency="normal",
            )

        # 3. Delta breach – defensive roll
        if abs(pos.current_delta) >= delta_trigger:
            new_strike = self._find_defensive_strike(pos, spot, chain, regime)
            return RollSignal(
                ticker=pos.ticker,
                position_id=pos.position_id,
                action=RollAction.ROLL_DEFENSIVE.value,
                current_strike=pos.strike,
                new_strike=new_strike,
                new_dte=dte_target,
                reason=(
                    f"Delta {pos.current_delta:.2f} >= trigger {delta_trigger}. "
                    "Roll to lower delta strike."
                ),
                urgency="urgent",
            )

        # 4. Time roll
        if pos.dte <= dte_exit_early:
            new_strike = self._find_roll_strike(pos, spot, chain, regime)
            return RollSignal(
                ticker=pos.ticker,
                position_id=pos.position_id,
                action=RollAction.ROLL_TIME.value,
                current_strike=pos.strike,
                new_strike=new_strike,
                new_dte=dte_target,
                reason=(
                    f"DTE {pos.dte} <= {dte_exit_early}. Roll to {dte_target}-DTE cycle."
                ),
                urgency="normal",
            )

        return None

    # ── Strike search helpers ─────────────────────────────────────────────────

    def _find_roll_strike(
        self,
        pos: Position,
        spot: float,
        chain: pd.DataFrame,
        regime: Regime,
    ) -> Optional[float]:
        """Find a same-delta strike at dte_target in the chain."""
        dte_target = self.cfg.get("dte_target", 45)
        target_delta = regime.delta_target(self.cfg)

        if chain is not None and not chain.empty:
            puts = chain[
                (chain["option_type"] == "put")
                & (chain["dte"].between(dte_target - 10, dte_target + 15))
            ]
            if not puts.empty:
                puts = puts.copy()
                puts["delta_diff"] = (puts["delta"].abs() - target_delta).abs()
                best = puts.nsmallest(1, "delta_diff")
                if not best.empty:
                    return float(best.iloc[0]["strike"])

        # Fallback to BS
        T = dte_target / 365.0
        iv = pos.current_iv if pos.current_iv > 0 else 0.30
        return find_strike_by_delta(spot, T, 0.045, iv, target_delta)

    def _find_defensive_strike(
        self,
        pos: Position,
        spot: float,
        chain: pd.DataFrame,
        regime: Regime,
    ) -> Optional[float]:
        """Find strike with target_delta - 0.05 in the next cycle."""
        dte_target = self.cfg.get("dte_target", 45)
        target_delta = max(0.10, regime.delta_target(self.cfg) - 0.05)

        if chain is not None and not chain.empty:
            puts = chain[
                (chain["option_type"] == "put")
                & (chain["dte"].between(dte_target - 10, dte_target + 15))
            ]
            if not puts.empty:
                puts = puts.copy()
                puts["delta_diff"] = (puts["delta"].abs() - target_delta).abs()
                best = puts.nsmallest(1, "delta_diff")
                if not best.empty:
                    return float(best.iloc[0]["strike"])

        T = dte_target / 365.0
        iv = pos.current_iv if pos.current_iv > 0 else 0.30
        return find_strike_by_delta(spot, T, 0.045, iv, target_delta)
