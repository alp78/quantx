"""Outbound notifications. Nothing here may raise into the trading path."""

from quantx.notify.telegram import TelegramNotifier, format_digest

__all__ = ["TelegramNotifier", "format_digest"]
