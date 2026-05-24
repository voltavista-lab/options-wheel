# Claude Transcription Prompt

Paste this when you upload a broker screenshot to Claude.
No entry price or trade date needed — just what's visible on screen.

---

## Prompt (copy-paste this)

```
I'm attaching a screenshot of my options/stock positions from [BROKER].

Transcribe every visible position into this CSV format:

ticker,option_type,strike,expiry,contracts,mark,pnl,delta,iv

Column rules:
- option_type   : put | call | shares
- strike        : the strike price; leave blank for stock/ETF rows
- expiry        : the expiration date exactly as shown (I'll handle format conversion)
- contracts     : NEGATIVE integer for short options (-2 = 2 short puts)
                  POSITIVE number for share rows (115 = 115 shares of stock)
- mark          : current option price / mid shown by broker (e.g. 0.38)
                  For stock rows use 0
- pnl           : unrealized P&L in dollars as a plain number
                  Profit = positive (44.00), Loss = negative (-24.49)
                  Use (24.49) notation if that's what the broker shows
- delta         : if visible; leave blank if not shown
- iv            : implied volatility if visible (as decimal 0.35, not percent 35%)
                  leave blank if not shown

Output ONLY the CSV rows — no header line, no markdown fences, no explanation.
If a value is genuinely not visible, leave that cell blank.
```

---

## After Claude replies

1. Copy Claude's output  
2. Open `tools/snapshot_template.csv`  
3. Replace the example rows (keep the header line at the top)  
4. Save as `tools/my_snapshot.csv`  
5. Run:

```bash
# Preview what will change — always do this first
python tools/import_snapshot.py tools/my_snapshot.csv --dry-run

# Write to positions.csv
python tools/import_snapshot.py tools/my_snapshot.csv

# Refresh live data and generate today's signals
python main.py
```

---

## How entry_premium is recovered without entry data

The importer back-calculates `entry_premium` from **mark** and **P&L**:

```
entry_premium = mark + pnl / (n_contracts × 100)
```

Example — NU 12-strike put, 6 contracts short, mark=0.218, P&L=−$24.49:
```
entry_premium = 0.218 + (−24.49) / (6 × 100)
             = 0.218 − 0.0408
             = 0.177  ✓  (matches original 0.178)
```

| What you provide | Result |
|---|---|
| mark + pnl | entry_premium back-calculated accurately |
| mark only (no pnl) | entry_premium = mark (fresh baseline; profit% will read 0% until next real entry) |
| neither | entry_premium = 0; will be set from live chain on `main.py` run |

---

## What gets refreshed automatically on `python main.py`

Even if you leave delta, iv, and dte blank — `main.py` calls `fetcher.refresh_positions()`
which pulls the live chain and updates all of these:

| Field | Source |
|---|---|
| `current_premium` | Live bid/ask mid from chain |
| `current_delta` | Live chain (BS fallback if missing) |
| `current_iv` | Live chain |
| `dte` | Computed from expiry date |
| `unrealized_pnl` | `(entry_premium − current_premium) × n_contracts × 100` |

So the only fields that truly matter in the snapshot are:
**ticker, option_type, strike, expiry, contracts, mark, pnl**

---

## Handling closed positions

If a position you closed no longer appears in your broker screenshot:

```bash
# Marks absent positions as status=closed  (keeps them in file for records)
python tools/import_snapshot.py tools/my_snapshot.csv --close-missing
```

Without `--close-missing`, positions absent from the snapshot are left open (safer default).

---

## Common broker column name mapping (already handled)

| Broker shows | Recognised as |
|---|---|
| Symbol, Underlying | ticker |
| Right, P/C, Put_Call | option_type |
| Expiration, Exp Date, Maturity | expiry |
| Qty, Net Pos | contracts |
| Mark, Last, Mid, Theo | mark |
| Open P&L, Unrealized P&L, Gain/Loss | pnl |
| Impl Vol, Imp Vol | iv |
