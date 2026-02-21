"""Hyperparameter optimizer for the options wheel strategy.

Searches over strategy parameter combinations using the backtest engine
to find optimal settings for a given ticker and date range.

Supports:
- Grid search (exhaustive over discrete parameter grid)
- Random search (sampled from continuous ranges)
- Multiple objective functions (sharpe, pnl, win_rate, composite)
"""

import itertools
import random
from copy import deepcopy

from config import STRATEGY
from simulator.backtest import simulate_wheel


# --- Search space definitions ---

DEFAULT_SEARCH_SPACE = {
    "target_dte": {"type": "choice", "values": [30, 35, 40, 45, 50, 55, 60]},
    "profit_target_pct": {"type": "choice", "values": [25, 30, 40, 50, 60, 75]},
    "max_loss_close_pct": {"type": "choice", "values": [20, 30, 40, 50, 75, 100]},
    "delta_target_put": {"type": "choice", "values": [-0.15, -0.20, -0.25, -0.30, -0.35, -0.40]},
    "delta_target_call": {"type": "choice", "values": [0.15, 0.20, 0.25, 0.30, 0.35, 0.40]},
}

RANDOM_SEARCH_RANGES = {
    "target_dte": {"type": "int", "low": 20, "high": 75},
    "profit_target_pct": {"type": "int", "low": 15, "high": 90},
    "max_loss_close_pct": {"type": "int", "low": 15, "high": 150},
    "delta_target_put": {"type": "float", "low": -0.45, "high": -0.10},
    "delta_target_call": {"type": "float", "low": 0.10, "high": 0.45},
}


# --- Objective functions ---

def _objective_sharpe(results: dict) -> float:
    """Maximize Sharpe ratio."""
    return results.get("sharpe_ratio", 0.0)


def _objective_pnl(results: dict) -> float:
    """Maximize total P&L."""
    return results.get("total_pnl", 0.0)


def _objective_win_rate(results: dict) -> float:
    """Maximize win rate."""
    return results.get("win_rate", 0.0)


def _objective_composite(results: dict) -> float:
    """Composite score balancing Sharpe, P&L, and drawdown.

    Score = sharpe_ratio * 30 + strategy_return * 2 - max_drawdown * 0.1 + win_rate * 0.5
    """
    sharpe = results.get("sharpe_ratio", 0.0)
    strat_ret = results.get("strategy_return", 0.0)
    drawdown = results.get("max_drawdown", 0.0)
    win_rate = results.get("win_rate", 0.0)
    return sharpe * 30 + strat_ret * 2 - drawdown * 0.1 + win_rate * 0.5


OBJECTIVES = {
    "sharpe": _objective_sharpe,
    "pnl": _objective_pnl,
    "win_rate": _objective_win_rate,
    "composite": _objective_composite,
}


# --- Parameter generation ---

def _build_param_set(base_params: dict, overrides: dict) -> dict:
    """Merge overrides into a copy of base parameters."""
    params = deepcopy(base_params)
    for key, value in overrides.items():
        params[key] = value
    # Keep delta ranges consistent with targets
    if "delta_target_put" in overrides:
        dt = overrides["delta_target_put"]
        params["delta_range_put"] = (round(dt + 0.10, 2), round(dt - 0.10, 2))
    if "delta_target_call" in overrides:
        dt = overrides["delta_target_call"]
        params["delta_range_call"] = (round(dt - 0.10, 2), round(dt + 0.10, 2))
    # Keep dte_range consistent with target_dte
    if "target_dte" in overrides:
        dte = overrides["target_dte"]
        params["dte_range"] = (max(dte - 15, 7), dte + 15)
    return params


def generate_grid_combos(search_space: dict | None = None) -> list[dict]:
    """Generate all parameter combinations for grid search.

    Args:
        search_space: Dict mapping param names to {"type": "choice", "values": [...]}.
                      Defaults to DEFAULT_SEARCH_SPACE.

    Returns:
        List of dicts, each mapping param names to a specific value.
    """
    space = search_space or DEFAULT_SEARCH_SPACE
    keys = sorted(space.keys())
    value_lists = [space[k]["values"] for k in keys]
    combos = []
    for combo_values in itertools.product(*value_lists):
        combos.append(dict(zip(keys, combo_values)))
    return combos


def generate_random_combos(n_samples: int, search_ranges: dict | None = None,
                           seed: int | None = None) -> list[dict]:
    """Generate random parameter combinations.

    Args:
        n_samples: Number of random combinations to generate.
        search_ranges: Dict mapping param names to {"type": "int"|"float", "low": ..., "high": ...}.
                       Defaults to RANDOM_SEARCH_RANGES.
        seed: Random seed for reproducibility.

    Returns:
        List of dicts, each mapping param names to a sampled value.
    """
    ranges = search_ranges or RANDOM_SEARCH_RANGES
    rng = random.Random(seed)
    combos = []
    for _ in range(n_samples):
        sample = {}
        for key, spec in ranges.items():
            if spec["type"] == "int":
                sample[key] = rng.randint(spec["low"], spec["high"])
            elif spec["type"] == "float":
                sample[key] = round(rng.uniform(spec["low"], spec["high"]), 2)
        combos.append(sample)
    return combos


# --- Core optimizer ---

