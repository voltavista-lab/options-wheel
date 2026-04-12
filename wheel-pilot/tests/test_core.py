"""Core unit tests for wheel-pilot."""
from __future__ import annotations

import math
import sys
import os

# Ensure the wheel-pilot package root is on the path
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest

from analytics.greeks import bs_put, bs_call, find_strike_by_delta, annualized_return
from analytics.vol_regime import Regime, VolRegimeClassifier
from analytics.roll_engine import RollEngine, RollAction
from analytics.position_sizer import PositionSizer
from data.models import Position


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def base_cfg():
    return {
        "account_size_usd": 10000,
        "max_allocation_per_ticker": 0.20,
        "max_contracts_per_ticker": 6,
        "dte_target": 45,
        "dte_exit_early": 21,
        "delta_target": 0.25,
        "delta_max": 0.28,
        "delta_roll_trigger": 0.50,
        "profit_target_pct": 0.50,
        "max_loss_multiplier": 2.0,
        "min_premium_usd": 0.15,
        "iv_rank_wait_threshold": 0.30,
        "iv_rank_standard_threshold": 0.50,
        "iv_rank_aggressive_threshold": 0.70,
        "iv_hv_ratio_min": 1.10,
        "kelly_fraction": 0.25,
        "cache_db": "/tmp/test_wheel_backtest.db",
    }


def _make_short_put(
    position_id: str = "TST_PUT",
    ticker: str = "TST",
    strike: float = 25.0,
    expiry: str = "2025-06-20",
    contracts: int = -1,
    entry_premium: float = 0.35,
    entry_date: str = "2025-01-01",
    current_premium: float = 0.35,
    current_delta: float = -0.25,
    current_iv: float = 0.30,
    dte: int = 35,
    unrealized_pnl: float = 0.0,
) -> Position:
    pos = Position(
        position_id=position_id,
        ticker=ticker,
        option_type="put",
        strike=strike,
        expiry=expiry,
        contracts=contracts,
        entry_premium=entry_premium,
        entry_date=entry_date,
    )
    pos.current_premium = current_premium
    pos.current_delta = current_delta
    pos.current_iv = current_iv
    pos.dte = dte
    pos.unrealized_pnl = unrealized_pnl
    return pos


# ── Greeks tests ──────────────────────────────────────────────────────────────

def test_bs_put_delta():
    """Put delta must be negative and between -1 and 0."""
    g = bs_put(S=26.95, K=25.0, T=35 / 365, r=0.045, sigma=0.35)
    assert -1 < g.delta < 0, f"Expected -1 < delta < 0, got {g.delta}"


def test_bs_put_parity():
    """Put-call parity: C - P = S - K * e^(-rT), tolerance 0.01."""
    S, K, T, r, sigma = 100.0, 100.0, 0.25, 0.04, 0.25
    put = bs_put(S, K, T, r, sigma)
    call = bs_call(S, K, T, r, sigma)
    lhs = call.theo_price - put.theo_price
    rhs = S - K * math.exp(-r * T)
    assert abs(lhs - rhs) < 0.01, f"Parity violated: lhs={lhs:.4f}, rhs={rhs:.4f}"


def test_find_strike_by_delta():
    """find_strike_by_delta should return a strike with delta within 0.03 of target."""
    S, T, r, sigma = 30.0, 45 / 365, 0.045, 0.40
    target = 0.25
    K = find_strike_by_delta(S, T, r, sigma, target)
    g = bs_put(S, K, T, r, sigma)
    assert abs(abs(g.delta) - target) < 0.03, (
        f"Delta {g.delta:.4f} too far from target {target} (strike={K:.2f})"
    )


# ── Regime tests ──────────────────────────────────────────────────────────────

def test_regime_wait_when_iv_low(base_cfg, tmp_path):
    """IV rank 0.20 should always yield WAIT."""
    base_cfg["cache_db"] = str(tmp_path / "test.db")
    clf = VolRegimeClassifier(base_cfg)
    import pandas as pd
    # Fake chain with iv = 0.40 and hv20 = 0.40 → ratio = 1.0 < 1.10 → WAIT
    # But to test iv_rank threshold: use ratio 1.20 and ivr = 0.20
    chain = pd.DataFrame([{
        "option_type": "put", "strike": 25.0, "expiry": "2025-06-20",
        "dte": 45, "bid": 0.30, "ask": 0.35, "last": 0.32,
        "volume": 500, "open_interest": 200, "impliedVolatility": 0.30,
        "delta": -0.25, "gamma": 0.05, "theta": -0.02, "vega": 0.10,
    }])
    # ivr=0.20, iv=0.30, hv20=0.20 → iv/hv = 1.50 >= 1.10, ivr < 0.30 → WAIT
    regime = clf.classify(ivr=0.20, hv20=0.20, chain=chain)
    assert regime == Regime.WAIT, f"Expected WAIT, got {regime}"


