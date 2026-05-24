#!/usr/bin/env python3
"""
update_from_photo.py — Automate the screenshot → positions update pipeline.

Given a broker screenshot (PNG/JPG/GIF/WEBP), this tool:
  1. Base64-encodes the image.
  2. Sends it to Claude (claude-opus-4-6) with a structured transcription prompt.
  3. Saves the returned CSV rows to tools/last_snapshot.csv.
  4. Calls import_snapshot to merge changes into positions.csv.
  5. Optionally runs main.py to refresh live data and generate today's signals.

Usage:
    python tools/update_from_photo.py screenshot.png
    python tools/update_from_photo.py screenshot.png --dry-run
    python tools/update_from_photo.py screenshot.png --close-missing
    python tools/update_from_photo.py screenshot.png --run-main
    python tools/update_from_photo.py screenshot.png --run-main --close-missing

Environment:
    ANTHROPIC_API_KEY  — required (set in shell or .env)

Requirements:
    anthropic>=0.40.0
"""
from __future__ import annotations

import argparse
import base64
import os
import subprocess
import sys
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
_ROOT = _SCRIPT_DIR.parent

# Allow `import import_snapshot` from the tools directory
sys.path.insert(0, str(_SCRIPT_DIR))
sys.path.insert(0, str(_ROOT))

# ── Transcription prompt ────────────────────────────────────────────────────
# Embedded here so the script is fully self-contained. Mirrors CLAUDE_TRANSCRIBE_PROMPT.md.

_SYSTEM_PROMPT = """\
You are a financial data transcription assistant. Your only job is to read options/stock \
position screenshots and convert them to CSV data. You output ONLY raw CSV rows — no header \
line, no markdown, no explanation, no fences. Each row must contain exactly these fields in \
this order:

ticker,option_type,strike,expiry,contracts,mark,pnl,delta,iv

Column rules:
- option_type   : put | call | shares
- strike        : the strike price; leave blank for stock/ETF rows
- expiry        : the expiration date exactly as shown (any format is fine)
- contracts     : NEGATIVE integer for short options (-2 = 2 short puts)
                  POSITIVE number for share rows (115 = 115 shares of stock)
- mark          : current option price / mid shown by broker (e.g. 0.38)
                  For stock rows use 0
- pnl           : unrealized P&L in dollars as a plain number
                  Profit = positive (44.00), Loss = negative (-24.49)
                  Parentheses notation is fine: (24.49) means -24.49
- delta         : if visible; leave blank if not shown
- iv            : implied volatility if visible (as decimal 0.35, not percent 35%)
                  leave blank if not shown

If a value is genuinely not visible, leave that cell blank.
Output ONLY the CSV rows — nothing else."""

_USER_PROMPT = """\
I'm attaching a screenshot of my options/stock positions from my broker.
Please transcribe every visible position into the required CSV format.
Output ONLY the CSV rows with no header line."""

# ── Image helpers ───────────────────────────────────────────────────────────

_MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def _encode_image(path: Path) -> tuple[str, str]:
    """Return (base64_data, media_type) for the given image file."""
    ext = path.suffix.lower()
    media_type = _MEDIA_TYPES.get(ext)
    if media_type is None:
        supported = ", ".join(_MEDIA_TYPES.keys())
        raise ValueError(f"Unsupported image format '{ext}'. Supported: {supported}")
    with open(path, "rb") as f:
        data = base64.standard_b64encode(f.read()).decode("utf-8")
    return data, media_type


# ── Claude vision call ──────────────────────────────────────────────────────

def transcribe_screenshot(image_path: Path) -> str:
    """
    Send the screenshot to Claude and return the raw CSV text response.
    Uses streaming to avoid timeouts on large screenshots.
    Applies prompt caching on the static system prompt for repeated calls.
    """
    try:
        import anthropic
    except ImportError:
        sys.exit(
            "ERROR: 'anthropic' package not found.\n"
            "Install it with:  pip install 'anthropic>=0.40.0'"
        )

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        sys.exit(
            "ERROR: ANTHROPIC_API_KEY environment variable not set.\n"
            "Export it before running:  export ANTHROPIC_API_KEY=sk-ant-..."
        )

    image_data, media_type = _encode_image(image_path)

    client = anthropic.Anthropic(api_key=api_key)

    print(f"[update_from_photo] Sending {image_path.name} to Claude for transcription…")

    # Stream the response so large screenshots don't time out.
    # Prompt caching is applied to the static system prompt.
    with client.messages.stream(
        model="claude-opus-4-6",
        max_tokens=2048,
        system=[
            {
                "type": "text",
                "text": _SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": image_data,
                        },
                    },
                    {
                        "type": "text",
                        "text": _USER_PROMPT,
                    },
                ],
            }
        ],
    ) as stream:
        csv_text = stream.get_final_text()

    return csv_text.strip()


