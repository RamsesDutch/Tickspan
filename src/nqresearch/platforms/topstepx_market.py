"""Read-only TopstepX market quotes and trades over one SignalR WebSocket."""

from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from math import isfinite
from ssl import CERT_REQUIRED
from threading import Event
from time import monotonic
from urllib.parse import urlencode

from .base import PlatformError
from .topstepx import contract_symbol

MARKET_HUB = "wss://rtc.topstepx.com/hubs/market"
USER_HUB = "wss://rtc.topstepx.com/hubs/user"
_RECORD = "\x1e"
_READ_SECONDS = 1.0
_IDLE_SECONDS = 40.0
_PING_SECONDS = 12.0
_HANDSHAKE_SECONDS = 10.0
_SUBSCRIPTION_SECONDS = 15.0
_MAX_FRAME = 1024 * 1024
_SUBSCRIPTION_ID = "quotes"
_TRADE_SUBSCRIPTION_ID = "trades"


class MarketUnavailable(PlatformError):
    """The optional market transport is unavailable on this installation."""


class MarketAuthenticationError(PlatformError):
    """TopstepX denied the market WebSocket authorization."""


class MarketConnectionError(PlatformError):
    """The market transport was interrupted and may be retried."""


@dataclass(frozen=True, slots=True)
class MarketQuote:
    contract_id: str
    bid: float | None
    ask: float | None
    last: float | None
    timestamp: datetime | None


@dataclass(frozen=True, slots=True)
class MarketTrade:
    contract_id: str
    price: float
    volume: int
    timestamp: datetime


def _connect(token: str, *, hub: str = MARKET_HUB):
    if hub not in (MARKET_HUB, USER_HUB):
        raise PlatformError("Unknown TopstepX SignalR hub.")
    try:
        from websocket import WebSocketBadStatusException, WebSocketTimeoutException, create_connection
    except ImportError:
        raise MarketUnavailable('Install the market transport with pip install ".[topstepx]".') from None

    url = hub + "?" + urlencode({"access_token": token})
    try:
        socket = create_connection(
            url, timeout=8.0, redirect_limit=0, suppress_origin=True,
            sslopt={"cert_reqs": CERT_REQUIRED, "check_hostname": True},
            http_no_proxy=["rtc.topstepx.com"],
        )
    except WebSocketBadStatusException as exc:
        if exc.status_code in {401, 403}:
            raise MarketAuthenticationError("TopstepX rejected the market data authorization.") from None
        if exc.status_code in {408, 429, 500, 502, 503, 504}:
            raise MarketConnectionError("TopstepX market data is temporarily unavailable.") from None
        raise PlatformError("TopstepX did not accept the market data connection.") from None
    except Exception:
        raise MarketConnectionError("Could not reach the TopstepX market data connection.") from None
    try:
        upgraded = socket.getstatus() == 101
    except Exception:
        upgraded = False
    if not upgraded:
        _close(socket)
        raise PlatformError("TopstepX did not accept the market data upgrade.")
    return socket, WebSocketTimeoutException


def _close(socket) -> None:
    try:
        socket.close(timeout=0.3)
    except Exception:
        pass


def _send(socket, message: dict) -> None:
    try:
        socket.send(json.dumps(message, separators=(",", ":")) + _RECORD)
    except Exception:
        raise MarketConnectionError("The TopstepX market connection closed while sending a message.") from None


class _Records:
    def __init__(self) -> None:
        self.partial = ""
        self.ready = deque()

    def feed(self, data: str) -> None:
        if not isinstance(data, str) or len(self.partial) + len(data) > _MAX_FRAME:
            raise PlatformError("TopstepX returned an invalid market data frame.")
        *records, self.partial = (self.partial + data).split(_RECORD)
        for record in records:
            try:
                message = json.loads(record)
            except (ValueError, RecursionError):
                raise PlatformError("TopstepX returned malformed SignalR data.") from None
            if not isinstance(message, dict):
                raise PlatformError("TopstepX returned an invalid SignalR message.")
            self.ready.append(message)


def _price(value: object) -> float | None:
    if type(value) not in (float, int) or not 0 < value < 1e9 or not isfinite(value):
        return None
    return float(value)


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is not None:
            return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    return None


def _event_data(message: dict, contract_id: str, target: str) -> object:
    if message.get("type") != 1 or message.get("target") != target:
        return None
    args = message.get("arguments")
    if not isinstance(args, list) or len(args) != 2 or args[0] != contract_id:
        return None
    return args[1]


def _quote(message: dict, contract_id: str, symbol: str) -> MarketQuote | None:
    data = _event_data(message, contract_id, "GatewayQuote")
    if not isinstance(data, dict) or data.get("symbol", symbol) != symbol:
        return None
    stamp = data.get("timestamp")
    if stamp is None:
        stamp = data.get("lastUpdated")
    timestamp = _timestamp(stamp)
    if stamp is not None and timestamp is None:
        return None
    bid, ask, last = (_price(data.get(key)) for key in ("bestBid", "bestAsk", "lastPrice"))
    if bid is None and ask is None and last is None:
        return None
    return MarketQuote(contract_id, bid, ask, last, timestamp)


