# Claude Transcription Prompt

Copy-paste this prompt when uploading a broker screenshot to Claude.
Replace [BROKER] with your broker name (IBKR, Questrade, TD Direct, etc.).

---

## Prompt to paste

```
I'm attaching a screenshot of my options positions from [BROKER].

Please transcribe every position into this exact CSV format:

ticker,option_type,strike,expiry,contracts,entry_premium,entry_date

Rules:
- option_type must be one of: put | call | shares
- contracts: NEGATIVE integer for short options (e.g. -2 for 2 short puts),
  POSITIVE number for share count (e.g. 115 for 115 shares)
- strike: numeric, blank for share positions
- expiry: YYYY-MM-DD format, blank for share positions
- entry_date: YYYY-MM-DD format (use today's date if not visible)
- entry_premium: per-share premium collected (e.g. 0.35 not 35.00),
  use average cost / 100 if shown as total. Use 0 for shares.

Output ONLY the CSV rows — no headers, no explanation, no markdown fences.
If any field is genuinely unclear from the screenshot, use 0 or leave blank
and I'll fill it in manually.
```

---

## After Claude outputs the rows

1. Open `tools/snapshot_template.csv`
2. Replace the example rows with what Claude produced
3. Add the header line back:
   ```
   ticker,option_type,strike,expiry,contracts,entry_premium,entry_date
   ```
4. Save as `tools/my_snapshot.csv`
5. Run the import:
   ```bash
   python tools/import_snapshot.py tools/my_snapshot.csv --dry-run
   # review the output, then:
   python tools/import_snapshot.py tools/my_snapshot.csv
   ```
6. Run the daily analysis:
   ```bash
   python main.py
   ```

---

## What the importer does automatically

| Field | Behaviour |
|-------|-----------|
| `position_id` | Auto-generated: `PFE_PUT_25_MAY25` etc. Kept if position already exists. |
| `current_premium` | Reset to 0 — refreshed from live chain on `main.py` run |
| `current_delta` | Reset to 0 — refreshed from live chain |
| `current_iv` | Reset to 0 — refreshed from live chain |
| `dte` | Reset to 0 — recalculated from expiry date |
| `unrealized_pnl` | Reset to 0 — recalculated from live mid vs entry_premium |
| `status` | Set to `open` |

---

## Handling closed positions

If you closed a position since the last snapshot:

**Option A** — remove it from your snapshot CSV, then run:
```bash
python tools/import_snapshot.py tools/my_snapshot.csv --close-missing
```
This marks any position absent from the snapshot as `status=closed`.

**Option B** — manually edit `positions.csv` and change `status` to `closed`.

Closed positions are kept in the file for record-keeping but excluded from
signal generation and report tables.

---

## Common broker column mappings (already handled by importer)

| Broker shows | Importer reads as |
|---|---|
| `Symbol` | `ticker` |
| `Expiry Date` | `expiry` |
| `Right` (P/C) | `option_type` |
| `Avg Cost` | `entry_premium` |
| `Qty` | `contracts` |
| `Open Date` | `entry_date` |
| `Mark` | `current_premium` (ignored, reset to 0) |
| `Delta` | `current_delta` (ignored, reset to 0) |
