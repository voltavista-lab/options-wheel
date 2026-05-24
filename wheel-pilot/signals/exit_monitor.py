"""Exit signal monitor for open short options."""
from __future__ import annotations

from typing import Optional

import pandas as pd

from analytics.vol_regime import Regime
from data.models import Position, ExitSignal


class ExitMonitor:
    """Evaluates open positions and emits ExitSignals when exit criteria are met."""

    def __init__(self, cfg: dict):
        self.cfg = cfg

    def evaluate(
        self,
        pos: Position,
        spot: float,
        chain: pd.DataFrame,
        regime: Regime,
    ) -> Optional[ExitSignal]:
        """Return an ExitSignal if any exit criterion is triggered.

        Priority order:
        1. loss_multiplier >= max_loss_multiplier → HARD_STOP (critical)
        2. dte <= 5 and spot < strike (ITM near expiry) → ASSIGN_ACCEPT or ASSIGN_AVOID
        3. pnl_as_pct_of_max >= profit_target_pct → TAKE_PROFIT
        4. regime == WAIT and pnl_as_pct_of_max >= 0.30 → TAKE_PROFIT (regime collapsed)
        5. Default → None
        """
        if pos.option_type == "shares" or not pos.is_short:
            return None

        max_loss_mult = self.cfg.get("max_loss_multiplier", 2.0)
        profit_target = self.cfg.get("profit_target_pct", 0.50)

        # 1. Hard stop
        if pos.loss_multiplier >= max_loss_mult:
            return ExitSignal(
                ticker=pos.ticker,
                position_id=pos.position_id,
                action="HARD_STOP",
                urgency="critical",
                reason=(
                    f"Loss multiplier {pos.loss_multiplier:.2f}x >= {max_loss_mult}x. "
                    "Close immediately to limit further loss."
                ),
            )

        # 2. ITM near expiry
        if pos.dte <= 5 and pos.option_type == "put" and pos.strike and spot < pos.strike:
            if regime != Regime.SELL_VOL and pos.loss_multiplier < 1.5:
                return ExitSignal(
                    ticker=pos.ticker,
                    position_id=pos.position_id,
                    action="ASSIGN_ACCEPT",
                    urgency="urgent",
                    reason=(
                        f"Put ITM at expiry: spot {spot:.2f} < strike {pos.strike:.2f}, "
                        f"DTE={pos.dte}. Accept assignment to acquire shares."
                    ),
                )
            else:
                return ExitSignal(
                    ticker=pos.ticker,
                    position_id=pos.position_id,
                    action="ASSIGN_AVOID",
                    urgency="critical",
                    reason=(
                        f"Put ITM at expiry: spot {spot:.2f} < strike {pos.strike:.2f}, "
                        f"DTE={pos.dte}. Avoid assignment – close or roll urgently."
                    ),
                )

        # 3. Take profit
        if pos.pnl_as_pct_of_max >= profit_target:
            return ExitSignal(
                ticker=pos.ticker,
                position_id=pos.position_id,
                action="TAKE_PROFIT",
                urgency="normal",
                reason=(
                    f"Profit target reached: {pos.pnl_as_pct_of_max:.0%} of max "
                    f"(target {profit_target:.0%})."
                ),
            )

        # 4. Regime collapsed – exit early at 30%
        if regime == Regime.WAIT and pos.pnl_as_pct_of_max >= 0.30:
            return ExitSignal(
                ticker=pos.ticker,
                position_id=pos.position_id,
                action="TAKE_PROFIT",
                urgency="urgent",
                reason=(
                    f"Regime collapsed to WAIT. Taking {pos.pnl_as_pct_of_max:.0%} "
                    "profit early to free collateral."
                ),
            )

        return None
