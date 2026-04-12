# wheel-pilot — Operational Playbook

A concise reference for running the options wheel strategy day-to-day.
Open this file whenever you sit down to manage the portfolio.

---

## 1. Daily routine (5 minutes)

```bash
cd wheel-pilot
python main.py          # refresh live data + generate signals
open reports/$(date +%F).md   # review the report (macOS)
# or: cat reports/$(date +%F).md
```

Read the report top-to-bottom, stopping at the first section that has content:

| Section | What to do |
|---|---|
| **CRITICAL** | Act today — hard stop or assignment decision |
| **URGENT** | Act this week — close or defensive roll |
| **Roll / Exit** | Schedule the trade — standard roll or take-profit |
| **New Entries** | Optional — open a new CSP if budget allows |
| **Open Positions** | Sanity check — spot-check delta, DTE, health |

If every section is empty, you hold everything. No action needed.

---

## 2. Acting on signals

### Hard stop (`HARD_STOP`)
The position has lost 2× the premium received. Close immediately.
```
BTC [TICKER] [STRIKE][PUT/CALL] [EXPIRY]
```
Never roll down after a hard stop — take the loss and move on.

### Take profit (`TAKE_PROFIT`)
The position has reached ≥ 50% of max profit. Buy to close.
```
BTC [TICKER] [STRIKE][PUT/CALL] [EXPIRY]
```
Frees up margin for the next entry.

### Roll time (`ROLL_TIME`)
DTE ≤ 21. Roll to the same delta at the ~45-DTE expiry.
```
BTC [TICKER] [STRIKE][PUT/CALL] [NEAR_EXPIRY]
STO [TICKER] [NEW_STRIKE][PUT/CALL] [FAR_EXPIRY]
```

### Defensive roll (`ROLL_DEFENSIVE`)
Delta has drifted to ≥ 0.50 — the position is getting dangerous.
Roll down to delta_target − 0.05 at the 45-DTE expiry.
```
BTC [TICKER] [STRIKE][PUT/CALL] [EXPIRY]
STO [TICKER] [LOWER_STRIKE][PUT/CALL] [FAR_EXPIRY]
```

### Assignment near expiry
DTE ≤ 5 and spot < strike. The report will show one of:
- `ASSIGN_ACCEPT` — take assignment, sell covered calls going forward
- `ASSIGN_AVOID` — roll out, avoid assignment (high regime or large loss)

---

## 3. Updating positions after trading

### Option A — screenshot workflow (recommended)

Take a screenshot of your broker's positions page, then run:

```bash
export ANTHROPIC_API_KEY=sk-ant-...   # one-time per shell session

# Full update: transcribe → merge → refresh live data → generate signals
make update-photo PHOTO=screenshot.png

# Preview what will change first (no writes)
make update-photo PHOTO=screenshot.png DRY_RUN=1

# Also close positions that no longer appear in the screenshot
make update-photo PHOTO=screenshot.png CLOSE_MISSING=1
```

What the pipeline does automatically:
1. Sends the image to Claude (claude-opus-4-6, vision) for transcription
2. Saves the transcribed rows to `tools/last_snapshot.csv`
3. Merges changes into `positions.csv`:
   - New positions → added with back-calculated `entry_premium`
   - Existing positions → delta/iv/dte updated; entry_premium untouched
4. Runs `main.py` to pull live data and produce today's report

### Option B — manual CSV edit

```bash
# 1. Copy the template
cp tools/snapshot_template.csv tools/my_snapshot.csv

# 2. Edit tools/my_snapshot.csv — columns: ticker,option_type,strike,expiry,contracts,mark,pnl
#    Short options use NEGATIVE contracts:  -2 = 2 short puts
#    Share rows use POSITIVE number:        115 = 115 shares

# 3. Preview
make update SNAPSHOT=tools/my_snapshot.csv DRY_RUN=1

# 4. Apply + refresh
make update SNAPSHOT=tools/my_snapshot.csv
```

### Option C — CLAUDE_TRANSCRIBE_PROMPT (semi-manual)

1. Paste the prompt from `tools/CLAUDE_TRANSCRIBE_PROMPT.md` into a new Claude chat
2. Attach the screenshot
3. Copy the CSV output into `tools/my_snapshot.csv` (keep the header line)
4. Run: `make update SNAPSHOT=tools/my_snapshot.csv`

---

## 4. Opening a new position

