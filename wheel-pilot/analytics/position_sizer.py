"""Position sizing with Kelly criterion and regime scaling."""
from __future__ import annotations

import math
from typing import List, Tuple

from scipy.stats import norm

from .greeks import bs_put
from .vol_regime import Regime
from data.models import Position


class PositionSizer:
    """Sizes new option positions using Kelly criterion and config constraints."""

    def __init__(self, cfg: dict):
        self.cfg = cfg

    # ── Budget ────────────────────────────────────────────────────────────────

    def available_budget(
        self,
        ticker: str,
        positions: List[Position],
        portfolio_value: float,
    ) -> float:
        """Compute available budget for a new CSP on ticker.

        Respects:
        - max_allocation_per_ticker (20%)
        - 15% minimum free cash buffer
        - Existing short put collateral already allocated

        Returns:
            USD budget available for new contracts (may be 0).
        """
        max_alloc = self.cfg.get("max_allocation_per_ticker", 0.20)
        min_free_pct = 0.15

        # Total collateral already used by all short puts
        total_collateral_used = sum(
            p.collateral_required
            for p in positions
            if p.option_type == "put" and p.is_short and p.status == "open"
        )

        # Collateral already used by this ticker
        ticker_collateral = sum(
            p.collateral_required
            for p in positions
            if p.ticker == ticker
            and p.option_type == "put"
            and p.is_short
            and p.status == "open"
        )

        max_for_ticker = portfolio_value * max_alloc
        remaining_for_ticker = max(0.0, max_for_ticker - ticker_collateral)

        # Must keep 15% free
        max_deployable = portfolio_value * (1.0 - min_free_pct)
        free_for_any = max(0.0, max_deployable - total_collateral_used)

        return min(remaining_for_ticker, free_for_any)

    # ── Sizing ────────────────────────────────────────────────────────────────

    def size_contracts(
        self,
        strike: float,
        premium: float,
        iv: float,
        dte: int,
        regime: Regime,
        budget: float,
        spot: float,
    ) -> int:
        """Compute number of contracts to write.

        Takes the minimum of:
        1. Kelly-derived contracts
        2. Regime-scaled max contracts
        3. Budget-derived contracts
        4. Hard cap (max_contracts_per_ticker)

        Returns:
            Non-negative integer.
        """
        if budget <= 0 or strike <= 0:
            return 0

        hard_cap = self.cfg.get("max_contracts_per_ticker", 6)
        regime_cap = max(1, int(hard_cap * regime.max_contracts_multiplier()))

        T = dte / 365.0
        kelly_n = self._kelly_contracts(spot, strike, T, iv, premium, budget)
        budget_n = int(budget / (strike * 100))

        n = min(kelly_n, regime_cap, budget_n, hard_cap)
        return max(0, n)

    def _kelly_contracts(
        self,
        S: float,
        K: float,
        T: float,
        sigma: float,
        premium: float,
        budget: float,
    ) -> int:
        """Fractional Kelly contract count.

        p = N(d2) = probability put expires OTM
        b = premium / (K - premium)  ← win/loss ratio
        f* = (p*b - q) / b  ← full Kelly fraction
        fractional_f = f* × kelly_fraction
        contracts = floor(budget × fractional_f / (K × 100))
        """
        kelly_fraction = self.cfg.get("kelly_fraction", 0.25)
        r = 0.045

        if T <= 0 or sigma <= 0:
            return int(budget / (K * 100)) if K > 0 else 0

        d2 = (math.log(S / K) + (r - 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
        p = norm.cdf(d2)  # prob OTM (win)
        q = 1.0 - p

        # Win = keep premium; Loss = K × 0.10 per share (simplified)
        loss_per_share = K * 0.10
        if loss_per_share <= 0 or premium <= 0:
            return int(budget / (K * 100)) if K > 0 else 0

        b = premium / loss_per_share
        if b <= 0:
            return 0

        f_star = (p * b - q) / b
        if f_star <= 0:
            return 0

        fractional_f = f_star * kelly_fraction
        contracts = int(budget * fractional_f / (K * 100))
        return max(0, contracts)

    # ── Concentration check ───────────────────────────────────────────────────

    def check_concentration(
        self,
        ticker: str,
        new_contracts: int,
        strike: float,
        positions: List[Position],
        portfolio_value: float,
    ) -> Tuple[bool, str]:
        """Check if adding new_contracts would breach concentration limits.

        Returns:
            (allowed: bool, reason: str)
        """
        max_alloc = self.cfg.get("max_allocation_per_ticker", 0.20)
        max_contracts = self.cfg.get("max_contracts_per_ticker", 6)

        # Existing contracts + collateral for this ticker
        existing_contracts = sum(
            p.n_contracts
            for p in positions
            if p.ticker == ticker and p.option_type == "put" and p.is_short and p.status == "open"
        )
        existing_collateral = sum(
            p.collateral_required
            for p in positions
            if p.ticker == ticker and p.option_type == "put" and p.is_short and p.status == "open"
        )

        total_contracts = existing_contracts + new_contracts
        if total_contracts > max_contracts:
            return False, (
                f"{ticker}: would have {total_contracts} contracts, max is {max_contracts}"
            )

        new_collateral = new_contracts * strike * 100
        total_collateral = existing_collateral + new_collateral
        alloc_pct = total_collateral / portfolio_value if portfolio_value > 0 else 1.0
        if alloc_pct > max_alloc:
            return False, (
                f"{ticker}: allocation {alloc_pct:.1%} would exceed {max_alloc:.1%} limit"
            )

        return True, "ok"
