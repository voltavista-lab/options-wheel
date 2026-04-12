# wheel-pilot — Strategy Specification

## Account Context

- **Account type**: TFSA/RRSP (registered Canadian accounts — no US options on margin)
- **Base currency**: USD
- **Strategy**: Options wheel (CSP → assignment → CC) on low-priced, liquid underlyings
- **Default account size**: $10,000 USD

## Watchlist Philosophy

Select underlyings with:
- Share price ≤ $30 (enables full-lot CSP within budget)
- Liquid options market (bid/ask ≤ $0.10 spread at target strike)
- Fundamental quality (avoid pure speculation)

Default watchlist: PFE, F, NU, T, INTC, SOFI

## Volatility Regime

### Classification Logic

```
IV/HV < 1.10           → WAIT  (no vol premium)
IV/HV ≥ 1.10:
  IV Rank < 0.30       → WAIT
  IV Rank 0.30–0.50    → STANDARD
  IV Rank 0.50–0.70    → AGGRESSIVE
  IV Rank > 0.70       → SELL_VOL
```

### Regime Effects

| Regime | New Entries | Delta Target | Contract Multiplier |
|--------|-------------|--------------|---------------------|
| WAIT | No | — | 0.0× |
| STANDARD | Yes | cfg.delta_target | 1.0× |
| AGGRESSIVE | Yes | delta_target − 0.05 | 0.67× |
| SELL_VOL | Yes | delta_target − 0.08 | 0.50× |

## Entry Criteria — Cash-Secured Put

1. **Regime**: not WAIT
2. **Delta**: |delta| within ±0.07 of regime-adjusted target
3. **DTE**: target ± 10 days (35–60 days for target=45)
4. **Premium**: bid ≥ $0.15
5. **Open interest**: ≥ 100
6. **Budget**: collateral does not exceed max_allocation_per_ticker (20%)
7. **Contracts**: ≥ 1 (after Kelly sizing)

### Entry Scoring

```
score = 0.40 × (ann_return / 3.0)
      + 0.35 × max(EV, 0) / premium
      + 0.25 × delta_fit
```

## Exit / Roll Decision Engine

### Priority Order (first match wins)

1. **HARD_STOP**: `loss_multiplier ≥ 2.0` → close immediately, never roll down
2. **TAKE_PROFIT**: `pnl_as_pct_of_max ≥ 0.50` → buy to close
3. **ROLL_DEFENSIVE**: `|delta| ≥ 0.50` → roll to lower delta (target − 0.05) at dte_target
4. **ROLL_TIME**: `dte ≤ 21` → roll to same-delta strike at dte_target
5. **HOLD**: no action

### Exit Monitor (additional checks)

- ITM near expiry (DTE ≤ 5, spot < strike):
  - ASSIGN_ACCEPT if regime ≠ SELL_VOL and loss_multiplier < 1.5
  - ASSIGN_AVOID otherwise
- Regime collapsed to WAIT with pnl ≥ 30%: TAKE_PROFIT early

## Position Sizing — Fractional Kelly

```
d2 = (log(S/K) + (r - σ²/2)T) / (σ√T)
p  = N(d2)            # prob OTM (win)
b  = premium / (K × 0.10)  # win/loss ratio
f* = (p×b − q) / b   # full Kelly fraction
f  = f* × 0.25        # quarter-Kelly
contracts = floor(budget × f / (K × 100))
```

Caps: min(kelly, regime_cap, budget_cap, hard_cap=6)

## Backtesting Methodology

- **IV proxy**: GARCH(1,1) annualised variance `h[t] = ω + α·r²[t-1] + β·h[t-1]`
- **IV rank proxy**: rolling 252-day percentile of GARCH vol
- **Strike selection**: `find_strike_by_delta` from BS model
- **Exit simulation**: day-by-day mark to market via BS `theo_price`
- **Commission**: $1.00 per contract

## Report Format

Daily output: `reports/YYYY-MM-DD.md` and `reports/YYYY-MM-DD.json`

Sections:
1. Header + portfolio value
2. Regime map table
3. CRITICAL signals (fenced block)
4. URGENT signals
5. Roll/Exit signals
6. New entry opportunities
7. Open positions table

## Risk Controls

| Control | Limit |
|---------|-------|
| Max per-ticker allocation | 20% of portfolio |
| Max contracts per ticker | 6 |
| Minimum free cash buffer | 15% of portfolio |
| Hard stop loss | 2× premium received |
| Kelly fraction | 25% (quarter-Kelly) |