The report's **New Entry Opportunities** section shows pre-scored candidates.
Each entry shows: ticker, strike, expiry, target delta, contracts, expected premium.

Before placing the trade:
1. Confirm the regime is not `WAIT`
2. Verify your broker shows the quoted bid ≥ $0.15
3. Check OI ≥ 100 at that strike
4. Ensure the collateral (strike × contracts × 100) fits within your free cash buffer

After execution, run the screenshot workflow (Option A above) to record the new position.

---

## 5. Covered call management (post-assignment)

When you get assigned on a short put, you own 100 shares per contract. The next step is selling covered calls:

1. Update positions.csv with the new share row (use snapshot workflow)
2. The next `python main.py` run will show CC entry signals under **New Entry Opportunities**
3. Sell the suggested strike/expiry, then snapshot again to record

The system tracks shares separately from options — both appear in the **Open Positions** table.

---

## 6. Configuration

Edit `config.yaml` to change strategy parameters:

```yaml
account_size_usd: 10000           # total account size
delta_target: 0.25                # target delta for new CSPs
dte_target: 45                    # target DTE for new entries (±10 days)
dte_exit_early: 21                # roll when DTE falls to this
profit_target_pct: 0.50           # close at 50% of max profit
max_loss_multiplier: 2.0          # hard stop at 2× premium received
kelly_fraction: 0.25              # 25% of full Kelly
max_allocation_per_ticker: 0.20   # max 20% per ticker
watchlist:                        # tickers to scan
  - PFE
  - F
  - NU
  - T
  - INTC
  - SOFI
```

After changing config, just run `python main.py` — no restart needed.

---

## 7. Regime reference

The regime drives everything — no new entries open in `WAIT`.

| Regime | IV/HV | IV Rank | New entries | Delta target | Size |
|---|---|---|---|---|---|
| WAIT | < 1.10 or any | < 0.30 | No | — | 0% |
| STANDARD | ≥ 1.10 | 0.30–0.50 | Yes | 0.25 | 100% |
| AGGRESSIVE | ≥ 1.10 | 0.50–0.70 | Yes | 0.20 | 67% |
| SELL_VOL | ≥ 1.10 | > 0.70 | Yes | 0.17 | 50% |

In `SELL_VOL`, premiums are rich but sizing is reduced — the system collects more premium per dollar at risk by going tighter on delta.

---

## 8. Backtesting

Run a historical simulation on the full watchlist (2022–2024 by default):

```bash
make backtest
```

Override the date range in `config.yaml`:
```yaml
backtest:
  start_date: "2021-01-01"
  end_date: "2024-12-31"
```

The backtester uses GARCH(1,1) as an IV proxy and rolling 252-day IV rank. Output is printed to the console; no report file is written.

---

## 9. Dashboard

```bash
make dashboard   # → http://localhost:5050
```

Browse historical reports, regime maps, and position timelines in a browser. The dashboard reads from `reports/` — it is read-only and does not write to positions.csv.

---

## 10. Troubleshooting

| Problem | Fix |
|---|---|
| `ANTHROPIC_API_KEY not set` | `export ANTHROPIC_API_KEY=sk-ant-...` |
| Screenshot returns empty CSV | Crop tighter — make positions table fill the frame |
| Entry premium wrong after import | Covered call P&L includes unrealized stock gain; manually set `entry_premium` in `positions.csv` |
| `yfinance` returns no data | Markets may be closed; re-run on a trading day |
| `DTE = 0` for all positions | Check your system clock; `positions.csv` may have stale expiry dates |
| All regimes show `WAIT` | Normal in low-volatility periods — hold existing positions, no new entries |

---

## 11. Quick reference card

```
Daily check:     python main.py
Screenshot import:  make update-photo PHOTO=screenshot.png
Manual CSV import:  make update SNAPSHOT=tools/my_snapshot.csv
Run tests:       make test
Backtest:        make backtest
Dashboard:       make dashboard

Signal priority: HARD_STOP > TAKE_PROFIT > ROLL_DEFENSIVE > ROLL_TIME > HOLD
Hard stop:       loss ≥ 2× premium received   → close now, never roll
Take profit:     P&L ≥ 50% of max profit      → buy to close
Roll defensive:  |delta| ≥ 0.50               → roll down to target−0.05
Roll time:       DTE ≤ 21                     → roll out to ~45 DTE
```
