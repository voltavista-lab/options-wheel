"""Flask dashboard for wheel-pilot."""
from __future__ import annotations

import csv
import glob
import json
import os
import subprocess
import sys
from pathlib import Path

from flask import Flask, jsonify, abort

app = Flask(__name__)

_BASE_DIR = os.path.dirname(os.path.dirname(__file__))
_REPORTS_DIR = os.path.join(_BASE_DIR, "reports")
_STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


def _list_report_dates() -> list[str]:
    pattern = os.path.join(_REPORTS_DIR, "????-??-??.json")
    paths = sorted(glob.glob(pattern))
    return [Path(p).stem for p in paths]


def _read_report(date_str: str) -> dict:
    path = os.path.join(_REPORTS_DIR, f"{date_str}.json")
    if not os.path.exists(path):
        abort(404, description=f"Report not found: {date_str}")
    with open(path) as f:
        return json.load(f)


@app.route("/")
def index():
    index_path = os.path.join(_STATIC_DIR, "index.html")
    if os.path.exists(index_path):
        with open(index_path) as f:
            return f.read(), 200, {"Content-Type": "text/html"}
    return "<h1>Wheel-Pilot Dashboard</h1><p>No static/index.html found.</p>", 200


@app.route("/api/latest")
def api_latest():
    dates = _list_report_dates()
    if not dates:
        return jsonify({"error": "No reports found"}), 404
    return jsonify(_read_report(dates[-1]))


@app.route("/api/history")
def api_history():
    return jsonify({"dates": _list_report_dates()})


@app.route("/api/report/<date>")
def api_report(date: str):
    return jsonify(_read_report(date))


@app.route("/api/backtest/<ticker>")
def api_backtest(ticker: str):
    csv_path = os.path.join(_REPORTS_DIR, f"backtest_{ticker.upper()}.csv")
    if not os.path.exists(csv_path):
        return jsonify({"error": f"No backtest found for {ticker}"}), 404
    rows = []
    with open(csv_path, newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(row)
    return jsonify(rows)


@app.route("/api/run", methods=["POST"])
def api_run():
    main_py = os.path.join(_BASE_DIR, "main.py")
    try:
        result = subprocess.run(
            [sys.executable, main_py],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=_BASE_DIR,
        )
        return jsonify({
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
        })
    except subprocess.TimeoutExpired:
        return jsonify({"error": "main.py timed out"}), 504
    except Exception as e:
        return jsonify({"error": str(e)}), 500


if __name__ == "__main__":
    app.run(port=5050, debug=True)
