# wheel-pilot

A regime-aware options wheel strategy system for registered accounts (TFSA/RRSP).

## Overview

wheel-pilot monitors your short put / covered call positions, classifies the current volatility regime, and generates daily signals for entries, exits, and rolls — all sized using fractional Kelly criterion.

## Quick Start

```bash
# Install dependencies
pip install -r requirements.txt

# Run the daily analysis (uses watchlist from config.yaml)
python main.py

# Run for specific tickers only
python main.py --ticker PFE NU

# Run backtests on the full watchlist
python main.py --backtest

# Start the dashboard
python dashboard/app.py   # → http://localhost:5050
```

## Project Structure

```
wheel-pilot/
├── main.py              # Daily orchestrator & CLI
├── config.py            # YAML config loader
├── config.yaml          # Strategy parameters
├── positions.csv        # Open positions ledger
├── data/
│   ├── models.py        # Domain dataclasses (Position, signals, etc.)
│   └── fetcher.py       # Market data via yfinance
├── analytics/
│   ├── greeks.py        # Pure BS Greeks (no external options lib)
│   ├── vol_regime.py    # IV rank → Regime classifier
│   ├── position_sizer.py # Kelly + regime-scaled sizing
│   └── roll_engine.py   # Roll/exit decision engine
├── signals/
│   ├── entry_scanner.py # CSP entry scoring
│   └── exit_monitor.py  # Exit trigger monitor
├── reports/
│   └── daily_report.py  # Markdown + JSON report builder
├── tests/
│   ├── backtest.py      # GARCH-based historical backtester
│   └── test_core.py     # Pytest test suite (14 tests)
└── dashboard/
    └── app.py           # Flask dashboard (port 5050)
```

## Volatility Regime Classification

| IV/HV Ratio | IV Rank | Regime | Description |
|-------------|---------|--------|-------------|
| < 1.10 | any | ⏸️ WAIT | Vol premium absent, no new entries |
| ≥ 1.10 | < 0.30 | ⏸️ WAIT | IV too low vs history |
| ≥ 1.10 | 0.30–0.50 | 🟢 STANDARD | Normal entry conditions |
| ≥ 1.10 | 0.50–0.70 | 🟡 AGGRESSIVE | Elevated IV, tighter sizing |
| ≥ 1.10 | > 0.70 | 🔴 SELL_VOL | Very high IV, max premium capture |

## Key Strategy Parameters (config.yaml)

| Parameter | Default | Description |
|-----------|---------|-------------|
| `delta_target` | 0.25 | Target put delta for new entries |
| `dte_target` | 45 | Target DTE for new entries |
| `dte_exit_early` | 21 | Roll when DTE reaches this |
| `profit_target_pct` | 0.50 | Close at 50% of max profit |
| `max_loss_multiplier` | 2.0 | Hard stop at 2× premium received |
| `kelly_fraction` | 0.25 | Use 25% of full Kelly bet size |
| `max_allocation_per_ticker` | 0.20 | Max 20% of portfolio per ticker |

## Running Tests

```bash
pytest tests/test_core.py -v
```

All 14 tests cover: BS Greeks, put-call parity, regime classification, roll engine priority, Kelly sizing, budget caps, and the backtester.
