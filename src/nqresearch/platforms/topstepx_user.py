"""Observe TopstepX account activity and receive account-scoped trade legs."""

from collections.abc import Callable
from math import isfinite
from threading import Event
from time import monotonic

from .base import PlatformError
from .topstepx_market import (
    USER_HUB, MarketAuthenticationError, _HANDSHAKE_SECONDS, _IDLE_SECONDS, _PING_SECONDS,
    _SUBSCRIPTION_SECONDS, _Records, _close, _connect, _receive, _send,
)


_SUBSCRIPTIONS = {"orders": "SubscribeOrders", "positions": "SubscribePositions", "trades": "SubscribeTrades"}
_TARGETS = {"GatewayUserOrder", "GatewayUserPosition", "GatewayUserTrade"}
_CHANGE_INTERVAL = 0.5
_READ_SECONDS = 0.25


def _is_account_change(message: dict, account_id: int) -> bool:
    target = message.get("target")
    arguments = message.get("arguments")
    if (not isinstance(target, str) or target not in _TARGETS
            or not isinstance(arguments, list) or len(arguments) != 1 or not isinstance(arguments[0], dict)):
        return False
    event_account = arguments[0].get("accountId")
    return type(event_account) is int and event_account == account_id


def _account_balance(message: dict, account_id: int) -> float | None:
    if message.get("target") != "GatewayUserAccount":
        return None
    arguments = message.get("arguments")
    if not isinstance(arguments, list) or len(arguments) != 1 or not isinstance(arguments[0], dict):
        return None
    row = arguments[0]
    if type(row.get("id")) is not int or row["id"] != account_id:
        return None
    balance = row.get("balance")
    if type(balance) in (int, float) and abs(balance) <= 1e18 and isfinite(balance):
        return float(balance)
    return None


def stream_user_changes(
    token: str, account_id: int, on_change: Callable[[], None], stop: Event, *,
    on_ready: Callable[[], None] | None = None, on_trade: Callable[[], None] | None = None,
    on_trade_row: Callable[[dict], None] | None = None,
    on_balance: Callable[[float], None] | None = None,
) -> None:
    """Subscribe once and emit coalesced change signals for the selected account.

    Trade rows and account balances use separate callbacks so they do not wait
    for the coalesced order/position refresh. Reconnection belongs to the caller.
    """
    if type(account_id) is not int or not 0 < account_id < 2 ** 31:
        raise PlatformError("Choose a verified TopstepX account for account events.")
    if (not isinstance(token, str) or not token or len(token) > 8192
            or any(not 33 <= ord(char) <= 126 for char in token)):
        raise MarketAuthenticationError("A valid TopstepX session is required for account events.")
    if stop.is_set():
        return

    socket, timeout_error = _connect(token, hub=USER_HUB)
    try:
        try:
            socket.settimeout(_READ_SECONDS)
        except Exception:
            raise PlatformError("The TopstepX account-event connection is unavailable.") from None
        if stop.is_set():
            return
        records = _Records()
        _send(socket, {"protocol": "json", "version": 1})
        deadline = monotonic() + _HANDSHAKE_SECONDS
        while not records.ready and not stop.is_set():
            if monotonic() >= deadline:
                raise PlatformError("TopstepX did not complete the account-event handshake.")
            raw = _receive(socket, timeout_error, stop)
            if raw is not None:
                records.feed(raw)
        if stop.is_set():
            return
        response = records.ready.popleft()
        if "error" in response or "type" in response:
            raise PlatformError("TopstepX rejected the SignalR account-event handshake.")

        pending = set(_SUBSCRIPTIONS)
        for invocation, target in _SUBSCRIPTIONS.items():
            _send(socket, {"type": 1, "invocationId": invocation, "target": target, "arguments": [account_id]})
        if on_balance is not None:
            _send(socket, {"type": 1, "invocationId": "accounts", "target": "SubscribeAccounts", "arguments": []})
        last_receive = monotonic()
        subscribe_deadline = last_receive + _SUBSCRIPTION_SECONDS
        next_ping = last_receive + _PING_SECONDS
        next_change = last_receive
        changed = False
        while not stop.is_set():
            if records.ready:
                message = records.ready.popleft()
                kind = message.get("type")
                if type(kind) is not int:
                    raise PlatformError("TopstepX returned an invalid SignalR account event.")
                last_receive = monotonic()
                if kind == 7:
                    raise PlatformError("TopstepX closed the SignalR account-event feed.")
                invocation = message.get("invocationId")
                if kind == 3 and invocation == "accounts" and "error" in message:
                    # Account balance is supplemental. Keep the working order and trade streams alive.
                    on_balance = None
                if kind == 3 and isinstance(invocation, str) and invocation in pending:
                    if "error" in message:
                        raise PlatformError("TopstepX declined account-event subscriptions.")
                    pending.remove(invocation)
                    if not pending and on_ready is not None and not stop.is_set():
                        on_ready()
                if kind == 1 and _is_account_change(message, account_id):
                    changed = True
                    if message["target"] == "GatewayUserTrade" and not stop.is_set():
                        if on_trade_row is not None:
                            on_trade_row(message["arguments"][0])
                        if on_trade is not None:
                            on_trade()
                if kind == 1 and on_balance is not None and not stop.is_set():
                    balance = _account_balance(message, account_id)
                    if balance is not None:
                        on_balance(balance)
            else:
                raw = _receive(socket, timeout_error, stop)
                if raw is not None:
                    records.feed(raw)
            now = monotonic()
            if pending and now >= subscribe_deadline:
                raise PlatformError("TopstepX did not confirm account-event subscriptions.")
            if now - last_receive >= _IDLE_SECONDS:
                raise PlatformError("The TopstepX account-event connection went idle.")
            if changed and not pending and now >= next_change and not stop.is_set():
                on_change()
                changed = False
                next_change = now + _CHANGE_INTERVAL
            if now >= next_ping and not stop.is_set():
                _send(socket, {"type": 6})
                next_ping = now + _PING_SECONDS
    finally:
        _close(socket)
