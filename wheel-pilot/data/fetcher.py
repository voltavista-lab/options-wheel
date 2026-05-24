"""Market data fetcher using yfinance."""
from __future__ import annotations

import csv
import math
import os
from datetime import datetime, date, timedelta
from typing import List, Optional

import numpy as np
import pandas as pd
import yfinance as yf

from .models import Position
from analytics.greeks import bs_put


class MarketDataFetcher:
    """Fetches market data and manages position persistence."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._positions_file = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            cfg.get("positions_file", "positions.csv"),
        )

    # ── Spot / History ────────────────────────────────────────────────────────

    def get_spot(self, ticker: str) -> float:
        """Return current price via yfinance fast_info."""
        try:
            t = yf.Ticker(ticker)
            price = t.fast_info.get("lastPrice") or t.fast_info.get("last_price")
            if price and price > 0:
                return float(price)
            hist = t.history(period="1d")
            if not hist.empty:
                return float(hist["Close"].iloc[-1])
        except Exception:
            pass
        return 0.0

    def get_history(self, ticker: str, lookback: int = 365) -> pd.Series:
        """Return adjusted close prices for the past `lookback` days."""
        end = datetime.today()
        start = end - timedelta(days=lookback + 30)
        try:
            t = yf.Ticker(ticker)
            hist = t.history(start=start.strftime("%Y-%m-%d"), end=end.strftime("%Y-%m-%d"))
            if hist.empty:
                return pd.Series(dtype=float)
            closes = hist["Close"].dropna()
            return closes.tail(lookback)
        except Exception:
            return pd.Series(dtype=float)

    # ── Option Chain ──────────────────────────────────────────────────────────

    def get_option_chain(
        self,
        ticker: str,
        dte_min: int = 14,
        dte_max: int = 65,
    ) -> Optional[pd.DataFrame]:
        """Return normalised option chain DataFrame."""
        try:
            t = yf.Ticker(ticker)
            spot = self.get_spot(ticker)
            if spot <= 0:
                return None

            today = date.today()
            rows = []
            for exp_str in t.options:
                exp_date = datetime.strptime(exp_str, "%Y-%m-%d").date()
                dte = (exp_date - today).days
                if not (dte_min <= dte <= dte_max):
                    continue
                try:
                    chain = t.option_chain(exp_str)
                except Exception:
                    continue

                for opt_type, df in [("call", chain.calls), ("put", chain.puts)]:
                    if df is None or df.empty:
                        continue
                    for _, row in df.iterrows():
                        bid = float(row.get("bid", 0) or 0)
                        ask = float(row.get("ask", 0) or 0)
                        last = float(row.get("lastPrice", 0) or 0)
                        iv = float(row.get("impliedVolatility", 0) or 0)
                        delta = float(row.get("delta", float("nan")) if "delta" in row else float("nan"))
                        gamma = float(row.get("gamma", float("nan")) if "gamma" in row else float("nan"))
                        theta = float(row.get("theta", float("nan")) if "theta" in row else float("nan"))
                        vega = float(row.get("vega", float("nan")) if "vega" in row else float("nan"))
                        strike = float(row["strike"])

                        # BS fallback if Greeks missing
                        if math.isnan(delta) or iv <= 0:
                            T = dte / 365.0
                            sigma = iv if iv > 0 else 0.30
                            try:
                                if opt_type == "put":
                                    g = bs_put(spot, strike, T, 0.045, sigma)
                                    delta = g.delta
                                    gamma = g.gamma
                                    theta = g.theta
                                    vega = g.vega
                                else:
                                    # call delta ≈ 1 + put_delta for same strike
                                    g = bs_put(spot, strike, T, 0.045, sigma)
                                    delta = 1.0 + g.delta  # put-call delta relation
                                    gamma = g.gamma
                                    theta = g.theta
                                    vega = g.vega
                            except Exception:
                                delta = gamma = theta = vega = 0.0

                        rows.append(
                            {
                                "ticker": ticker,
                                "option_type": opt_type,
                                "strike": strike,
                                "expiry": exp_str,
                                "dte": dte,
                                "bid": bid,
                                "ask": ask,
                                "last": last,
                                "volume": int(row.get("volume", 0) or 0),
                                "open_interest": int(row.get("openInterest", 0) or 0),
                                "impliedVolatility": iv,
                                "delta": delta,
                                "gamma": gamma,
                                "theta": theta,
                                "vega": vega,
                            }
                        )

            if not rows:
                return None
            return pd.DataFrame(rows)
        except Exception:
            return None

    # ── Position I/O ─────────────────────────────────────────────────────────

    def load_positions(self) -> List[Position]:
        """Load positions from CSV."""
        positions = []
        if not os.path.exists(self._positions_file):
            return positions
        with open(self._positions_file, newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                try:
                    strike = float(row["strike"]) if row["strike"] else None
                    expiry = row["expiry"] if row["expiry"] else None
                    pos = Position(
                        position_id=row["position_id"],
                        ticker=row["ticker"],
                        option_type=row["option_type"],
                        strike=strike,
                        expiry=expiry,
                        contracts=float(row["contracts"]),
                        entry_premium=float(row["entry_premium"]),
                        entry_date=row["entry_date"],
                        current_premium=float(row.get("current_premium", 0) or 0),
                        current_delta=float(row.get("current_delta", 0) or 0),
                        current_iv=float(row.get("current_iv", 0) or 0),
                        dte=int(float(row.get("dte", 0) or 0)),
                        unrealized_pnl=float(row.get("unrealized_pnl", 0) or 0),
                        status=row.get("status", "open"),
                    )
                    positions.append(pos)
                except (ValueError, KeyError):
                    continue
        return positions

    def refresh_positions(self, positions: List[Position]) -> List[Position]:
        """Update current_premium, current_delta, dte, unrealized_pnl from live chain."""
        for pos in positions:
            if pos.option_type == "shares" or pos.status != "open":
                continue
            if not pos.expiry or not pos.strike:
                continue
            try:
                chain_df = self.get_option_chain(pos.ticker, dte_min=0, dte_max=120)
                if chain_df is None or chain_df.empty:
                    continue
                mask = (
                    (chain_df["option_type"] == pos.option_type)
                    & (chain_df["strike"].round(2) == round(pos.strike, 2))
                    & (chain_df["expiry"] == pos.expiry)
                )
                matched = chain_df[mask]
                if matched.empty:
                    continue
                row = matched.iloc[0]
                mid = (row["bid"] + row["ask"]) / 2.0
                pos.current_premium = mid
                pos.current_delta = row["delta"]
                pos.current_iv = row["impliedVolatility"]
                pos.dte = row["dte"]
                # P&L for short option: entry_premium - current_premium (positive = profit)
                pnl_per_contract = (pos.entry_premium - mid) * 100
                pos.unrealized_pnl = pnl_per_contract * pos.n_contracts
            except Exception:
                continue
        return positions

    def save_positions(self, positions: List[Position]) -> None:
        """Write positions back to CSV."""
        fieldnames = [
            "position_id", "ticker", "option_type", "strike", "expiry",
            "contracts", "entry_premium", "entry_date", "current_premium",
            "current_delta", "current_iv", "dte", "unrealized_pnl", "status",
        ]
        with open(self._positions_file, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for pos in positions:
                writer.writerow(
                    {
                        "position_id": pos.position_id,
                        "ticker": pos.ticker,
                        "option_type": pos.option_type,
                        "strike": pos.strike if pos.strike is not None else "",
                        "expiry": pos.expiry if pos.expiry is not None else "",
                        "contracts": pos.contracts,
                        "entry_premium": pos.entry_premium,
                        "entry_date": pos.entry_date,
                        "current_premium": pos.current_premium,
                        "current_delta": pos.current_delta,
                        "current_iv": pos.current_iv,
                        "dte": pos.dte,
                        "unrealized_pnl": pos.unrealized_pnl,
                        "status": pos.status,
                    }
                )

    def get_portfolio_value(self) -> float:
        """Return account size from config."""
        return float(self.cfg.get("account_size_usd", 10000))
