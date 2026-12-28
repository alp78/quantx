"""QuantX — a small automated trend-following system.

Module boundaries (standing rule 1): ``strategies`` and ``risk`` contain pure
functions with no I/O and full type annotations, checked strictly by pyright.
Those two are where a bug costs money; everything else costs time.
"""

__version__ = "0.3.0"
