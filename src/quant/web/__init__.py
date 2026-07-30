"""The dashboard.

Read-only by construction — see :mod:`quant.web.queries`. Nothing in this
package constructs a :class:`~quant.execution.broker.Broker` or an
:class:`~quant.execution.journal.OrderJournal`, so there is no code path from a
web request to an order.
"""

from __future__ import annotations
