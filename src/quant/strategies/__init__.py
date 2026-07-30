"""Trading strategies.

Standing rule 1: everything here is a **pure function** — ``(bars, params) ->
signals`` — with no I/O and full type annotations, checked strictly by pyright.
That is what lets identical code run in backtest and live, which is the only
basis for trusting that what you tested is what you are running.
"""
