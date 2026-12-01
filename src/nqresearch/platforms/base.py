"""Interfaces and HTTP transport shared by the dashboard's platform adapters."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.client import HTTPException
import json
from ssl import SSLContext
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener


class PlatformError(Exception):
    """A platform error with a message safe to display in the local dashboard."""


class OrderRejected(PlatformError):
    """The platform rejected an order or a preflight check prevented submission."""


class OrderUncertain(PlatformError):
    """An order may have reached the platform even though its result is unknown."""


class TransportError(PlatformError):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class Snapshot:
    account: str
    mode: str
    instrument: str
    balance: float | None = None
    currency: str | None = None
    position: float | None = None
    gross_position: float | None = None
    pending_orders: int | None = None
    can_trade: bool = False
    note: str = ""
    can_manage: bool = False
    working_order_ids: tuple[str, ...] = ()
    tick_size: float | None = None
    tick_value: float | None = None
    symbol: str | None = None
    instrument_name: str | None = None
    cancelable_working_order_ids: tuple[str, ...] = ()
    contract_pending_orders: int | None = None
    working_buy_quantity: int | None = None
    working_sell_quantity: int | None = None
    position_id: str | None = None
    position_timestamp: str | None = None
    average_price: float | None = None
    account_id: str | None = None


@dataclass(frozen=True, slots=True)
class MarketOrder:
    request_id: str
    side: str
    quantity: int
    expected_position: int | None = None
    kind: str = "market"
    price: float | None = None
    stop_loss_ticks: int | None = None
    take_profit_ticks: int | None = None


@dataclass(frozen=True, slots=True)
class Receipt:
    order_id: str | None
    status: str
    message: str = ""


class Platform(Protocol):
    key: str

    def snapshot(self) -> Snapshot: ...

    def submit(self, order: MarketOrder, authorize: Callable[[], None]) -> Receipt: ...


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_json(
    url: str, *, method: str = "GET", headers: Mapping[str, str] | None = None,
    payload: Any = None, context: SSLContext | None = None, timeout: float = 8,
) -> Any:
    """Read a single bounded HTTPS response without retries or redirects."""
    if not url.startswith("https://"):
        raise TransportError("Platform HTTP requests require HTTPS.")
    request_headers = dict(headers or {})
    request_headers["Accept"] = "application/json"
    body = None
    if payload is not None:
        request_headers["Content-Type"] = "application/json"
        body = json.dumps(payload, allow_nan=False).encode("utf-8")
    request = Request(url, data=body, headers=request_headers, method=method)
    # Credentials go directly to the pinned destination, even when a proxy is configured.
    opener = build_opener(ProxyHandler({}), _NoRedirect(), HTTPSHandler(context=context))
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(8 * 1024 * 1024 + 1)
    except HTTPError as exc:
        status = exc.code
        exc.close()
        raise TransportError(f"Platform endpoint returned HTTP {status}.", status) from None
    except (URLError, HTTPException, OSError, TimeoutError):
        raise TransportError("Platform endpoint could not be reached or timed out.") from None
    if len(raw) > 8 * 1024 * 1024:
        raise TransportError("Platform response exceeded the size limit.")
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError):
        raise TransportError("Platform response was not valid JSON.") from None
