"""Daily markdown + JSON report generator."""
from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from typing import Any, Dict, List

from data.models import EntrySignal, ExitSignal, RollSignal, Position
from analytics.vol_regime import Regime


_REGIME_EMOJI = {
    "WAIT": "\u23f8\ufe0f",
    "STANDARD": "\U0001f7e2",
    "AGGRESSIVE": "\U0001f7e1",
    "SELL_VOL": "\U0001f534",
}


class DailyReport:
    """Builds daily HTML-free Markdown and JSON reports."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._report_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "reports")
        os.makedirs(self._report_dir, exist_ok=True)

    def build(
        self,
        signals: list,
        positions: List[Position],
        regime_map: Dict[str, Any],
        portfolio_value: float,
    ) -> Path:
        """Build report and return path to the markdown file."""
        today = date.today().isoformat()
        md_path = Path(self._report_dir) / f"{today}.md"
        json_path = Path(self._report_dir) / f"{today}.json"

        # Split signals
        critical = [s for s in signals if getattr(s, "urgency", "") == "critical"]
        urgent = [s for s in signals if getattr(s, "urgency", "") == "urgent"]
        roll_exit = [
            s for s in signals
            if getattr(s, "signal_type", "") in ("ROLL", "EXIT")
            and getattr(s, "urgency", "") not in ("critical", "urgent")
        ]
        entries = [s for s in signals if getattr(s, "signal_type", "") == "ENTRY"]

        # Build Markdown
        lines = []

        # 1. Header
        lines += [
            f"# Wheel-Pilot Daily Report — {today}",
            "",
            f"**Portfolio Value:** ${portfolio_value:,.2f}",
            "",
        ]

        # 2. Regime map table
        lines += ["## Regime Map", ""]
        lines += ["| Ticker | Regime | IV Rank | HV20 | Spot |"]
        lines += ["|--------|--------|---------|------|------|"]
        for ticker, info in sorted(regime_map.items()):
            regime = info.get("regime", "WAIT")
            regime_str = regime.value if isinstance(regime, Regime) else str(regime)
            emoji = _REGIME_EMOJI.get(regime_str, "")
            iv_rank = info.get("iv_rank", 0)
            hv20 = info.get("hv20", 0)
            spot = info.get("spot", 0)
            lines.append(
                f"| {ticker} | {emoji} {regime_str} | {iv_rank:.2f} | {hv20:.1%} | ${spot:.2f} |"
            )
        lines.append("")

        # 3. Critical signals
        if critical:
            lines += [
                "## 🚨 CRITICAL — Immediate Action Required",
                "",
                "```",
            ]
            for sig in critical:
                lines.append(self._format_signal(sig))
            lines += ["```", ""]
        else:
            lines += ["## 🚨 CRITICAL", "", "_No critical signals._", ""]

        # 4. Urgent signals
        if urgent:
            lines += ["## ⚠️ URGENT", ""]
            for sig in urgent:
                lines.append(f"- **[{sig.ticker}]** {sig.reason}")
            lines.append("")
        else:
            lines += ["## ⚠️ URGENT", "", "_No urgent signals._", ""]

        # 5. Roll/Exit signals
        if roll_exit:
            lines += ["## Roll / Exit Signals", ""]
            for sig in roll_exit:
                lines.append(f"- **[{sig.ticker}]** `{getattr(sig, 'action', '')}` — {sig.reason}")
            lines.append("")
        else:
            lines += ["## Roll / Exit Signals", "", "_No roll/exit signals._", ""]

        # 6. Entry opportunities
        if entries:
            lines += ["## New Entry Opportunities", ""]
            lines += ["| Ticker | Strike | Expiry | DTE | Contracts | Premium | Delta | IV | Score |"]
            lines += ["|--------|--------|--------|-----|-----------|---------|-------|----|-------|"]
            for sig in sorted(entries, key=lambda s: s.score, reverse=True):
                lines.append(
                    f"| {sig.ticker} | {sig.strike:.2f} | {sig.expiry} | {sig.dte} "
                    f"| {sig.contracts} | {sig.premium:.2f} | {sig.delta:.2f} "
                    f"| {sig.iv:.0%} | {sig.score:.3f} |"
                )
            lines.append("")
        else:
            lines += ["## New Entry Opportunities", "", "_No entries today._", ""]

        # 7. Open positions table
        lines += ["## Open Positions", ""]
        lines += ["| Ticker | Strike | Type | DTE | Delta | Entry | P&L | Status | Health |"]
        lines += ["|--------|--------|------|-----|-------|-------|-----|--------|--------|"]
        for pos in positions:
            if pos.status != "open":
                continue
            strike_str = f"{pos.strike:.2f}" if pos.strike else "—"
            dte_str = str(pos.dte) if pos.option_type != "shares" else "—"
            delta_str = f"{pos.current_delta:.2f}" if pos.option_type != "shares" else "1.00"
            pnl_str = f"${pos.unrealized_pnl:+.2f}"
            lines.append(
                f"| {pos.ticker} | {strike_str} | {pos.option_type} | {dte_str} "
                f"| {delta_str} | ${pos.entry_premium:.2f} | {pnl_str} "
                f"| {pos.status} | {pos.health} |"
            )
        lines.append("")

        md_content = "\n".join(lines)
        md_path.write_text(md_content, encoding="utf-8")

        # JSON data
        json_data = {
            "date": today,
            "portfolio_value": portfolio_value,
            "regime_map": {
                ticker: {
                    **{k: (v.value if isinstance(v, Regime) else v) for k, v in info.items()}
                }
                for ticker, info in regime_map.items()
            },
            "critical_signals": [self._signal_to_dict(s) for s in critical],
            "urgent_signals": [self._signal_to_dict(s) for s in urgent],
            "roll_exit_signals": [self._signal_to_dict(s) for s in roll_exit],
            "entry_signals": [self._signal_to_dict(s) for s in entries],
            "positions": [self._pos_to_dict(p) for p in positions if p.status == "open"],
        }
        json_path.write_text(json.dumps(json_data, indent=2, default=str), encoding="utf-8")

        return md_path

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _format_signal(self, sig) -> str:
        action = getattr(sig, "action", "SIGNAL")
        return f"[{sig.ticker}] {action}: {sig.reason}"

    def _signal_to_dict(self, sig) -> dict:
        return {k: v for k, v in sig.__dict__.items()}

    def _pos_to_dict(self, pos: Position) -> dict:
        return {
            "position_id": pos.position_id,
            "ticker": pos.ticker,
            "option_type": pos.option_type,
            "strike": pos.strike,
            "expiry": pos.expiry,
            "contracts": pos.contracts,
            "entry_premium": pos.entry_premium,
            "entry_date": pos.entry_date,
            "current_premium": pos.current_premium,
            "current_delta": pos.current_delta,
            "current_iv": pos.current_iv,
            "dte": pos.dte,
            "unrealized_pnl": pos.unrealized_pnl,
            "status": pos.status,
            "health": pos.health,
            "pnl_pct": pos.pnl_as_pct_of_max,
            "loss_multiplier": pos.loss_multiplier,
        }
