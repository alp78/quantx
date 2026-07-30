"""Alpaca adapter.

Implements :class:`~quant.execution.broker.Broker` against Alpaca's trading
API. Paper by default — going live is an explicit constructor argument, not a
config typo.

**Why Alpaca and not IBKR, at this account size.** A single share of a typical
momentum name can exceed a whole slot of a $200 book, so fractional trading is
not a convenience here, it is the difference between diversifying and holding
one stock. Alpaca supports fractional quantities to nine decimal places with a
$1 minimum; IBKR's per-order commission floor makes small orders uneconomic.

**Three venue constraints shape everything below.**

1. **No bracket or OCO orders on fractional positions.** The venue will not hold
   a stop for us, so stops are evaluated by this process at the close — see
   :class:`~quant.strategies.targets.StopPolicy`. Measured, that turns out to be
   the better policy anyway, so this costs nothing; but it means *no stop order
   is ever submitted here*, and a backtest run with ``RESTING`` describes a
   system this adapter cannot trade.
2. **Fractional orders are day-only.** Nothing rests overnight, so every unfilled
   order is re-decided next cycle rather than lingering. That suits a system
   that re-derives its whole target book daily.
3. **Notional orders cannot be replaced.** This adapter therefore never amends;
   it cancels and lets the next cycle re-decide, which is also the only path the
   journal models.

**Symbols are translated at the boundary.** The rest of the codebase uses
EODHD's ``AAPL.US`` convention because that is what the bars are keyed by;
Alpaca wants ``AAPL``. Doing this conversion anywhere other than here would mean
two conventions leaking into the journal, and a journal whose symbols do not
match the venue's is a reconciliation that can never succeed.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from alpaca.trading.client import TradingClient
from alpaca.trading.enums import OrderSide as VenueSide
from alpaca.trading.enums import QueryOrderStatus, TimeInForce
from alpaca.trading.requests import GetOrdersRequest, LimitOrderRequest, MarketOrderRequest
from loguru import logger

from quant.execution.broker import (
    DuplicateOrderError,
    InsufficientFundsError,
    OrderRejectedError,
)
from quant.types import ClientOrderId, Fill, Order, OrderId, OrderSide, OrderType, Position, Symbol

__all__ = [
    "MAX_FRACTIONAL_DECIMALS",
    "MIN_NOTIONAL",
    "AlpacaBroker",
    "from_venue_symbol",
    "to_venue_symbol",
]

#: Alpaca accepts fractional quantities to this precision.
MAX_FRACTIONAL_DECIMALS = 9

#: Smallest order the venue will accept, in dollars.
MIN_NOTIONAL = Decimal("1.00")

#: The suffix EODHD uses for US listings, which Alpaca does not want.
_US_SUFFIX = ".US"


def to_venue_symbol(symbol: Symbol) -> str:
    """``AAPL.US`` -> ``AAPL``."""
    text = str(symbol)
    return text[: -len(_US_SUFFIX)] if text.endswith(_US_SUFFIX) else text


def from_venue_symbol(ticker: str) -> Symbol:
    """``AAPL`` -> ``AAPL.US``.

    Every symbol this adapter returns goes into the journal and is compared
    against strategy output, so the round trip has to be exact.
    """
    return Symbol(ticker if ticker.endswith(_US_SUFFIX) else f"{ticker}{_US_SUFFIX}")


class _TradingClient(Protocol):
    """The slice of ``alpaca.trading.client.TradingClient`` this adapter uses.

    Declared structurally so the tests can drive a fake venue without a
    network. There is no Alpaca account yet, so this protocol is the only thing
    standing between the adapter and being entirely unverified.
    """

    def get_account(self) -> Any: ...
    def get_all_positions(self) -> Any: ...
    def submit_order(self, order_data: Any) -> Any: ...
    def get_order_by_client_id(self, client_id: str) -> Any: ...
    def cancel_order_by_id(self, order_id: Any) -> None: ...
    def get_orders(self, filter: Any = None) -> Any: ...  # noqa: A002 — the SDK's name
    def get_asset(self, symbol_or_asset_id: str) -> Any: ...


def _decimal(value: Any) -> Decimal:
    """Money from the venue, via ``str``.

    Never ``Decimal(float)``: the SDK hands back floats for some fields, and
    ``Decimal(0.1)`` is 0.1000000000000000055511151231257827. A cent of drift
    per fill is a position that never reconciles.
    """
    return Decimal(str(value)) if value is not None else Decimal(0)


class AlpacaBroker:
    """Alpaca, behind the ``Broker`` protocol."""

    def __init__(
        self,
        api_key: str | None = None,
        secret_key: str | None = None,
        *,
        paper: bool = True,
        client: _TradingClient | None = None,
    ) -> None:
        if client is None:
            if not api_key or not secret_key:
                raise ValueError(
                    "Alpaca needs an api key and secret. Set ALPACA_API_KEY and "
                    "ALPACA_SECRET_KEY in .env — never in code or in a committed file."
                )
            client = TradingClient(api_key=api_key, secret_key=secret_key, paper=paper)
        # Annotated to the protocol on purpose. The SDK's own return types are
        # `Union[Model, Dict[str, Any]]` because it supports a raw-data mode
        # this adapter never enables, and letting that union through would put
        # `dict | model` handling in every accessor below.
        self._client: _TradingClient = client
        self._paper = paper
        # Never store the secret on the instance. It is needed once, by the SDK.
        logger.info("alpaca broker ready ({})", "paper" if paper else "LIVE")

    @property
    def name(self) -> str:
        return "alpaca-paper" if self._paper else "alpaca-live"

    # -- account ----------------------------------------------------------

    def get_positions(self) -> dict[Symbol, Position]:
        positions: dict[Symbol, Position] = {}
        for raw in self._client.get_all_positions():
            quantity = _decimal(raw.qty)
            if quantity == 0:
                continue
            symbol = from_venue_symbol(str(raw.symbol))
            positions[symbol] = Position(
                symbol=symbol,
                quantity=quantity,
                avg_price=_decimal(raw.avg_entry_price),
            )
        return positions

    def get_equity(self) -> Decimal:
        return _decimal(self._client.get_account().equity)

    def get_cash(self) -> Decimal:
        return _decimal(self._client.get_account().cash)

    def is_fractionable(self, symbol: Symbol) -> bool:
        """Whether the venue will trade a fraction of this asset.

        Checked before sizing rather than discovered on a rejection: an order
        for 0.4 shares of a non-fractionable asset is refused, and a refusal on
        a gap-up day is a missed entry the system will not retry.
        """
        asset = self._client.get_asset(to_venue_symbol(symbol))
        return bool(getattr(asset, "fractionable", False))

    # -- orders -----------------------------------------------------------

    def submit(self, order: Order) -> OrderId:
        """Submit, idempotently on ``client_order_id`` (standing rule 6)."""
        existing = self._find_order(order.client_order_id)
        if existing is not None:
            self._assert_same_terms(order, existing)
            logger.info(
                "{} already at the venue as {} — not resent", order.client_order_id, existing.id
            )
            return OrderId(str(existing.id))

        request = self._build_request(order)
        try:
            placed = self._client.submit_order(order_data=request)
        except Exception as exc:
            message = str(exc)
            # The venue answered "no". Anything else is an unknown outcome and
            # must propagate, so the cycle can journal it as UNKNOWN and ask
            # again rather than assume the order never landed.
            if "insufficient" in message.lower() or "buying power" in message.lower():
                raise InsufficientFundsError(message) from exc
            if _is_rejection(exc):
                raise OrderRejectedError(message) from exc
            raise

        logger.info(
            "submitted {} {} {} as {}",
            order.side.value,
            order.quantity,
            order.symbol,
            placed.id,
        )
        return OrderId(str(placed.id))

    def cancel(self, order_id: OrderId) -> None:
        self._client.cancel_order_by_id(str(order_id))

    def get_order_id(self, client_order_id: ClientOrderId) -> OrderId | None:
        found = self._find_order(client_order_id)
        return None if found is None else OrderId(str(found.id))

    def get_fills(self, since: datetime) -> list[Fill]:
        """Filled quantity per order since ``since``.

        Alpaca reports an order's cumulative fill rather than each partial
        execution, so this returns at most one :class:`Fill` per order. That is
        enough: the journal keys fills on identity and derives quantity, so a
        re-reported fill is idempotent rather than additive.
        """
        orders = self._client.get_orders(
            filter=GetOrdersRequest(status=QueryOrderStatus.CLOSED, after=since)
        )

        fills: list[Fill] = []
        for raw in orders:
            quantity = _decimal(raw.filled_qty)
            if quantity <= 0 or raw.filled_avg_price is None:
                continue
            fills.append(
                Fill(
                    order_id=OrderId(str(raw.id)),
                    client_order_id=ClientOrderId(str(raw.client_order_id)),
                    symbol=from_venue_symbol(str(raw.symbol)),
                    side=OrderSide.BUY if str(raw.side).lower().endswith("buy") else OrderSide.SELL,
                    quantity=quantity,
                    price=_decimal(raw.filled_avg_price),
                    # Equities are commission-free at Alpaca. Regulatory fees on
                    # sales are billed monthly, not per fill, so there is no
                    # per-fill number to report and inventing one would be worse
                    # than zero.
                    fee=Decimal(0),
                    timestamp=raw.filled_at or raw.updated_at,
                )
            )
        return fills

    # -- internals --------------------------------------------------------

    def _find_order(self, client_order_id: ClientOrderId) -> Any | None:
        try:
            return self._client.get_order_by_client_id(str(client_order_id))
        except Exception as exc:
            if _is_not_found(exc):
                return None
            raise

    @staticmethod
    def _assert_same_terms(order: Order, existing: Any) -> None:
        """A reused id must mean the same order, or id derivation is broken."""
        same_symbol = from_venue_symbol(str(existing.symbol)) == order.symbol
        same_side = str(existing.side).lower().endswith(order.side.value.lower())
        same_quantity = _decimal(existing.qty) == order.quantity
        if not (same_symbol and same_side and same_quantity):
            raise DuplicateOrderError(
                f"{order.client_order_id} exists at the venue as "
                f"{existing.side} {existing.qty} {existing.symbol}, but this order is "
                f"{order.side.value} {order.quantity} {order.symbol}"
            )

    def _build_request(self, order: Order) -> Any:
        if order.quantity <= 0:
            raise ValueError(f"quantity must be positive, got {order.quantity}")

        quantity = round(order.quantity, MAX_FRACTIONAL_DECIMALS)
        common: dict[str, Any] = {
            "symbol": to_venue_symbol(order.symbol),
            "qty": float(quantity),
            "side": VenueSide.BUY if order.side is OrderSide.BUY else VenueSide.SELL,
            # Day only. Fractional orders reject anything else, and nothing here
            # wants to rest overnight: the whole target book is re-derived daily.
            "time_in_force": TimeInForce.DAY,
            "client_order_id": str(order.client_order_id),
        }

        if order.order_type is OrderType.LIMIT:
            if order.limit_price is None:
                raise ValueError(f"{order.client_order_id}: limit order without a limit price")
            return LimitOrderRequest(limit_price=float(order.limit_price), **common)
        return MarketOrderRequest(**common)


def _status_of(exc: Exception) -> int | None:
    for attribute in ("status_code", "code"):
        value = getattr(exc, attribute, None)
        if isinstance(value, int):
            return value
    return None


def _is_not_found(exc: Exception) -> bool:
    return _status_of(exc) == 404 or "not found" in str(exc).lower()


def _is_rejection(exc: Exception) -> bool:
    """A 4xx is the venue saying no. A 5xx or a timeout says nothing at all."""
    status = _status_of(exc)
    return status is not None and 400 <= status < 500