def optimize(ticker: str, start_date: str, end_date: str,
             method: str = "grid", objective: str = "composite",
             n_samples: int = 50, search_space: dict | None = None,
             base_params: dict | None = None,
             seed: int | None = None) -> dict:
    """Run hyperparameter optimization over the backtest engine.

    Args:
        ticker: Stock ticker to backtest.
        start_date: Backtest start date (YYYY-MM-DD).
        end_date: Backtest end date (YYYY-MM-DD).
        method: "grid" for exhaustive grid search, "random" for random sampling.
        objective: Objective function name: "sharpe", "pnl", "win_rate", or "composite".
        n_samples: Number of random samples (only used for method="random").
        search_space: Custom search space (overrides defaults).
        base_params: Base strategy parameters to merge into. Defaults to config.STRATEGY.
        seed: Random seed for reproducibility (random search only).

    Returns:
        Dict with:
            - best_params: The optimal parameter set.
            - best_score: The best objective score achieved.
            - best_results: Full backtest results for the best params.
            - all_trials: List of (params, score, summary) for every trial.
            - method: Search method used.
            - objective: Objective function used.
            - total_trials: Number of trials evaluated.
    """
    base = base_params if base_params is not None else deepcopy(STRATEGY)
    obj_fn = OBJECTIVES.get(objective)
    if obj_fn is None:
        raise ValueError(f"Unknown objective '{objective}'. Choose from: {list(OBJECTIVES.keys())}")

    # Generate parameter combinations
    if method == "grid":
        combos = generate_grid_combos(search_space)
    elif method == "random":
        combos = generate_random_combos(n_samples, search_space, seed=seed)
    else:
        raise ValueError(f"Unknown method '{method}'. Choose 'grid' or 'random'.")

    best_score = float("-inf")
    best_params = None
    best_results = None
    all_trials = []

    for i, overrides in enumerate(combos):
        params = _build_param_set(base, overrides)
        try:
            results = simulate_wheel(ticker, start_date, end_date, params)
        except Exception:
            continue

        if results["total_trades"] == 0:
            continue

        score = obj_fn(results)
        summary = {
            "total_pnl": results["total_pnl"],
            "sharpe_ratio": results["sharpe_ratio"],
            "win_rate": results["win_rate"],
            "max_drawdown": results["max_drawdown"],
            "total_trades": results["total_trades"],
            "strategy_return": results["strategy_return"],
        }
        all_trials.append((overrides, score, summary))

        if score > best_score:
            best_score = score
            best_params = overrides
            best_results = results

    return {
        "best_params": best_params,
        "best_score": round(best_score, 4) if best_params else None,
        "best_results": best_results,
        "all_trials": all_trials,
        "method": method,
        "objective": objective,
        "total_trials": len(all_trials),
    }


def format_optimization_report(opt_result: dict) -> str:
    """Format optimization results into a readable report.

    Args:
        opt_result: Dict returned by optimize().

    Returns:
        Formatted report string.
    """
    lines = []
    lines.append("")
    lines.append("=" * 60)
    lines.append("  HYPERPARAMETER OPTIMIZATION REPORT")
    lines.append("=" * 60)

    if opt_result["best_params"] is None:
        lines.append("  No valid trials found. Check ticker/date range.")
        return "\n".join(lines)

    lines.append(f"  Method:     {opt_result['method']}")
    lines.append(f"  Objective:  {opt_result['objective']}")
    lines.append(f"  Trials:     {opt_result['total_trials']}")
    lines.append(f"  Best score: {opt_result['best_score']}")
    lines.append("")
    lines.append("  OPTIMAL PARAMETERS")
    lines.append("  " + "-" * 40)
    for key, value in sorted(opt_result["best_params"].items()):
        lines.append(f"  {key:<25s}  {value}")

    br = opt_result["best_results"]
    if br:
        lines.append("")
        lines.append("  BEST TRIAL PERFORMANCE")
        lines.append("  " + "-" * 40)
        lines.append(f"  Total trades:      {br['total_trades']}")
        lines.append(f"  Win rate:          {br['win_rate']}%")
        lines.append(f"  Total P&L:         ${br['total_pnl']:,.2f}")
        lines.append(f"  Sharpe ratio:      {br['sharpe_ratio']:.2f}")
        lines.append(f"  Max drawdown:      ${br['max_drawdown']:,.2f}")
        lines.append(f"  Strategy return:   {br['strategy_return']:.2f}%")
        lines.append(f"  Buy & hold return: {br['buy_hold_return']:.2f}%")

    # Top 5 trials
    trials = opt_result["all_trials"]
    if len(trials) > 1:
        sorted_trials = sorted(trials, key=lambda t: t[1], reverse=True)
        top_n = min(5, len(sorted_trials))
        lines.append("")
        lines.append(f"  TOP {top_n} PARAMETER SETS")
        lines.append("  " + "-" * 40)
        for rank, (params, score, summary) in enumerate(sorted_trials[:top_n], 1):
            lines.append(f"  #{rank}  score={score:.2f}  "
                         f"PnL=${summary['total_pnl']:,.0f}  "
                         f"Sharpe={summary['sharpe_ratio']:.2f}  "
                         f"WR={summary['win_rate']:.0f}%  "
                         f"DD=${summary['max_drawdown']:,.0f}")
            param_str = "  " + "  ".join(f"{k}={v}" for k, v in sorted(params.items()))
            lines.append(param_str)

    lines.append("")
    lines.append("  NOTE: Optimization uses estimated premiums from")
    lines.append("  historical volatility. Real results will differ.")
    lines.append("  Beware of overfitting to historical data.")
    lines.append("=" * 60)
    lines.append("")

    return "\n".join(lines)