def _trades(message: dict, contract_id: str, symbol: str) -> Iterator[MarketTrade]:
    data = _event_data(message, contract_id, "GatewayTrade")
    rows = data if isinstance(data, list) else (data,)
    for row in rows:
        if not isinstance(row, dict) or row.get("symbolId", symbol) != symbol:
            continue
        price = _price(row.get("price"))
        volume = row.get("volume")
        timestamp = _timestamp(row.get("timestamp"))
        if (price is not None and timestamp is not None and type(volume) in (int, float)
                and 0 < volume < 1e9 and volume == int(volume)):
            yield MarketTrade(contract_id, price, int(volume), timestamp)


def _receive(socket, timeout_error: type[Exception], stop: Event) -> str | None:
    try:
        raw = socket.recv()
    except timeout_error:
        return None
    except Exception:
        if stop.is_set():
            return None
        raise MarketConnectionError("The TopstepX market data connection was interrupted.") from None
    if raw == "":
        if stop.is_set():
            return None
        raise MarketConnectionError("TopstepX closed the market data connection.")
    return raw


def stream_quotes(
    token: str,
    contract_id: str,
    on_quote: Callable[[MarketQuote], None],
    stop: Event,
    *,
    on_ready: Callable[[], None] | None = None,
    on_trade: Callable[[MarketTrade], None] | None = None,
    on_trade_unavailable: Callable[[], None] | None = None,
) -> None:
    """Subscribe to one verified futures contract until stopped or disconnected."""
    symbol = contract_symbol(contract_id)
    if symbol is None:
        raise PlatformError("Select an active futures contract for TopstepX market data.")
    if (not isinstance(token, str) or not token or len(token) > 8192
            or any(not 33 <= ord(char) <= 126 for char in token)):
        raise MarketAuthenticationError("A valid TopstepX market data session is required.")
    if stop.is_set():
        return

    socket, timeout_error = _connect(token)
    try:
        try:
            socket.settimeout(_READ_SECONDS)
        except Exception:
            raise PlatformError("The TopstepX market data connection is unavailable.") from None
        if stop.is_set():
            return
        records = _Records()
        _send(socket, {"protocol": "json", "version": 1})
        deadline = monotonic() + _HANDSHAKE_SECONDS
        while not records.ready and not stop.is_set():
            if monotonic() >= deadline:
                raise MarketConnectionError("TopstepX did not complete the market data handshake.")
            raw = _receive(socket, timeout_error, stop)
            if raw is not None:
                records.feed(raw)
        if stop.is_set():
            return
        response = records.ready.popleft()
        if "error" in response or "type" in response:
            raise PlatformError("TopstepX rejected the SignalR market data handshake.")

        _send(socket, {
            "type": 1, "invocationId": _SUBSCRIPTION_ID,
            "target": "SubscribeContractQuotes", "arguments": [contract_id],
        })
        if on_trade is not None:
            _send(socket, {
                "type": 1, "invocationId": _TRADE_SUBSCRIPTION_ID,
                "target": "SubscribeContractTrades", "arguments": [contract_id],
            })
        last_receive = monotonic()
        subscribe_deadline = last_receive + _SUBSCRIPTION_SECONDS
        next_ping = last_receive + _PING_SECONDS
        ready = False
        trades_confirmed = on_trade is None
        while not stop.is_set():
            if records.ready:
                message = records.ready.popleft()
                message_type = message.get("type")
                if type(message_type) is not int:
                    raise PlatformError("TopstepX returned an invalid SignalR market event.")
                last_receive = monotonic()
                if message_type == 7:
                    error = MarketConnectionError if message.get("allowReconnect") is True else PlatformError
                    raise error("TopstepX closed the SignalR market feed.")
                completion = message_type == 3 and message.get("invocationId") == _SUBSCRIPTION_ID
                if completion and "error" in message:
                    raise PlatformError("TopstepX declined quotes for the selected contract.")
                quote = _quote(message, contract_id, symbol)
                if not ready and (completion or quote is not None):
                    ready = True
                    if on_ready is not None:
                        on_ready()
                if quote is not None and not stop.is_set():
                    on_quote(quote)
                if message_type == 3 and message.get("invocationId") == _TRADE_SUBSCRIPTION_ID:
                    trades_confirmed = True
                    if "error" in message and on_trade_unavailable is not None:
                        on_trade_unavailable()
                if on_trade is not None:
                    for trade in _trades(message, contract_id, symbol):
                        trades_confirmed = True
                        if not Event.is_set(stop):
                            on_trade(trade)
            else:
                raw = _receive(socket, timeout_error, stop)
                if raw is not None:
                    records.feed(raw)
            now = monotonic()
            if not ready and now >= subscribe_deadline:
                raise PlatformError("TopstepX did not confirm the market quote subscription.")
            if not trades_confirmed and now >= subscribe_deadline:
                trades_confirmed = True
                if on_trade_unavailable is not None:
                    on_trade_unavailable()
            if now - last_receive >= _IDLE_SECONDS:
                raise MarketConnectionError("The TopstepX market data connection went idle.")
            if now >= next_ping and not stop.is_set():
                _send(socket, {"type": 6})
                next_ping = now + _PING_SECONDS
    finally:
        _close(socket)