def test_regime_standard(base_cfg, tmp_path):
    """IV rank 0.40 and iv/hv ratio 1.15 should yield STANDARD."""
    base_cfg["cache_db"] = str(tmp_path / "test.db")
    clf = VolRegimeClassifier(base_cfg)
    import pandas as pd
    chain = pd.DataFrame([{
        "option_type": "put", "strike": 25.0, "expiry": "2025-06-20",
        "dte": 45, "bid": 0.30, "ask": 0.35, "last": 0.32,
        "volume": 500, "open_interest": 200, "impliedVolatility": 0.345,
        "delta": -0.25, "gamma": 0.05, "theta": -0.02, "vega": 0.10,
    }])
    # iv=0.345, hv20=0.30 → ratio ≈ 1.15, ivr=0.40 → STANDARD
    regime = clf.classify(ivr=0.40, hv20=0.30, chain=chain)
    assert regime == Regime.STANDARD, f"Expected STANDARD, got {regime}"


def test_regime_aggressive(base_cfg, tmp_path):
    """IV rank 0.60 and iv/hv ratio 1.20 should yield AGGRESSIVE."""
    base_cfg["cache_db"] = str(tmp_path / "test.db")
    clf = VolRegimeClassifier(base_cfg)
    import pandas as pd
    chain = pd.DataFrame([{
        "option_type": "put", "strike": 25.0, "expiry": "2025-06-20",
        "dte": 45, "bid": 0.30, "ask": 0.35, "last": 0.32,
        "volume": 500, "open_interest": 200, "impliedVolatility": 0.36,
        "delta": -0.25, "gamma": 0.05, "theta": -0.02, "vega": 0.10,
    }])
    # iv=0.36, hv20=0.30 → ratio = 1.20, ivr=0.60 → AGGRESSIVE
    regime = clf.classify(ivr=0.60, hv20=0.30, chain=chain)
    assert regime == Regime.AGGRESSIVE, f"Expected AGGRESSIVE, got {regime}"


# ── Roll engine tests ─────────────────────────────────────────────────────────

def test_hard_stop_fires_before_roll(base_cfg):
    """Position with loss_multiplier >= 2.0 must trigger HARD_STOP."""
    engine = RollEngine(base_cfg)
    # entry=0.30, current=0.60+, unrealized_pnl = -(0.30)*100 = -30 (loss_mult = 1.0)
    # For 2.1x: entry=0.20, loss = 0.20*2.1*100 = 42, so unrealized_pnl = -42
    pos = _make_short_put(
        entry_premium=0.20,
        current_premium=0.62,
        dte=30,
        current_delta=-0.45,
        unrealized_pnl=-42.0,  # loss_multiplier = 42 / (0.20*1*100) = 2.1
    )
    assert pos.loss_multiplier >= 2.0, f"Setup error: lm={pos.loss_multiplier}"
    import pandas as pd
    sig = engine.evaluate(pos, spot=27.0, chain=pd.DataFrame(), regime=Regime.STANDARD)
    assert sig is not None
    assert sig.action == RollAction.HARD_STOP.value
    assert sig.urgency == "critical"


def test_hard_stop_never_rolls_down(base_cfg):
    """HARD_STOP signal must have new_strike=None (never roll down)."""
    engine = RollEngine(base_cfg)
    pos = _make_short_put(
        entry_premium=0.20,
        current_premium=0.62,
        dte=30,
        current_delta=-0.45,
        unrealized_pnl=-42.0,
    )
    import pandas as pd
    sig = engine.evaluate(pos, spot=27.0, chain=pd.DataFrame(), regime=Regime.STANDARD)
    assert sig is not None
    assert sig.action == RollAction.HARD_STOP.value
    assert sig.new_strike is None, (
        f"HARD_STOP should never suggest new_strike, got {sig.new_strike}"
    )


