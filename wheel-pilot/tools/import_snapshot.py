"""
import_snapshot.py — merge a broker snapshot into positions.csv

Usage:
    python tools/import_snapshot.py snapshot.csv
    python tools/import_snapshot.py snapshot.csv --close-missing
    python tools/import_snapshot.py snapshot.csv --dry-run

The snapshot file only needs the minimum fields (see snapshot_template.csv).
All live fields (current_premium, delta, iv, dte, pnl) are reset to 0 and
will be refreshed on the next `python main.py` run.

Matching logic:
  - Options: matched by (ticker, option_type, strike, expiry)
  - Shares:  matched by (ticker, option_type="shares")

Actions:
  - NEW row in snapshot, not in positions.csv → ADD
  - Exists in both → UPDATE entry_premium / entry_date if they changed
  - Exists in positions.csv but NOT in snapshot → WARN (or close if --close-missing)
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import datetime
from typing import Optional

# Resolve project root so this script works from any cwd
_ROOT = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, _ROOT)

_POSITIONS_FILE = os.path.join(_ROOT, "positions.csv")

# ── Column aliases ──────────────────────────────────────────────────────────
# Maps many possible broker column names → internal field name
_ALIASES = {
    # ticker
    "ticker": "ticker", "symbol": "ticker", "underlying": "ticker",
    "stock": "ticker",

    # option_type
    "option_type": "option_type", "type": "option_type", "put_call": "option_type",
    "call_put": "option_type", "right": "option_type",

    # strike
    "strike": "strike", "strike_price": "strike", "exercise_price": "strike",

    # expiry
    "expiry": "expiry", "expiration": "expiry", "exp_date": "expiry",
    "expiry_date": "expiry", "last_trading_day": "expiry",

    # contracts (signed: negative = short)
    "contracts": "contracts", "qty": "contracts", "quantity": "contracts",
    "pos": "contracts", "position": "contracts", "size": "contracts",

    # entry_premium
    "entry_premium": "entry_premium", "avg_cost": "entry_premium",
    "avg_price": "entry_premium", "cost_basis": "entry_premium",
    "premium": "entry_premium", "open_price": "entry_premium",

    # entry_date
    "entry_date": "entry_date", "open_date": "entry_date",
    "trade_date": "entry_date", "date": "entry_date",

    # optional live fields (will be zeroed out anyway)
    "current_premium": "current_premium", "last": "current_premium",
    "mark": "current_premium",
    "current_delta": "current_delta", "delta": "current_delta",
    "current_iv": "current_iv", "iv": "current_iv",
    "dte": "dte", "days_to_exp": "dte",
    "unrealized_pnl": "unrealized_pnl", "pnl": "unrealized_pnl",
    "p_l": "unrealized_pnl",

    # status
    "status": "status",
}

_INTERNAL_FIELDS = [
    "position_id", "ticker", "option_type", "strike", "expiry",
    "contracts", "entry_premium", "entry_date",
    "current_premium", "current_delta", "current_iv", "dte", "unrealized_pnl", "status",
]


# ── Helpers ─────────────────────────────────────────────────────────────────

def _normalise_option_type(raw: str) -> str:
    v = raw.strip().lower()
    if v in ("p", "put"):
        return "put"
    if v in ("c", "call"):
        return "call"
    if v in ("s", "share", "shares", "stock", "equity", ""):
        return "shares"
    return v


def _normalise_expiry(raw: str) -> str:
    """Try to parse many date formats → YYYY-MM-DD."""
    raw = raw.strip()
    if not raw:
        return ""
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%d-%b-%Y",
                "%b %d %Y", "%d %b %Y", "%Y%m%d", "%m-%d-%Y",
                "%b-%d-%Y", "%d-%b-%y", "%m/%d/%y"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    # Last resort: return as-is (will fail downstream validation)
    return raw


def _generate_position_id(ticker: str, option_type: str, strike: Optional[float], expiry: str) -> str:
    t = ticker.upper()
    if option_type == "shares":
        return f"{t}_SHARES"
    abbr = "CC" if option_type == "call" else "PUT"
    strike_str = f"{strike:.0f}" if strike else "?"
    if expiry:
        try:
            d = datetime.strptime(expiry, "%Y-%m-%d")
            exp_str = d.strftime("%b%y").upper()
        except ValueError:
            exp_str = expiry.replace("-", "")
    else:
        exp_str = "?"
    return f"{t}_{abbr}_{strike_str}_{exp_str}"


def _make_unique_id(base_id: str, existing_ids: set) -> str:
    if base_id not in existing_ids:
        return base_id
    i = 2
    while f"{base_id}_{i}" in existing_ids:
        i += 1
    return f"{base_id}_{i}"


def _map_row(raw_row: dict) -> dict:
    """Map raw broker columns → internal schema using aliases."""
    mapped: dict = {}
    for raw_key, value in raw_row.items():
        canonical = _ALIASES.get(raw_key.strip().lower().replace(" ", "_"))
        if canonical and canonical not in mapped:
            mapped[canonical] = value.strip() if isinstance(value, str) else value
    return mapped


def _row_key(row: dict) -> tuple:
    """Unique key for deduplication / matching."""
    ot = _normalise_option_type(row.get("option_type", ""))
    if ot == "shares":
        return (row.get("ticker", "").upper(), "shares", "", "")
    return (
        row.get("ticker", "").upper(),
        ot,
        str(row.get("strike", "")),
        row.get("expiry", ""),
    )


# ── Core merge logic ─────────────────────────────────────────────────────────

def load_existing() -> list[dict]:
    if not os.path.exists(_POSITIONS_FILE):
        return []
    with open(_POSITIONS_FILE, newline="") as f:
        return list(csv.DictReader(f))


def parse_snapshot(path: str) -> list[dict]:
    rows = []
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        for raw in reader:
            # Skip comment / blank rows
            first_val = next(iter(raw.values()), "").strip()
            if first_val.startswith("#") or not first_val:
                continue
            mapped = _map_row(raw)
            if not mapped.get("ticker"):
                continue

            # Normalise key fields
            mapped["ticker"] = mapped["ticker"].upper()
            mapped["option_type"] = _normalise_option_type(mapped.get("option_type", "shares"))
            mapped["expiry"] = _normalise_expiry(mapped.get("expiry", ""))
            mapped["entry_date"] = _normalise_expiry(mapped.get("entry_date", ""))

            # Numeric coercions
            for num_field in ("strike", "contracts", "entry_premium", "current_premium",
                              "current_delta", "current_iv", "dte", "unrealized_pnl"):
                raw_val = str(mapped.get(num_field, "")).replace("$", "").replace(",", "").strip()
                try:
                    mapped[num_field] = float(raw_val) if raw_val else 0.0
                except ValueError:
                    mapped[num_field] = 0.0

            # Short positions: make contracts negative if not already
            # Heuristic: if option and contracts > 0 and no "long" indicator, assume short
            # The template explicitly says to use negative for short
            rows.append(mapped)
    return rows


def merge(existing: list[dict], snapshot: list[dict], close_missing: bool) -> tuple[list[dict], list[str]]:
    """Merge snapshot into existing.  Returns (merged_rows, change_log)."""
    log = []
    existing_by_key = {_row_key(r): r for r in existing}
    snapshot_by_key = {_row_key(r): r for r in snapshot}
    existing_ids = {r["position_id"] for r in existing}
    result = []

    # Process each snapshot row
    for key, snap_row in snapshot_by_key.items():
        if key in existing_by_key:
            # UPDATE existing row
            ex = existing_by_key[key].copy()
            changed = []
            for fld in ("entry_premium", "entry_date", "contracts"):
                snap_val = snap_row.get(fld)
                if snap_val and str(snap_val) != str(ex.get(fld, "")):
                    changed.append(f"{fld}: {ex.get(fld)} → {snap_val}")
                    ex[fld] = snap_val
            # Always zero out live fields — they'll be refreshed
            ex["current_premium"] = 0.0
            ex["current_delta"] = 0.0
            ex["current_iv"] = 0.0
            ex["dte"] = 0
            ex["unrealized_pnl"] = 0.0
            ex["status"] = "open"
            result.append(ex)
            if changed:
                log.append(f"  UPDATED  {ex['position_id']}: {', '.join(changed)}")
            else:
                log.append(f"  UNCHANGED {ex['position_id']}")
        else:
            # ADD new position
            ticker = snap_row["ticker"]
            ot = snap_row["option_type"]
            strike = snap_row.get("strike") or None
            expiry = snap_row.get("expiry", "")
            base_id = _generate_position_id(ticker, ot, strike, expiry)
            pos_id = _make_unique_id(base_id, existing_ids)
            existing_ids.add(pos_id)

            new_row = {
                "position_id": pos_id,
                "ticker": ticker,
                "option_type": ot,
                "strike": snap_row.get("strike", ""),
                "expiry": expiry,
                "contracts": snap_row.get("contracts", 0),
                "entry_premium": snap_row.get("entry_premium", 0),
                "entry_date": snap_row.get("entry_date", ""),
                "current_premium": 0.0,
                "current_delta": 0.0,
                "current_iv": 0.0,
                "dte": 0,
                "unrealized_pnl": 0.0,
                "status": "open",
            }
            result.append(new_row)
            log.append(f"  ADDED    {pos_id}")

    # Handle positions in existing but NOT in snapshot
    for key, ex in existing_by_key.items():
        if key not in snapshot_by_key:
            if close_missing:
                closed = ex.copy()
                closed["status"] = "closed"
                result.append(closed)
                log.append(f"  CLOSED   {ex['position_id']} (not in snapshot)")
            else:
                result.append(ex)  # keep as-is
                log.append(f"  KEPT     {ex['position_id']} (not in snapshot — use --close-missing to close)")

    return result, log


def write_positions(rows: list[dict], dry_run: bool) -> None:
    if dry_run:
        print("\n[DRY RUN] Would write positions.csv with:")
        for r in rows:
            print(f"  {r['position_id']:25s}  {r['ticker']:6s}  {r['option_type']:6s}  "
                  f"strike={r.get('strike',''):>6}  exp={r.get('expiry',''):10}  "
                  f"contracts={r.get('contracts',''):>6}  status={r.get('status','')}")
        return

    with open(_POSITIONS_FILE, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=_INTERNAL_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(f"\nWrote {len(rows)} positions → {_POSITIONS_FILE}")


# ── CLI ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Merge a broker snapshot CSV into wheel-pilot positions.csv"
    )
    parser.add_argument("snapshot", help="Path to snapshot CSV file")
    parser.add_argument(
        "--close-missing",
        action="store_true",
        help="Mark positions absent from snapshot as closed (default: keep them open)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would change without writing anything",
    )
    args = parser.parse_args()

    if not os.path.exists(args.snapshot):
        print(f"ERROR: snapshot file not found: {args.snapshot}")
        sys.exit(1)

    print(f"Loading existing positions from {_POSITIONS_FILE}...")
    existing = load_existing()
    print(f"  {len(existing)} existing positions")

    print(f"\nParsing snapshot from {args.snapshot}...")
    snapshot = parse_snapshot(args.snapshot)
    print(f"  {len(snapshot)} positions in snapshot")

    print("\nMerging...")
    merged, log = merge(existing, snapshot, close_missing=args.close_missing)
    for line in log:
        print(line)

    write_positions(merged, dry_run=args.dry_run)

    if not args.dry_run:
        print("\nNext step: run `python main.py` to refresh live data and generate signals.")


if __name__ == "__main__":
    main()