# ── CSV post-processing ─────────────────────────────────────────────────────

_HEADER = "ticker,option_type,strike,expiry,contracts,mark,pnl,delta,iv"


def _build_snapshot_csv(csv_rows: str) -> str:
    """
    Prepend the standard header to the raw CSV rows returned by Claude.
    Strips any accidental markdown fences or blank lines Claude may emit.
    """
    lines = []
    for line in csv_rows.splitlines():
        line = line.strip()
        if not line:
            continue
        # Drop markdown fences just in case
        if line.startswith("```"):
            continue
        # Drop any accidental header row the model might have re-emitted
        if line.lower().startswith("ticker"):
            continue
        lines.append(line)

    return _HEADER + "\n" + "\n".join(lines) + "\n"


# ── Main pipeline ────────────────────────────────────────────────────────────

def run(image_path: Path, dry_run: bool, close_missing: bool, run_main: bool) -> None:
    # 1. Transcribe screenshot via Claude
    raw_csv = transcribe_screenshot(image_path)

    if not raw_csv:
        sys.exit("ERROR: Claude returned an empty response. No positions were found in the screenshot.")

    # 2. Save snapshot to tools/last_snapshot.csv
    snapshot_path = _SCRIPT_DIR / "last_snapshot.csv"
    full_csv = _build_snapshot_csv(raw_csv)

    snapshot_path.write_text(full_csv)
    print(f"[update_from_photo] Snapshot saved → {snapshot_path}")
    print()
    print("── Transcribed positions ────────────────────────────────────────")
    print(full_csv)
    print("─────────────────────────────────────────────────────────────────")

    # 3. Run import_snapshot to merge into positions.csv
    import_script = _SCRIPT_DIR / "import_snapshot.py"
    cmd = [sys.executable, str(import_script), str(snapshot_path)]
    if dry_run:
        cmd.append("--dry-run")
    if close_missing:
        cmd.append("--close-missing")

    print(f"[update_from_photo] Running: {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=str(_ROOT))
    if result.returncode != 0:
        sys.exit(f"ERROR: import_snapshot failed (exit code {result.returncode})")

    if dry_run:
        print("[update_from_photo] Dry-run complete — no files were changed.")
        return

    # 4. Optionally run main.py for live refresh + signal generation
    if run_main:
        print()
        print("[update_from_photo] Running main.py to refresh live data and generate signals…")
        main_script = _ROOT / "main.py"
        result = subprocess.run([sys.executable, str(main_script)], cwd=str(_ROOT))
        if result.returncode != 0:
            print(f"WARNING: main.py exited with code {result.returncode}")
    else:
        print()
        print("Tip: run  python main.py  to refresh live data and generate today's signals.")


# ── CLI ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Convert a broker screenshot into positions.csv updates.\n\n"
            "Pipeline: screenshot → Claude vision → CSV → import_snapshot → (optional) main.py"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "image",
        metavar="IMAGE",
        help="Path to the broker screenshot (PNG, JPG, GIF, or WEBP).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would change without modifying positions.csv.",
    )
    parser.add_argument(
        "--close-missing",
        action="store_true",
        help="Mark positions absent from the screenshot as status=closed.",
    )
    parser.add_argument(
        "--run-main",
        action="store_true",
        help="After importing, run main.py to refresh live data and generate signals.",
    )

    args = parser.parse_args()
    image_path = Path(args.image).resolve()

    if not image_path.exists():
        sys.exit(f"ERROR: Image file not found: {image_path}")

    run(
        image_path=image_path,
        dry_run=args.dry_run,
        close_missing=args.close_missing,
        run_main=args.run_main,
    )


if __name__ == "__main__":
    main()
