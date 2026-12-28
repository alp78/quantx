"""Position sizing, exposure limits and kill switches.

Standing rule 1 applies here: pure functions, strictly typed. Sizing is
percent-risk (ATR-based) **and** a percent-of-equity cap, together — the cap is
gap protection, since a stop does not bound a loss across an overnight gap.
"""

from quantx.risk.kill_switch import (
    KillSwitch,
    KillSwitchState,
    TradingState,
    current_drawdown,
)
from quantx.risk.sizing import atr, position_size, stop_from_atr, true_range

__all__ = [
    "KillSwitch",
    "KillSwitchState",
    "TradingState",
    "atr",
    "current_drawdown",
    "position_size",
    "stop_from_atr",
    "true_range",
]
