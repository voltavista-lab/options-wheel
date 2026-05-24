"""Historical backtester for the options wheel strategy."""
from __future__ import annotations

import csv
import math
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import List, Optional

import numpy as np
import pandas as pd
import yfinance as yf

from analytics.greeks import bs_put, find_strike_by_delta, annualized_return
from analytics.vol_regime import VolRegimeClassifier, Regime


@dataclass
class Trade:
    ticker: str
    open_date: str
    close_date: str
    strike: float
    dte_at_open: int
    premium_open: float
    premium_close: float
    contracts: int
    iv_at_open: float
    regime: str
    outcome: str   # "profit_target" | "hard_stop" | "expiry"
    pnl: float     # per-contract USD


@dataclass
class BacktestResult:
    ticker: str
    start: str
    end: str
    n_trades: int = 0
    win_rate: float = 0.0
    avg_win: float = 0.0
    avg_loss: float = 0.0
    profit_factor: float = 0.0
    max_drawdown: float = 0.0
    sharpe: float = 0.0
    annualized_return: float = 0.0
    trades: List[Trade] = field(default_factory=list)


def _garch_vol(returns: np.ndarray, omega: float = 1e-6, alpha: float = 0.10, beta: float = 0.85) -> np.ndarray:
    """Compute GARCH(1,1) conditional variance series."""
    n = len(returns)
    h = np.full(n, returns.var())
    for t in range(1, n):
        h[t] = omega + alpha * returns[t - 1] ** 2 + beta * h[t - 1]
    return h


def _rolling_iv_rank(iv_series: pd.Series, lookback: int = 252) -> pd.Series:
    """Compute rolling IV rank (0–1) for each date."""
    ranks = pd.Series(index=iv_series.index, dtype=float)
    for i in range(len(iv_series)):
        if i < lookback:
            ranks.iloc[i] = 0.40  # default when not enough history
            continue
        window = iv_series.iloc[i - lookback:i]  # INSIDE the loop
        lo, hi = window.min(), window.max()
        if hi == lo:
            ranks.iloc[i] = 0.50
        else:
            ranks.iloc[i] = (iv_series.iloc[i] - lo) / (hi - lo)
    return ranks


