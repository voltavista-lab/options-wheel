"""conftest.py — ensure wheel-pilot package root is importable for all tests."""
import sys
import os

# Add the wheel-pilot root to sys.path so imports like
# `from analytics.greeks import bs_put` work without editable installs.
_ROOT = os.path.dirname(os.path.dirname(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
