"""Tests for the hyperparameter optimizer module."""

import sys
import os
from unittest.mock import patch, MagicMock

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from simulator.optimizer import (
    _build_param_set,
    generate_grid_combos,
    generate_random_combos,
    optimize,
    format_optimization_report,
    _objective_sharpe,
    _objective_pnl,
    _objective_win_rate,
    _objective_composite,
    DEFAULT_SEARCH_SPACE,
    RANDOM_SEARCH_RANGES,
)


# --- Tests for objective functions ---

def test_objective_sharpe():
    assert _objective_sharpe({"sharpe_ratio": 1.5}) == 1.5
    assert _objective_sharpe({}) == 0.0


def test_objective_pnl():
    assert _objective_pnl({"total_pnl": 250.0}) == 250.0
    assert _objective_pnl({}) == 0.0


def test_objective_win_rate():
    assert _objective_win_rate({"win_rate": 65.0}) == 65.0
    assert _objective_win_rate({}) == 0.0


def test_objective_composite():
    results = {
        "sharpe_ratio": 1.0,
        "strategy_return": 10.0,
        "max_drawdown": 50.0,
        "win_rate": 60.0,
    }
    score = _objective_composite(results)
    # 1.0*30 + 10.0*2 - 50.0*0.1 + 60.0*0.5 = 30 + 20 - 5 + 30 = 75
    assert score == 75.0


def test_objective_composite_empty():
    assert _objective_composite({}) == 0.0


# --- Tests for parameter building ---

def test_build_param_set_basic():
    base = {"target_dte": 45, "profit_target_pct": 50, "delta_target_put": -0.30,
            "delta_range_put": (-0.20, -0.40), "delta_target_call": 0.30,
            "delta_range_call": (0.20, 0.40), "dte_range": (30, 60)}
    overrides = {"target_dte": 30}
    result = _build_param_set(base, overrides)
    assert result["target_dte"] == 30
    assert result["dte_range"] == (15, 45)  # 30-15, 30+15
    assert result["profit_target_pct"] == 50  # unchanged


def test_build_param_set_delta_put():
    base = {"delta_target_put": -0.30, "delta_range_put": (-0.20, -0.40),
            "delta_target_call": 0.30, "delta_range_call": (0.20, 0.40),
            "target_dte": 45, "dte_range": (30, 60)}
    overrides = {"delta_target_put": -0.20}
    result = _build_param_set(base, overrides)
    assert result["delta_target_put"] == -0.20
    assert result["delta_range_put"] == (-0.10, -0.30)


def test_build_param_set_delta_call():
    base = {"delta_target_put": -0.30, "delta_range_put": (-0.20, -0.40),
            "delta_target_call": 0.30, "delta_range_call": (0.20, 0.40),
            "target_dte": 45, "dte_range": (30, 60)}
    overrides = {"delta_target_call": 0.40}
    result = _build_param_set(base, overrides)
    assert result["delta_target_call"] == 0.40
    assert result["delta_range_call"] == (0.30, 0.50)


def test_build_param_set_does_not_mutate_base():
    base = {"target_dte": 45, "dte_range": (30, 60), "delta_target_put": -0.30,
            "delta_range_put": (-0.20, -0.40), "delta_target_call": 0.30,
            "delta_range_call": (0.20, 0.40)}
    overrides = {"target_dte": 60}
    _build_param_set(base, overrides)
    assert base["target_dte"] == 45  # unchanged


# --- Tests for combo generation ---

def test_generate_grid_combos_small():
    space = {
        "target_dte": {"type": "choice", "values": [30, 45]},
        "profit_target_pct": {"type": "choice", "values": [50, 75]},
    }
    combos = generate_grid_combos(space)
    assert len(combos) == 4  # 2 x 2
    # Check all combos are unique dicts
    combo_tuples = [tuple(sorted(c.items())) for c in combos]
    assert len(set(combo_tuples)) == 4


def test_generate_grid_combos_default():
    combos = generate_grid_combos()
    # Product of all default choice lists: 7 * 6 * 6 * 6 * 6 = 9072
    expected = 1
    for spec in DEFAULT_SEARCH_SPACE.values():
        expected *= len(spec["values"])
    assert len(combos) == expected


def test_generate_random_combos_count():
    combos = generate_random_combos(20, seed=42)
    assert len(combos) == 20


def test_generate_random_combos_reproducible():
    combos_a = generate_random_combos(10, seed=123)
    combos_b = generate_random_combos(10, seed=123)
    assert combos_a == combos_b


def test_generate_random_combos_in_range():
    combos = generate_random_combos(100, seed=42)
    for c in combos:
        for key, spec in RANDOM_SEARCH_RANGES.items():
            assert spec["low"] <= c[key] <= spec["high"], f"{key}={c[key]} out of range"


# --- Tests for optimize function ---

def _make_mock_simulate(results_list):
    """Create a mock simulate_wheel that returns results in sequence."""
    call_count = [0]
    def mock_fn(ticker, start, end, params):
        idx = min(call_count[0], len(results_list) - 1)
        call_count[0] += 1
        return results_list[idx]
    return mock_fn


@patch("simulator.optimizer.simulate_wheel")
def test_optimize_grid_basic(mock_sim):
    """Test grid optimization with a tiny search space."""
    mock_sim.return_value = {
        "total_trades": 5, "total_pnl": 100.0, "sharpe_ratio": 1.0,
        "win_rate": 60.0, "max_drawdown": 30.0, "strategy_return": 5.0,
        "buy_hold_return": 8.0, "assignments": 1, "trades": [],
        "total_premium_collected": 200.0, "avg_pnl": 20.0, "monthly_pnl": {},
    }

    small_space = {
        "target_dte": {"type": "choice", "values": [30, 45]},
        "profit_target_pct": {"type": "choice", "values": [50]},
        "max_loss_close_pct": {"type": "choice", "values": [40]},
        "delta_target_put": {"type": "choice", "values": [-0.30]},
        "delta_target_call": {"type": "choice", "values": [0.30]},
    }

    result = optimize("TEST", "2023-01-01", "2023-12-31",
                       method="grid", objective="pnl", search_space=small_space)

    assert result["best_params"] is not None
    assert result["best_score"] == 100.0
    assert result["total_trials"] == 2
    assert result["method"] == "grid"
    assert result["objective"] == "pnl"


