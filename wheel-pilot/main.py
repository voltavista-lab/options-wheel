"""Daily orchestrator for wheel-pilot."""
from __future__ import annotations

import argparse
import os
import sys

# Ensure this package root is on the path
sys.path.insert(0, os.path.dirname(__file__))

from config import load_config
from data.fetcher import MarketDataFetcher
from analytics.vol_regime import VolRegimeClassifier
from analytics.position_sizer import PositionSizer
from analytics.roll_engine import RollEngine
from signals.entry_scanner import EntryScanner
from signals.exit_monitor import ExitMonitor
from reports.daily_report import DailyReport


def run_daily(cfg: dict, tickers=None):
    """Run the daily wheel analysis.

    Returns:
        (signals, regime_map)
    """
    fetcher = MarketDataFetcher(cfg)
    regime_clf = VolRegimeClassifier(cfg)
    sizer = PositionSizer(cfg)
    roll_engine = RollEngine(cfg)
    entry_scanner = EntryScanner(cfg)
    exit_monitor = ExitMonitor(cfg)

    watchlist = tickers or cfg["watchlist"]
    positions = fetcher.load_positions()
    positions = fetcher.refresh_positions(positions)
    portfolio_value = fetcher.get_portfolio_value()

    signals = []
    regime_map = {}

    for ticker in watchlist:
        print(f"  Processing {ticker}...")
        spot = fetcher.get_spot(ticker)
        if spot <= 0:
            print(f"    Could not get spot for {ticker}, skipping.")
            continue

        hist = fetcher.get_history(ticker)
        chain = fetcher.get_option_chain(ticker, dte_min=14, dte_max=60)
        if chain is None or chain.empty:
            print(f"    No option chain for {ticker}, skipping entry scan.")
            chain_for_regime = None
        else:
            chain_for_regime = chain

        # Compute vol regime even without chain (use empty DataFrame as fallback)
        import pandas as pd
        chain_safe = chain_for_regime if chain_for_regime is not None else pd.DataFrame()

        hv20 = regime_clf.realized_vol(hist, window=20)
        ivr = regime_clf.iv_rank(ticker, chain_safe)
        iv_pct = regime_clf.iv_percentile(ticker, chain_safe)
        regime = regime_clf.classify(ivr, hv20, chain_safe)

        regime_map[ticker] = {
            "regime": regime,
            "iv_rank": ivr,
            "iv_pct": iv_pct,
            "hv20": hv20,
            "spot": spot,
        }

        print(f"    Spot: ${spot:.2f} | Regime: {regime.value} | IV Rank: {ivr:.2f} | HV20: {hv20:.1%}")

        # Evaluate open positions
        open_pos = [p for p in positions if p.ticker == ticker and p.status == "open"]
        for pos in open_pos:
            sig = exit_monitor.evaluate(pos, spot, chain_safe, regime)
            if sig:
                signals.append(sig)

            roll_sig = roll_engine.evaluate(pos, spot, chain_safe, regime)
            if roll_sig:
                signals.append(roll_sig)

        # Look for new entries
        if chain_for_regime is not None and not chain_for_regime.empty and regime.allows_new_entry():
            budget = sizer.available_budget(ticker, positions, portfolio_value)
            if budget > 0:
                entry = entry_scanner.find_best_csp(
                    ticker, spot, chain_for_regime, regime, hv20, budget, cfg
                )
                if entry:
                    signals.append(entry)

    fetcher.save_positions(positions)
    report = DailyReport(cfg)
    report_path = report.build(signals, positions, regime_map, portfolio_value)
    print(f"\nReport saved to: {report_path}")
    return signals, regime_map


def main():
    parser = argparse.ArgumentParser(description="Wheel-Pilot: Regime-aware options wheel system")
    parser.add_argument("--ticker", nargs="+", metavar="TICKER", help="Override watchlist with specific tickers")
    parser.add_argument("--backtest", action="store_true", help="Run backtests on watchlist")
    parser.add_argument("--report-only", action="store_true", help="Generate report without new signal scan")
    parser.add_argument("--config", default=None, help="Path to config.yaml")
    args = parser.parse_args()

    cfg = load_config(args.config)

    if args.backtest:
        from tests.backtest import run_backtest
        run_backtest(cfg)
        return

    tickers = args.ticker or None

    if args.report_only:
        fetcher = MarketDataFetcher(cfg)
        positions = fetcher.load_positions()
        portfolio_value = fetcher.get_portfolio_value()
        report = DailyReport(cfg)
        report.build([], positions, {}, portfolio_value)
        return

    print("Starting wheel-pilot daily run...")
    signals, regime_map = run_daily(cfg, tickers)

    print(f"\nSignals generated: {len(signals)}")
    for sig in signals:
        action = getattr(sig, "action", getattr(sig, "signal_type", ""))
        urgency = getattr(sig, "urgency", "")
        print(f"  [{sig.ticker}] {action} ({urgency}): {getattr(sig, 'reason', '')[:80]}")


if __name__ == "__main__":
    main()
