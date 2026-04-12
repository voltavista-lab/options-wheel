"""
import_snapshot.py — merge a broker screenshot snapshot into positions.csv

Designed for screenshots that show: ticker, type, strike, expiry, qty, mark, P&L.
Entry premium and entry date are NOT required — they are back-calculated.

Back-calculation logic:
  For a short option, broker shows unrealized P&L in dollars:
    P&L = (entry_premium - mark) × n_contracts × 100
  Therefore:
    entry_premium = mark + pnl / (n_contracts × 100)
  If P&L is not provided → entry_premium = mark  (fresh baseline; signals still work)
  If mark is not provided → entry_premium = 0     (will be refreshed from live chain)

Expiry matching:
  Matched by (ticker, option_type, strike, expiry).
  Expiry can be any common date format — auto-normalised to YYYY-MM-DD.

Usage:
    python tools/import_snapshot.py snapshot.csv
    python tools/import_snapshot.py snapshot.csv --close-missing
    python tools/import_snapshot.py snapshot.csv --dry-run
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import datetime, date, timedelta
from typing import Optional

_ROOT = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, _ROOT)

_POSITIONS_FILE = os.path.join(_ROOT, "positions.csv")

# ── Column aliases ─────────────────────────────────────────────────────────
# Maps broker column names → internal field name.
# Add new aliases here without touching any other code.
_ALIASES = {
    # ticker
    "ticker": "ticker", "symbol": "ticker", "underlying": "ticker",
    "stock": "ticker", "description": "ticker",

    # option_type
    "option_type": "option_type", "type": "option_type", "put_call": "option_type",
    "call_put": "option_type", "right": "option_type", "p/c": "option_type",

    # strike
    "strike": "strike", "strike_price": "strike", "exercise_price": "strike",
    "exercise": "strike",

    # expiry  (date the option expires)
    "expiry": "expiry", "expiration": "expiry", "exp": "expiry",
    "exp_date": "expiry", "expiry_date": "expiry", "expiration_date": "expiry",
    "last_trading_day": "expiry", "maturity": "expiry",

    # qty / contracts  (negative = short)
    "contracts": "contracts", "qty": "contracts", "quantity": "contracts",
    "pos": "contracts", "position": "contracts", "size": "contracts",
    "net_pos": "contracts",

    # current mark (what the option trades at right now)
    "mark": "mark", "current_premium": "mark", "last": "mark",
    "price": "mark", "mid": "mark", "option_price": "mark",
    "theo": "mark", "value": "mark",

    # unrealized P&L in dollars
    "pnl": "pnl", "unrealized_pnl": "pnl", "unreal_pnl": "pnl",
    "p&l": "pnl", "p_l": "pnl", "unrealized_p&l": "pnl",
    "open_pl": "pnl", "open_p&l": "pnl", "day_p&l": "pnl",
    "gain_loss": "pnl", "profit_loss": "pnl",

    # optional live Greeks (kept as-is, used directly in positions.csv)
    "delta": "current_delta", "current_delta": "current_delta",
    "iv": "current_iv", "impl_vol": "current_iv", "imp_vol": "current_iv",
    "implied_vol": "current_iv", "current_iv": "current_iv",

    # entry fields (if somehow present)
    "entry_premium": "entry_premium", "avg_cost": "entry_premium",
    "avg_price": "entry_premium", "cost_basis": "entry_premium",
    "open_price": "entry_premium", "fill_price": "entry_premium",
    "entry_date": "entry_date", "open_date": "entry_date", "trade_date": "entry_date",
}

_INTERNAL_FIELDS = [
    "position_id", "ticker", "option_type", "strike", "expiry",
    "contracts", "entry_premium", "entry_date",
    "current_premium", "current_delta", "current_iv", "dte", "unrealized_pnl", "status",
]


# ── Normalisation helpers ──────────────────────────────────────────────────

def _normalise_option_type(raw: str) -> str:
    v = raw.strip().lower()
    if v in ("p", "put"):
        return "put"
    if v in ("c", "call"):
        return "call"
    return "shares"


def _normalise_expiry(raw: str) -> str:
    """Parse many date formats → YYYY-MM-DD. Empty string if blank."""
    raw = raw.strip()
    if not raw:
        return ""
    for fmt in (
        "%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y",
        "%d-%b-%Y", "%b %d %Y", "%d %b %Y",
        "%b-%d-%Y", "%d-%b-%y", "%m/%d/%y",
        "%Y%m%d", "%m-%d-%Y", "%b %d, %Y",
        "%d %b, %Y", "%B %d %Y", "%B %d, %Y",
    ):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return raw  # return as-is; downstream will warn


def _parse_float(raw: str) -> Optional[float]:
    """Strip currency symbols / commas and parse. Returns None if blank."""
    cleaned = raw.replace("$", "").replace(",", "").replace("%", "").strip()
    # Handle parentheses for negative numbers: (123.45) → -123.45
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1]
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _map_row(raw_row: dict) -> dict:
    """Map raw broker columns → internal field names via _ALIASES."""
    mapped: dict = {}
    for raw_key, value in raw_row.items():
        key_norm = raw_key.strip().lower().replace(" ", "_").replace("/", "_")
        canonical = _ALIASES.get(key_norm)
        if canonical and canonical not in mapped:
            mapped[canonical] = value.strip() if isinstance(value, str) else value
    return mapped


def _compute_dte(expiry: str) -> int:
    """Days from today to expiry date."""
    if not expiry:
        return 0
    try:
        exp = datetime.strptime(expiry, "%Y-%m-%d").date()
        return max((exp - date.today()).days, 0)
    except ValueError:
        return 0


def _back_calc_entry_premium(
    mark: Optional[float],
    pnl: Optional[float],
    n_contracts: int,
    option_type: str,
) -> float:
    """
    Back-calculate entry_premium from current mark and unrealized P&L.

    For a short option:
        P&L = (entry_premium - mark) × n_contracts × 100
        entry_premium = mark + P&L / (n_contracts × 100)

    Fallbacks:
        P&L missing → entry_premium = mark (treat as if just opened)
        mark missing → entry_premium = 0   (refreshed from live chain)
    """
    if option_type == "shares":
        return 0.0
    if mark is None:
        return 0.0
    if pnl is None or n_contracts == 0:
        return mark  # fresh baseline
    entry = mark + pnl / (n_contracts * 100)
    return round(max(entry, 0.0), 4)


def _generate_position_id(ticker: str, option_type: str, strike: Optional[float], expiry: str) -> str:
    t = ticker.upper()
    if option_type == "shares":
        return f"{t}_SHARES"
    abbr = "CC" if option_type == "call" else "PUT"
    strike_str = f"{strike:.0f}" if strike else "X"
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


def _row_key(row: dict) -> tuple:
    ot = _normalise_option_type(row.get("option_type", ""))
    if ot == "shares":
        return (row.get("ticker", "").upper(), "shares", "", "")
    return (
        row.get("ticker", "").upper(),
        ot,
        str(row.get("strike", "")),
        row.get("expiry", ""),
    )


# ── Core I/O ───────────────────────────────────────────────────────────────

def load_existing() -> list[dict]:
    if not os.path.exists(_POSITIONS_FILE):
        return []
    with open(_POSITIONS_FILE, newline="") as f:
        return list(csv.DictReader(f))


def parse_snapshot(path: str) -> list[dict]:
    """
    Parse the snapshot CSV.  Accepts any columns that appear in _ALIASES.
    Required: ticker, option_type, strike, expiry, contracts.
    Recommended: mark, pnl  (used to back-calc entry_premium).
    """
    rows = []
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        for raw in reader:
            first_val = next(iter(raw.values()), "").strip()
            if first_val.startswith("#") or not first_val:
                continue

            mapped = _map_row(raw)
            if not mapped.get("ticker"):
                continue

            # Normalise categorical fields
            mapped["ticker"] = mapped["ticker"].upper()
            mapped["option_type"] = _normalise_option_type(mapped.get("option_type", ""))
            mapped["expiry"] = _normalise_expiry(mapped.get("expiry", ""))

            # Parse all numeric fields
            n_raw = {}
            for fld in ("strike", "contracts", "mark", "pnl",
                        "entry_premium", "current_delta", "current_iv"):
                raw_val = str(mapped.get(fld, ""))
                n_raw[fld] = _parse_float(raw_val)

            mapped.update(n_raw)

            # Contracts: ensure it's an int-ish float (negative = short)
            if mapped["contracts"] is None:
                mapped["contracts"] = 0.0

            # Compute entry_premium via back-calculation
            n_contracts = abs(int(mapped["contracts"])) or 1
            if mapped.get("entry_premium") is None:
                mapped["entry_premium"] = _back_calc_entry_premium(
                    mapped.get("mark"),
                    mapped.get("pnl"),
                    n_contracts,
                    mapped["option_type"],
                )

            rows.append(mapped)
    return rows


# ── Merge ──────────────────────────────────────────────────────────────────

def merge(
    existing: list[dict],
    snapshot: list[dict],
    close_missing: bool,
) -> tuple[list[dict], list[str]]:
    log = []
    existing_by_key = {_row_key(r): r for r in existing}
    snapshot_by_key = {_row_key(r): r for r in snapshot}
    existing_ids = {r["position_id"] for r in existing}
    result = []

    for key, snap in snapshot_by_key.items():
        dte = _compute_dte(snap.get("expiry", ""))

        if key in existing_by_key:
            ex = existing_by_key[key].copy()
            changed = []

            # Preserve existing entry_premium — it was set from a real fill or a
            # prior import.  Only fill it in if currently zero/missing (first import).
            existing_ep = float(ex.get("entry_premium", 0) or 0)
            new_ep = snap.get("entry_premium", 0.0) or 0.0
            if existing_ep == 0 and new_ep > 0:
                changed.append(f"entry_premium: (none) → {new_ep:.4f}")
                ex["entry_premium"] = new_ep
            # else: keep existing entry_premium untouched

            # Preserve live fields from snapshot if present (better than stale zeros)
            if snap.get("mark") is not None:
                ex["current_premium"] = snap["mark"]
            if snap.get("pnl") is not None:
                ex["unrealized_pnl"] = snap["pnl"]
            if snap.get("current_delta") is not None:
                ex["current_delta"] = snap["current_delta"]
            if snap.get("current_iv") is not None:
                ex["current_iv"] = snap["current_iv"]
            ex["dte"] = dte
            ex["status"] = "open"

            result.append(ex)
            if changed:
                log.append(f"  UPDATED   {ex['position_id']}: {', '.join(changed)}")
            else:
                src = "mark+pnl" if snap.get("pnl") is not None else "mark"
                log.append(f"  REFRESHED {ex['position_id']}  (live fields from {src}, DTE={dte})")
        else:
            # New position
            ticker = snap["ticker"]
            ot = snap["option_type"]
            strike = snap.get("strike")
            expiry = snap.get("expiry", "")

            base_id = _generate_position_id(ticker, ot, strike, expiry)
            pos_id = _make_unique_id(base_id, existing_ids)
            existing_ids.add(pos_id)

            entry_premium = snap.get("entry_premium", 0.0) or 0.0
            entry_src = "back-calc" if snap.get("pnl") is not None else (
                "mark (no P&L — fresh baseline)" if snap.get("mark") else "unknown"
            )

            new_row = {
                "position_id": pos_id,
                "ticker": ticker,
                "option_type": ot,
                "strike": strike if strike is not None else "",
                "expiry": expiry,
                "contracts": snap.get("contracts", 0),
                "entry_premium": entry_premium,
                "entry_date": snap.get("entry_date", date.today().isoformat()),
                "current_premium": snap.get("mark", 0.0) or 0.0,
                "current_delta": snap.get("current_delta", 0.0) or 0.0,
                "current_iv": snap.get("current_iv", 0.0) or 0.0,
                "dte": dte,
                "unrealized_pnl": snap.get("pnl", 0.0) or 0.0,
                "status": "open",
            }
            result.append(new_row)
            log.append(
                f"  ADDED     {pos_id}  "
                f"(entry_premium={entry_premium:.4f} from {entry_src}, DTE={dte})"
            )

    for key, ex in existing_by_key.items():
        if key not in snapshot_by_key:
            if close_missing:
                closed = ex.copy()
                closed["status"] = "closed"
                result.append(closed)
                log.append(f"  CLOSED    {ex['position_id']} (absent from snapshot)")
            else:
                result.append(ex)
                log.append(
                    f"  KEPT      {ex['position_id']} (absent from snapshot — "
                    f"add --close-missing to close)"
                )

    return result, log


def write_positions(rows: list[dict], dry_run: bool) -> None:
    if dry_run:
        print("\n[DRY RUN] Would write positions.csv:")
        print(f"  {'ID':28s} {'ticker':6s} {'type':6s} {'strike':>7} {'expiry':12} "
              f"{'contracts':>10} {'entry_prem':>11} {'dte':>5} {'pnl':>8}")
        print("  " + "-" * 100)
        for r in rows:
            print(
                f"  {r['position_id']:28s} {r['ticker']:6s} {r['option_type']:6s} "
                f"{str(r.get('strike','')):>7} {str(r.get('expiry','')):12} "
                f"{str(r.get('contracts','')):>10} "
                f"{float(r.get('entry_premium',0) or 0):>11.4f} "
                f"{str(r.get('dte','')):>5} "
                f"{float(r.get('unrealized_pnl',0) or 0):>8.2f}  "
                f"[{r.get('status','')}]"
            )
        return

    with open(_POSITIONS_FILE, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=_INTERNAL_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(f"\nWrote {len(rows)} positions → {_POSITIONS_FILE}")


# ── CLI ────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Merge a broker screenshot CSV into wheel-pilot positions.csv.\n"
                    "Requires: ticker, option_type, strike, expiry, contracts.\n"
                    "Recommended: mark, pnl  (back-calculates entry_premium).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("snapshot", help="Path to snapshot CSV")
    parser.add_argument(
        "--close-missing", action="store_true",
        help="Mark positions absent from snapshot as closed",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Show what would change without writing",
    )
    args = parser.parse_args()

    if not os.path.exists(args.snapshot):
        print(f"ERROR: file not found: {args.snapshot}")
        sys.exit(1)

    print(f"Existing positions: {_POSITIONS_FILE}")
    existing = load_existing()
    print(f"  {len(existing)} positions loaded")

    print(f"\nSnapshot: {args.snapshot}")
    snapshot = parse_snapshot(args.snapshot)
    print(f"  {len(snapshot)} positions parsed")

    print("\nMerge plan:")
    merged, log = merge(existing, snapshot, close_missing=args.close_missing)
    for line in log:
        print(line)

    write_positions(merged, dry_run=args.dry_run)

    if not args.dry_run:
        print("\nRun `python main.py` to refresh Greeks/IV/DTE from live chain.")


if __name__ == "__main__":
    main()