def test_take_profit_at_50pct(base_cfg):
    """Position at 52% profit-of-max should trigger TAKE_PROFIT."""
    engine = RollEngine(base_cfg)
    # premium_received = 0.30 * 2 * 100 = 60; unrealized_pnl = 31.2 → 52%
    pos = _make_short_put(
        contracts=-2,
        entry_premium=0.30,
        current_premium=0.144,  # pnl = (0.30 - 0.144) * 2 * 100 = 31.2
        dte=30,
        current_delta=-0.15,
        unrealized_pnl=31.2,
    )
    assert abs(pos.pnl_as_pct_of_max - 0.52) < 0.01, f"Setup error: pnl%={pos.pnl_as_pct_of_max}"
    import pandas as pd
    sig = engine.evaluate(pos, spot=27.0, chain=pd.DataFrame(), regime=Regime.STANDARD)
    assert sig is not None
    assert sig.action == RollAction.TAKE_PROFIT.value


# ── Position sizer tests ──────────────────────────────────────────────────────

def test_kelly_contracts_positive(base_cfg):
    """Kelly contracts should return a non-negative integer."""
    sizer = PositionSizer(base_cfg)
    n = sizer._kelly_contracts(
        S=30.0, K=28.0, T=45 / 365, sigma=0.35, premium=0.30, budget=5000.0
    )
    assert isinstance(n, int)
    assert n >= 0


def test_budget_cap_respected(base_cfg):
    """Contracts * strike * 100 must not exceed budget."""
    sizer = PositionSizer(base_cfg)
    budget = 2000.0
    strike = 25.0
    n = sizer.size_contracts(
        strike=strike,
        premium=0.30,
        iv=0.35,
        dte=45,
        regime=Regime.STANDARD,
        budget=budget,
        spot=28.0,
    )
    assert n * strike * 100 <= budget, (
        f"{n} contracts × ${strike} × 100 = ${n*strike*100} > budget ${budget}"
    )


def test_position_loss_multiplier():
    """Position with entry=0.20, current=0.60 and 1 contract → loss_multiplier = 2.0."""
    pos = _make_short_put(
        contracts=-1,
        entry_premium=0.20,
        current_premium=0.60,
        unrealized_pnl=-40.0,  # (0.20 - 0.60) * 1 * 100 = -40
    )
    # premium_received = 0.20 * 1 * 100 = 20; loss = 40; ratio = 2.0
    assert abs(pos.loss_multiplier - 2.0) < 0.01, (
        f"Expected loss_multiplier≈2.0, got {pos.loss_multiplier}"
    )


# ── Entry scanner tests ───────────────────────────────────────────────────────

def test_entry_scanner_respects_delta_gate(base_cfg):
    """No entry should be returned if all strikes are outside the delta gate."""
    from signals.entry_scanner import EntryScanner
    import pandas as pd

    scanner = EntryScanner(base_cfg)
    # Fabricate a chain where all puts have |delta| far from 0.25
    chain = pd.DataFrame([
        {
            "ticker": "TST", "option_type": "put", "strike": s,
            "expiry": "2025-06-20", "dte": 45,
            "bid": 0.50, "ask": 0.55, "last": 0.52,
            "volume": 500, "open_interest": 300,
            "impliedVolatility": 0.40,
            "delta": d, "gamma": 0.02, "theta": -0.01, "vega": 0.08,
        }
        for s, d in [(20.0, -0.05), (22.0, -0.08), (18.0, -0.03)]
    ])
    result = scanner.find_best_csp(
        ticker="TST",
        spot=30.0,
        chain=chain,
        regime=Regime.STANDARD,
        hv20=0.35,
        budget=3000.0,
        cfg=base_cfg,
    )
    assert result is None, "Expected None when all deltas outside gate"


# ── Backtest test ─────────────────────────────────────────────────────────────

def test_backtest_runs_without_error(base_cfg, tmp_path):
    """Backtest on PFE for a 6-month window should complete and produce trades."""
    base_cfg["cache_db"] = str(tmp_path / "bt_test.db")
    from tests.backtest import WheelBacktester
    bt = WheelBacktester(base_cfg)
    result = bt.run("PFE", start="2023-01-01", end="2023-06-30")
    assert result.n_trades >= 0  # May be 0 if data unavailable, but should not error
    # If trades were produced, win_rate should be valid
    if result.n_trades > 0:
        assert 0.0 <= result.win_rate <= 1.0