class WheelBacktester:
    """Backtests the wheel strategy on a single ticker using historical prices."""

    def __init__(self, cfg: dict):
        self.cfg = cfg

    def run(self, ticker: str, start: str, end: str) -> BacktestResult:
        """Run backtest for ticker between start and end dates.

        Returns:
            BacktestResult with statistics and individual trades.
        """
        result = BacktestResult(ticker=ticker, start=start, end=end)

        # Fetch historical prices (extend lookback for vol calculation)
        start_dt = datetime.strptime(start, "%Y-%m-%d") - timedelta(days=400)
        hist = yf.download(
            ticker,
            start=start_dt.strftime("%Y-%m-%d"),
            end=end,
            progress=False,
            auto_adjust=True,
        )
        if hist.empty:
            return result

        prices = hist["Close"].squeeze().dropna()
        if len(prices) < 252:
            return result

        log_returns = np.log(prices / prices.shift(1)).dropna().values

        # GARCH(1,1) for IV proxy
        h_series = _garch_vol(log_returns)
        ann_vol = np.sqrt(h_series * 252)

        # Align with price index (returns has one fewer row)
        vol_index = prices.index[1:]
        ann_vol_series = pd.Series(ann_vol, index=vol_index)
        iv_rank_series = _rolling_iv_rank(ann_vol_series)

        # Backtest window
        backtest_start = pd.Timestamp(start)
        backtest_end = pd.Timestamp(end)
        trade_dates = [d for d in ann_vol_series.index if backtest_start <= d <= backtest_end]

        cfg = self.cfg
        min_premium = cfg.get("min_premium_usd", 0.15)
        profit_target = cfg.get("profit_target_pct", 0.50)
        max_loss_mult = cfg.get("max_loss_multiplier", 2.0)
        dte_target = cfg.get("dte_target", 45)
        delta_target = cfg.get("delta_target", 0.25)
        commission = cfg.get("backtest", {}).get("commission_per_contract", 1.00)

        trades: List[Trade] = []
        in_trade = False
        current_trade: Optional[dict] = None
        days_held = 0
        r = 0.045

        for i, trade_date in enumerate(trade_dates):
            spot = float(prices.loc[trade_date])
            iv = float(ann_vol_series.loc[trade_date]) if trade_date in ann_vol_series.index else 0.30
            ivr = float(iv_rank_series.loc[trade_date]) if trade_date in iv_rank_series.index else 0.40

            # Simple IV/HV ratio for regime (use same iv for both as proxy)
            hv20 = iv  # GARCH-based HV ≈ IV proxy
            iv_hv_ratio = 1.15  # proxy: assume ratio passes for backtesting purposes

            wait_thresh = cfg.get("iv_rank_wait_threshold", 0.30)
            std_thresh = cfg.get("iv_rank_standard_threshold", 0.50)
            agg_thresh = cfg.get("iv_rank_aggressive_threshold", 0.70)

            if ivr < wait_thresh:
                regime = Regime.WAIT
            elif ivr < std_thresh:
                regime = Regime.STANDARD
            elif ivr < agg_thresh:
                regime = Regime.AGGRESSIVE
            else:
                regime = Regime.SELL_VOL

            # Manage open trade
            if in_trade and current_trade:
                days_held += 1
                T_remaining = max((current_trade["dte_at_open"] - days_held) / 365.0, 1 / 365.0)
                try:
                    current_g = bs_put(spot, current_trade["strike"], T_remaining, r, iv)
                    current_prem = current_g.theo_price
                except Exception:
                    current_prem = current_trade["premium_open"]

                premium_open = current_trade["premium_open"]
                pnl_pct = (premium_open - current_prem) / premium_open if premium_open > 0 else 0

                # Check exit conditions
                loss_mult = current_prem / premium_open if premium_open > 0 else 0

                if pnl_pct >= profit_target:
                    outcome = "profit_target"
                    close_prem = current_prem
                elif loss_mult >= max_loss_mult:
                    outcome = "hard_stop"
                    close_prem = current_prem
                elif days_held >= current_trade["dte_at_open"]:
                    outcome = "expiry"
                    close_prem = max(current_trade["strike"] - spot, 0.0)
                else:
                    continue

                pnl = (premium_open - close_prem) * 100 - commission
                t = Trade(
                    ticker=ticker,
                    open_date=current_trade["open_date"],
                    close_date=trade_date.strftime("%Y-%m-%d"),
                    strike=current_trade["strike"],
                    dte_at_open=current_trade["dte_at_open"],
                    premium_open=premium_open,
                    premium_close=close_prem,
                    contracts=1,
                    iv_at_open=current_trade["iv"],
                    regime=current_trade["regime"],
                    outcome=outcome,
                    pnl=pnl,
                )
                trades.append(t)
                in_trade = False
                current_trade = None
                days_held = 0
                continue

            # Open new trade
            if in_trade or regime == Regime.WAIT:
                continue

            T = dte_target / 365.0
            try:
                strike = find_strike_by_delta(spot, T, r, iv, delta_target)
                strike = round(strike / 0.50) * 0.50  # round to nearest $0.50
                g = bs_put(spot, strike, T, r, iv)
                theo_prem = g.theo_price
            except Exception:
                continue

            if theo_prem < min_premium:
                continue

            in_trade = True
            current_trade = {
                "open_date": trade_date.strftime("%Y-%m-%d"),
                "strike": strike,
                "dte_at_open": dte_target,
                "premium_open": theo_prem,
                "iv": iv,
                "regime": regime.value,
            }
            days_held = 0

        # Compute statistics
        result.n_trades = len(trades)
        if not trades:
            return result

        result.trades = trades
        pnls = [t.pnl for t in trades]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p <= 0]

        result.win_rate = len(wins) / len(pnls)
        result.avg_win = float(np.mean(wins)) if wins else 0.0
        result.avg_loss = float(np.mean(losses)) if losses else 0.0

        total_win = sum(wins)
        total_loss = abs(sum(losses))
        result.profit_factor = total_win / total_loss if total_loss > 0 else float("inf")

        # Cumulative P&L for drawdown / Sharpe
        cum_pnl = np.cumsum(pnls)
        running_max = np.maximum.accumulate(cum_pnl)
        drawdowns = cum_pnl - running_max
        result.max_drawdown = float(abs(drawdowns.min())) if len(drawdowns) > 0 else 0.0

        if len(pnls) > 1:
            pnl_std = float(np.std(pnls))
            result.sharpe = (float(np.mean(pnls)) / pnl_std * math.sqrt(252 / dte_target)) if pnl_std > 0 else 0.0

        # Annualised return (approximate)
        total_pnl = sum(pnls)
        start_dt2 = datetime.strptime(start, "%Y-%m-%d")
        end_dt2 = datetime.strptime(end, "%Y-%m-%d")
        years = max((end_dt2 - start_dt2).days / 365.0, 0.1)
        portfolio_value = self.cfg.get("account_size_usd", 10000)
        result.annualized_return = (total_pnl / portfolio_value) / years

        # Save trades to CSV
        self._save_trades(ticker, trades)
        return result

    def _save_trades(self, ticker: str, trades: List[Trade]) -> None:
        report_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "reports")
        os.makedirs(report_dir, exist_ok=True)
        out_path = os.path.join(report_dir, f"backtest_{ticker}.csv")
        fieldnames = [
            "ticker", "open_date", "close_date", "strike", "dte_at_open",
            "premium_open", "premium_close", "contracts", "iv_at_open",
            "regime", "outcome", "pnl",
        ]
        with open(out_path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for t in trades:
                writer.writerow(t.__dict__)


def run_backtest(cfg: dict) -> None:
    """CLI entry point – runs backtest on all watchlist tickers."""
    bt_cfg = cfg.get("backtest", {})
    start = bt_cfg.get("start_date", "2022-01-01")
    end = bt_cfg.get("end_date", "2024-12-31")
    tickers = cfg.get("watchlist", ["PFE"])

    for ticker in tickers:
        print(f"\nRunning backtest: {ticker} ({start} → {end})")
        backtester = WheelBacktester(cfg)
        result = backtester.run(ticker, start, end)
        print(f"  Trades: {result.n_trades}")
        print(f"  Win rate: {result.win_rate:.1%}")
        print(f"  Profit factor: {result.profit_factor:.2f}")
        print(f"  Ann. return: {result.annualized_return:.1%}")
        print(f"  Max drawdown: ${result.max_drawdown:,.0f}")
        print(f"  Sharpe: {result.sharpe:.2f}")
