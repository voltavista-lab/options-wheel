"""Entry scanner – finds best cash-secured put opportunities."""
from __future__ import annotations

from typing import Optional

import pandas as pd

from analytics.greeks import bs_put, annualized_return, expected_value_csp
from analytics.vol_regime import Regime
from analytics.position_sizer import PositionSizer
from data.models import EntrySignal


class EntryScanner:
    """Scans option chains and scores CSP entry candidates."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._sizer = PositionSizer(cfg)

    def find_best_csp(
        self,
        ticker: str,
        spot: float,
        chain: pd.DataFrame,
        regime: Regime,
        hv20: float,
        budget: float,
        cfg: dict,
    ) -> Optional[EntrySignal]:
        """Return the best CSP entry signal, or None.

        Filters: put, OTM, DTE in [dte_target-10, dte_target+15],
                 bid >= min_premium, open_interest >= 100.
        Scores: 0.40 × (ann_return/3.0) + 0.35 × max(EV,0)/premium + 0.25 × delta_fit
        Delta gate: reject if |abs(delta) - target_delta| > 0.07
        """
        if chain is None or chain.empty:
            return None

        dte_target = cfg.get("dte_target", 45)
        min_premium = cfg.get("min_premium_usd", 0.15)
        target_delta = regime.delta_target(cfg)
        delta_max_dev = 0.07
        r = 0.045

        # Filter candidates
        candidates = chain[
            (chain["option_type"] == "put")
            & (chain["strike"] < spot)
            & (chain["dte"].between(dte_target - 10, dte_target + 15))
            & (chain["bid"] >= min_premium)
            & (chain["open_interest"] >= 100)
        ].copy()

        if candidates.empty:
            # Relax OI requirement
            candidates = chain[
                (chain["option_type"] == "put")
                & (chain["strike"] < spot)
                & (chain["dte"].between(dte_target - 10, dte_target + 15))
                & (chain["bid"] >= min_premium)
            ].copy()

        if candidates.empty:
            return None

        best_score = -1.0
        best: Optional[EntrySignal] = None

        for _, row in candidates.iterrows():
            strike = float(row["strike"])
            dte = int(row["dte"])
            bid = float(row["bid"])
            iv = float(row["impliedVolatility"]) if row["impliedVolatility"] > 0 else hv20
            T = dte / 365.0

            # Re-compute Greeks with BS for consistency
            try:
                greeks = bs_put(spot, strike, T, r, iv)
            except Exception:
                continue

            abs_delta = abs(greeks.delta)

            # Delta gate
            if abs(abs_delta - target_delta) > delta_max_dev:
                continue

            premium = bid  # use bid as conservative estimate
            ann_ret = annualized_return(premium, strike, dte)
            ev = expected_value_csp(spot, strike, T, r, iv, premium)

            # Score
            delta_fit = max(0.0, 1.0 - abs(abs_delta - target_delta) / delta_max_dev)
            score = (
                0.40 * min(ann_ret / 3.0, 1.0)
                + 0.35 * (max(ev, 0.0) / premium if premium > 0 else 0.0)
                + 0.25 * delta_fit
            )

            if score <= best_score:
                continue

            # Size contracts
            contracts = self._sizer.size_contracts(
                strike=strike,
                premium=premium,
                iv=iv,
                dte=dte,
                regime=regime,
                budget=budget,
                spot=spot,
            )
            if contracts < 1:
                continue

            best_score = score
            best = EntrySignal(
                ticker=ticker,
                strike=strike,
                expiry=str(row["expiry"]),
                dte=dte,
                contracts=contracts,
                premium=premium,
                delta=greeks.delta,
                iv=iv,
                regime=regime.value,
                score=score,
                annualized_return=ann_ret,
                expected_value=ev,
                reason=(
                    f"Score {score:.3f} | delta {greeks.delta:.2f} | "
                    f"ann_ret {ann_ret:.1%} | EV {ev:.3f}"
                ),
            )

        return best