@patch("simulator.optimizer.simulate_wheel")
def test_optimize_random_basic(mock_sim):
    mock_sim.return_value = {
        "total_trades": 3, "total_pnl": 50.0, "sharpe_ratio": 0.5,
        "win_rate": 55.0, "max_drawdown": 20.0, "strategy_return": 3.0,
        "buy_hold_return": 4.0, "assignments": 0, "trades": [],
        "total_premium_collected": 100.0, "avg_pnl": 16.67, "monthly_pnl": {},
    }

    result = optimize("TEST", "2023-01-01", "2023-12-31",
                       method="random", objective="sharpe", n_samples=10, seed=42)

    assert result["best_params"] is not None
    assert result["total_trials"] == 10
    assert result["method"] == "random"


@patch("simulator.optimizer.simulate_wheel")
def test_optimize_no_trades(mock_sim):
    """When simulate returns zero trades, trial should be skipped."""
    mock_sim.return_value = {
        "total_trades": 0, "total_pnl": 0, "sharpe_ratio": 0,
        "win_rate": 0, "max_drawdown": 0, "strategy_return": 0,
        "buy_hold_return": 0, "assignments": 0, "trades": [],
        "total_premium_collected": 0, "avg_pnl": 0, "monthly_pnl": {},
    }

    small_space = {
        "target_dte": {"type": "choice", "values": [45]},
        "profit_target_pct": {"type": "choice", "values": [50]},
        "max_loss_close_pct": {"type": "choice", "values": [40]},
        "delta_target_put": {"type": "choice", "values": [-0.30]},
        "delta_target_call": {"type": "choice", "values": [0.30]},
    }

    result = optimize("TEST", "2023-01-01", "2023-12-31",
                       method="grid", search_space=small_space)

    assert result["best_params"] is None
    assert result["total_trials"] == 0


@patch("simulator.optimizer.simulate_wheel")
def test_optimize_picks_best(mock_sim):
    """Ensure optimizer correctly picks the trial with highest score."""
    call_count = [0]
    def varying_results(ticker, start, end, params):
        call_count[0] += 1
        pnl = 100.0 * call_count[0]  # increasing PnL
        return {
            "total_trades": 5, "total_pnl": pnl, "sharpe_ratio": 0.5,
            "win_rate": 50.0, "max_drawdown": 10.0, "strategy_return": pnl / 50,
            "buy_hold_return": 5.0, "assignments": 0, "trades": [],
            "total_premium_collected": pnl, "avg_pnl": pnl / 5, "monthly_pnl": {},
        }
    mock_sim.side_effect = varying_results

    small_space = {
        "target_dte": {"type": "choice", "values": [30, 45, 60]},
        "profit_target_pct": {"type": "choice", "values": [50]},
        "max_loss_close_pct": {"type": "choice", "values": [40]},
        "delta_target_put": {"type": "choice", "values": [-0.30]},
        "delta_target_call": {"type": "choice", "values": [0.30]},
    }

    result = optimize("TEST", "2023-01-01", "2023-12-31",
                       method="grid", objective="pnl", search_space=small_space)

    assert result["total_trials"] == 3
    # Last trial has highest PnL (300)
    assert result["best_score"] == 300.0


def test_optimize_invalid_objective():
    try:
        optimize("TEST", "2023-01-01", "2023-12-31", objective="invalid")
        assert False, "Should have raised ValueError"
    except ValueError as e:
        assert "invalid" in str(e)


def test_optimize_invalid_method():
    try:
        optimize("TEST", "2023-01-01", "2023-12-31", method="bayesian")
        assert False, "Should have raised ValueError"
    except ValueError as e:
        assert "bayesian" in str(e)


# --- Tests for report formatting ---

def test_format_report_with_results():
    opt_result = {
        "best_params": {"target_dte": 30, "profit_target_pct": 75},
        "best_score": 85.5,
        "best_results": {
            "total_trades": 10, "win_rate": 70.0, "total_pnl": 500.0,
            "sharpe_ratio": 1.2, "max_drawdown": 100.0,
            "strategy_return": 15.0, "buy_hold_return": 10.0,
        },
        "all_trials": [
            ({"target_dte": 30}, 85.5, {"total_pnl": 500, "sharpe_ratio": 1.2,
             "win_rate": 70, "max_drawdown": 100, "total_trades": 10, "strategy_return": 15}),
            ({"target_dte": 45}, 60.0, {"total_pnl": 300, "sharpe_ratio": 0.8,
             "win_rate": 55, "max_drawdown": 150, "total_trades": 8, "strategy_return": 10}),
        ],
        "method": "grid",
        "objective": "composite",
        "total_trials": 2,
    }
    report = format_optimization_report(opt_result)
    assert "OPTIMIZATION REPORT" in report
    assert "target_dte" in report
    assert "85.5" in report
    assert "grid" in report
    assert "TOP" in report


def test_format_report_no_results():
    opt_result = {
        "best_params": None,
        "best_score": None,
        "best_results": None,
        "all_trials": [],
        "method": "grid",
        "objective": "composite",
        "total_trials": 0,
    }
    report = format_optimization_report(opt_result)
    assert "No valid trials" in report
