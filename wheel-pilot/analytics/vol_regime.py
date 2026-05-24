"""Volatility regime classification."""
from __future__ import annotations

import math
import os
import sqlite3
from datetime import date
from enum import Enum
from typing import Optional

import numpy as np
import pandas as pd


class Regime(Enum):
    WAIT = "WAIT"
    STANDARD = "STANDARD"
    AGGRESSIVE = "AGGRESSIVE"
    SELL_VOL = "SELL_VOL"

    def allows_new_entry(self) -> bool:
        """False only for WAIT."""
        return self != Regime.WAIT

    def delta_target(self, cfg: dict) -> float:
        """Delta magnitude target for new entries."""
        base = cfg.get("delta_target", 0.25)
        if self == Regime.STANDARD:
            return base
        if self == Regime.AGGRESSIVE:
            return base - 0.05
        if self == Regime.SELL_VOL:
            return base - 0.08
        return base  # WAIT – shouldn't be called

    def max_contracts_multiplier(self) -> float:
        """Scale factor applied to max_contracts_per_ticker."""
        return {
            Regime.WAIT: 0.0,
            Regime.STANDARD: 1.0,
            Regime.AGGRESSIVE: 0.67,
            Regime.SELL_VOL: 0.50,
        }[self]

    @property
    def emoji(self) -> str:
        return {
            Regime.WAIT: "\u23f8\ufe0f",       # ⏸️
            Regime.STANDARD: "\U0001f7e2",     # 🟢
            Regime.AGGRESSIVE: "\U0001f7e1",   # 🟡
            Regime.SELL_VOL: "\U0001f534",     # 🔴
        }[self]


class VolRegimeClassifier:
    """Classifies volatility regime using IV rank and IV/HV ratio."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._db_path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            cfg.get("cache_db", "data/cache/wheel.db"),
        )
        os.makedirs(os.path.dirname(self._db_path), exist_ok=True)
        self._init_db()

    # ── DB helpers ────────────────────────────────────────────────────────────

    def _init_db(self) -> None:
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS iv_history (
                    ticker TEXT,
                    as_of TEXT,
                    iv REAL,
                    PRIMARY KEY (ticker, as_of)
                )"""
            )

    def _store_iv(self, ticker: str, iv: float) -> None:
        today = date.today().isoformat()
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO iv_history (ticker, as_of, iv) VALUES (?,?,?)",
                (ticker, today, iv),
            )

    def _fetch_iv_history(self, ticker: str, days: int = 252) -> list[float]:
        with sqlite3.connect(self._db_path) as conn:
            cur = conn.execute(
                "SELECT iv FROM iv_history WHERE ticker=? ORDER BY as_of DESC LIMIT ?",
                (ticker, days),
            )
            return [row[0] for row in cur.fetchall()]

    # ── Core analytics ────────────────────────────────────────────────────────

    def realized_vol(self, prices: pd.Series, window: int = 20) -> float:
        """Annualised historical volatility via log returns std × sqrt(252)."""
        if prices is None or len(prices) < window + 1:
            return 0.30  # fallback
        log_returns = np.log(prices / prices.shift(1)).dropna()
        hv = log_returns.tail(window).std() * math.sqrt(252)
        return float(hv) if not math.isnan(hv) else 0.30

    def _current_iv(self, chain: pd.DataFrame) -> float:
        """Median ATM implied volatility from the chain."""
        if chain is None or chain.empty:
            return 0.30
        puts = chain[chain["option_type"] == "put"].copy()
        if puts.empty:
            puts = chain.copy()
        # Sort by open interest, take top contracts
        if "open_interest" in puts.columns:
            puts = puts.sort_values("open_interest", ascending=False)
        iv_vals = puts["impliedVolatility"].dropna()
        iv_vals = iv_vals[iv_vals > 0]
        if iv_vals.empty:
            return 0.30
        return float(iv_vals.median())

    def iv_rank(self, ticker: str, chain: pd.DataFrame) -> float:
        """IV rank = (current_iv − 52w_low) / (52w_high − 52w_low)."""
        current_iv = self._current_iv(chain)
        self._store_iv(ticker, current_iv)

        history = self._fetch_iv_history(ticker, days=252)
        if len(history) < 10:
            # Not enough history – use a rough estimate
            return 0.40

        iv_low = min(history)
        iv_high = max(history)
        if iv_high == iv_low:
            return 0.50
        rank = (current_iv - iv_low) / (iv_high - iv_low)
        return max(0.0, min(1.0, rank))

    def iv_percentile(self, ticker: str, chain: pd.DataFrame) -> float:
        """Fraction of past IVs that are below current IV."""
        current_iv = self._current_iv(chain)
        history = self._fetch_iv_history(ticker, days=252)
        if not history:
            return 0.50
        below = sum(1 for v in history if v < current_iv)
        return below / len(history)

    def classify(
        self,
        ivr: float,
        hv20: float,
        chain: pd.DataFrame,
    ) -> Regime:
        """Classify regime from IV rank, HV20, and chain.

        Classification matrix:
            IV/HV < 1.10 → always WAIT
            IV/HV ≥ 1.10:
                ivr < 0.30  → WAIT
                0.30–0.50   → STANDARD
                0.50–0.70   → AGGRESSIVE
                > 0.70      → SELL_VOL
        """
        current_iv = self._current_iv(chain)
        min_ratio = self.cfg.get("iv_hv_ratio_min", 1.10)

        if hv20 > 0:
            iv_hv_ratio = current_iv / hv20
        else:
            iv_hv_ratio = 1.0

        if iv_hv_ratio < min_ratio:
            return Regime.WAIT

        wait_thresh = self.cfg.get("iv_rank_wait_threshold", 0.30)
        std_thresh = self.cfg.get("iv_rank_standard_threshold", 0.50)
        agg_thresh = self.cfg.get("iv_rank_aggressive_threshold", 0.70)

        if ivr < wait_thresh:
            return Regime.WAIT
        if ivr < std_thresh:
            return Regime.STANDARD
        if ivr < agg_thresh:
            return Regime.AGGRESSIVE
        return Regime.SELL_VOL
