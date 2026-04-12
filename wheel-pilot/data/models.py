"""Domain dataclasses for wheel-pilot."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Optional


@dataclass
class Position:
    """Represents a single open position (shares, short put, or short call)."""

    position_id: str
    ticker: str
    option_type: str          # "put", "call", or "shares"
    strike: Optional[float]   # None for shares
    expiry: Optional[str]     # None for shares, "YYYY-MM-DD" string
    contracts: float          # negative = short option, positive = share count
    entry_premium: float      # per-share premium; 0 for shares
    entry_date: str           # "YYYY-MM-DD"

    # Fields updated by fetcher.refresh_positions
    current_premium: float = 0.0
    current_delta: float = 0.0
    current_iv: float = 0.0
    dte: int = 0
    unrealized_pnl: float = 0.0
    status: str = "open"

    # ── Derived properties ────────────────────────────────────────────────────

    @property
    def is_short(self) -> bool:
        """True when this is a short option position."""
        return self.option_type in ("put", "call") and self.contracts < 0

    @property
    def n_contracts(self) -> int:
        """Absolute number of option contracts."""
        return abs(int(self.contracts))

    @property
    def premium_received(self) -> float:
        """Total premium collected at entry (USD)."""
        if self.option_type == "shares":
            return 0.0
        return self.entry_premium * self.n_contracts * 100

    @property
    def max_profit(self) -> float:
        """Maximum profit = premium received for short options."""
        return self.premium_received

    @property
    def collateral_required(self) -> float:
        """Cash collateral required for short puts (strike × n_contracts × 100)."""
        if self.option_type == "put" and self.is_short and self.strike:
            return self.strike * self.n_contracts * 100
        return 0.0

    @property
    def pnl_as_pct_of_max(self) -> float:
        """Profit realised as fraction of max profit (0→1 = 0%→100%)."""
        if self.premium_received == 0:
            return 0.0
        return self.unrealized_pnl / self.premium_received

    @property
    def loss_multiplier(self) -> float:
        """How many times the original premium we are losing (>1 means losing more than received)."""
        if self.premium_received == 0:
            return 0.0
        if self.unrealized_pnl >= 0:
            return 0.0
        return abs(self.unrealized_pnl) / self.premium_received

    @property
    def health(self) -> str:
        """Qualitative health label: healthy / warning / critical."""
        lm = self.loss_multiplier
        if lm >= 2.0:
            return "critical"
        if lm >= 1.0 or self.pnl_as_pct_of_max < -0.25:
            return "warning"
        return "healthy"


@dataclass
class OptionContract:
    """A single option row from the market chain."""

    ticker: str
    option_type: str   # "put" or "call"
    strike: float
    expiry: str        # "YYYY-MM-DD"
    dte: int
    bid: float
    ask: float
    last: float
    volume: int
    open_interest: int
    impliedVolatility: float
    delta: float
    gamma: float
    theta: float
    vega: float

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0


@dataclass
class EntrySignal:
    """A new CSP entry opportunity."""

    ticker: str
    strike: float
    expiry: str
    dte: int
    contracts: int
    premium: float
    delta: float
    iv: float
    regime: str
    score: float
    annualized_return: float
    expected_value: float
    signal_type: str = "ENTRY"
    urgency: str = "normal"
    reason: str = ""


@dataclass
class ExitSignal:
    """Signal to close or manage an existing position."""

    ticker: str
    position_id: str
    action: str        # TAKE_PROFIT / HARD_STOP / ASSIGN_ACCEPT / ASSIGN_AVOID
    urgency: str       # normal / urgent / critical
    reason: str
    signal_type: str = "EXIT"


@dataclass
class RollSignal:
    """Signal to roll an existing position."""

    ticker: str
    position_id: str
    action: str        # HOLD / TAKE_PROFIT / ROLL_TIME / ROLL_DEFENSIVE / HARD_STOP / ASSIGN_ACCEPT / ASSIGN_AVOID
    current_strike: Optional[float]
    new_strike: Optional[float]
    new_dte: Optional[int]
    reason: str
    urgency: str = "normal"
    signal_type: str = "ROLL"


@dataclass
class PortfolioSnapshot:
    """Aggregate view of the portfolio at a point in time."""

    as_of: str                          # "YYYY-MM-DD"
    portfolio_value: float
    positions: list = field(default_factory=list)
    total_collateral: float = 0.0
    total_pnl: float = 0.0
    free_cash: float = 0.0
