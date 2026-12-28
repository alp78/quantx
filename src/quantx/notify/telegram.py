"""Telegram digest.

**Notification failure must never stop trading, and must never stop
flattening.** Every send is best-effort: it swallows its own errors and logs
them. A message that does not arrive is an annoyance; an exception raised out of
a notifier and up through a kill switch is a position that stayed open.

The digest is written to be read on a phone, half-awake, in a queue. The first
line says whether anything needs attention; everything else is detail that can
wait until there is a laptop.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx
from loguru import logger

from quantx.execution.cycle import CycleReport

__all__ = ["TelegramNotifier", "format_digest"]

_API = "https://api.telegram.org"

#: Telegram rejects messages above 4096 characters outright, which would turn a
#: bad day with many decisions into no notification at all.
_MAX_LENGTH = 4000


def format_digest(report: CycleReport, *, equity: str | None = None) -> str:
    """One cycle, as a phone-sized summary.

    Leads with the verdict. A digest whose first line is a table is a digest
    nobody reads past.
    """
    needs_attention = not report.ok or report.kill_switch.is_tripped
    head = "⚠️ NEEDS ATTENTION" if needs_attention else "✅ ok"

    lines = [f"{head} — cycle {report.cycle_id}"]
    if equity is not None:
        lines.append(f"equity {equity}")
    lines.append(
        f"{report.kill_switch.state.name} · "
        f"{sum(1 for d in report.decisions if d.fired)} fired / "
        f"{len(report.decisions)} decisions · "
        f"{len(report.submitted)} sent"
    )

    if report.kill_switch.is_tripped:
        lines.append(f"\nkill switch: {report.kill_switch.reason}")

    if report.failed:
        lines.append("\nFAILED:")
        lines += [f"  {key}: {error}" for key, error in report.failed.items()]

    reconciliation = report.reconciliation
    if not reconciliation.ok:
        lines.append("\nreconciliation:")
        for symbol, (expected, actual) in reconciliation.drift.items():
            lines.append(f"  DRIFT {symbol}: journal {expected}, venue {actual}")
        for key in reconciliation.stale:
            lines.append(f"  STALE {key}")

    fired = [d for d in report.decisions if d.fired]
    if fired:
        lines.append("\ntraded:")
        lines += [f"  {d.side.value if d.side else '-'} {d.quantity} {d.symbol}" for d in fired]

    skipped = [d for d in report.decisions if not d.fired]
    if skipped:
        lines.append(f"\nskipped ({len(skipped)}):")
        # Truncated deliberately: the full list is in the log, and a digest that
        # exceeds Telegram's limit is not delivered at all.
        lines += [f"  {d.symbol}: {d.skipped_because}" for d in skipped[:10]]
        if len(skipped) > 10:
            lines.append(f"  ... and {len(skipped) - 10} more, see the log")

    text = "\n".join(lines)
    if len(text) > _MAX_LENGTH:
        text = text[: _MAX_LENGTH - 20] + "\n... truncated"
    return text


@dataclass(slots=True)
class TelegramNotifier:
    """Sends to one chat. Never raises."""

    bot_token: str
    chat_id: str
    timeout: float = 10.0

    def send(self, text: str) -> bool:
        """True if Telegram accepted it. Errors are logged, never raised."""
        if not self.bot_token or not self.chat_id:
            logger.debug("telegram not configured; digest not sent")
            return False
        try:
            response = httpx.post(
                f"{_API}/bot{self.bot_token}/sendMessage",
                json={"chat_id": self.chat_id, "text": text},
                timeout=self.timeout,
            )
            response.raise_for_status()
        except Exception as exc:
            # Deliberately broad. The alternative is a notifier that can take
            # down the thing it is reporting on.
            logger.error("telegram send failed: {}", exc)
            return False
        else:
            return True
