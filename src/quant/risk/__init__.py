"""Position sizing, exposure limits and kill switches.

Standing rule 1 applies here too: pure functions, strictly typed. Sizing is
percent-risk (ATR-based) **and** a percent-of-equity cap, together — the cap is
gap protection, since a stop does not bound a loss across an overnight gap.
"""
