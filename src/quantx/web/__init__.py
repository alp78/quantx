"""The dashboard.

Read-only by construction — see :mod:`quantx.web.queries`. Nothing in this
package constructs a :class:`~quantx.execution.broker.Broker` or an
:class:`~quantx.execution.journal.OrderJournal`, so there is no code path from a
web request to an order.
"""

from __future__ import annotations
