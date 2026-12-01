"""cTrader Open API over its official JSON WebSocket endpoints."""

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import json
import re
from time import monotonic
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from .base import MarketOrder, OrderRejected, OrderUncertain, PlatformError, Receipt, Snapshot, request_json


_ENDPOINTS = {
    "demo": "wss://demo.ctraderapi.com:5036",
    "live": "wss://live.ctraderapi.com:5036",
}
_OAUTH_AUTHORIZE = "https://id.ctrader.com/my/settings/openapi/grantingaccess/"
_OAUTH_TOKEN = "https://openapi.ctrader.com/apps/token"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

# Spotware Open API payload IDs.
_APP_AUTH = (2100, 2101)
_ACCOUNT_AUTH = (2102, 2103)
_NEW_MARKET_ORDER = (2106, 2126)
_ASSETS = (2112, 2113)
_SYMBOLS = (2114, 2115)
_SYMBOL_DETAILS = (2116, 2117)
_TRADER = (2121, 2122)
_RECONCILE = (2124, 2125)
_ACCOUNT_LIST = (2149, 2150)
_CATEGORIES = (2160, 2161)
_ORDER_ERROR = 2132
_ERRORS = (50, 2142)
_SOCKET_TIMEOUT = 5.0
_NQ_CONTRACT = re.compile(r"NQ[HMUZ](?:[0-9]{1,2}|[0-9]{4})\Z", re.ASCII)
_SAFE_ERROR = re.compile(r"[A-Z0-9_]{1,55}\Z", re.ASCII)


@dataclass(frozen=True, slots=True)
class _Instrument:
    symbol_id: int
    name: str
    volume_per_contract: int
    minimum: int
    maximum: int
    increment: int
    can_sell: bool


@dataclass(frozen=True, slots=True)
class _Account:
    can_trade: bool
    document: dict


class _BrokerResponseError(PlatformError):
    """A correlated API rejection. Never expose arbitrary response text."""

    def __init__(self, code):
        self.code = code if isinstance(code, str) and _SAFE_ERROR.fullmatch(code) else None
        super().__init__(f"cTrader rejected the request ({self.code or 'unknown error'}).")


def _oauth_config(config: Mapping[str, str], redirect_uri: str) -> dict[str, str]:
    try:
        uri = urlsplit(redirect_uri)
        port = uri.port
    except ValueError:
        raise PlatformError("The cTrader redirect URI is invalid.") from None
    if (uri.scheme not in {"http", "https"} or uri.hostname not in _LOOPBACK_HOSTS
            or port is None or not uri.path.startswith("/") or uri.query or uri.fragment
            or uri.username is not None or uri.password is not None):
        raise PlatformError("Use the dashboard's exact local cTrader redirect URI.")
    client_id = config.get("CTRADER_CLIENT_ID", "").strip()
    secret = config.get("CTRADER_CLIENT_SECRET", "").strip()
    if not client_id or not secret:
        raise PlatformError("Enter the cTrader Open API client ID and client secret.")
    return {"client_id": client_id, "client_secret": secret, "redirect_uri": redirect_uri}


def authorization_url(config: Mapping[str, str], redirect_uri: str, state: str, *, trade_scope: bool) -> str:
    """Build a consent URL that never includes the application's client secret."""
    query = _oauth_config(config, redirect_uri)
    if not state or not state.isascii() or len(state) > 512:
        raise PlatformError("The cTrader authorization state is invalid.")
    query.pop("client_secret")
    query.update(scope="trading" if trade_scope is True else "accounts", product="web", state=state)
    return f"{_OAUTH_AUTHORIZE}?{urlencode(query)}"


def exchange_code(config: Mapping[str, str], redirect_uri: str, code: str) -> str:
    """Exchange a state-checked authorization code against Spotware's pinned host."""
    query = _oauth_config(config, redirect_uri)
    if not code or not code.isascii() or len(code) > 2048:
        raise PlatformError("The cTrader authorization code is missing or invalid.")
    query.update(grant_type="authorization_code", code=code)
    try:
        reply = request_json(f"{_OAUTH_TOKEN}?{urlencode(query)}")
    except PlatformError:
        raise PlatformError("cTrader could not verify the authorization code. Restart authorization or use a Playground access token.") from None
    token = reply.get("accessToken") if isinstance(reply, dict) else None
    if not isinstance(token, str) or not token.strip() or reply.get("errorCode") is not None:
        raise PlatformError("cTrader did not issue an access token. Check the app credentials and registered redirect URI.")
    return token


def _integer(value) -> int | None:
    if type(value) is int:
        return value if -(2**63) <= value < 2**63 else None
    if not isinstance(value, str) or not re.fullmatch(r"-?[0-9]{1,19}", value, re.ASCII):
        return None
    result = int(value)
    return result if -(2**63) <= result < 2**63 else None


def _is_enum(value, number: int, name: str) -> bool:
    return value == name or _integer(value) == number


def _object_list(payload: dict, field: str) -> list[dict]:
    rows = payload.get(field, [])
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise PlatformError("cTrader returned an invalid account or symbol list.")
    return rows


def _by_id(payload: dict, field: str, id_field: str, value: int) -> dict | None:
    entries = [row for row in _object_list(payload, field) if _integer(row.get(id_field)) == value]
    if len(entries) > 1:
        raise PlatformError("cTrader returned a duplicate account or instrument identifier.")
    return entries[0] if entries else None


def _native_identity(light: dict, category: dict | None) -> bool:
    description = light.get("description", "")
    category_name = category.get("name", "") if category else ""
    identity = f"{description} {category_name}".upper()
    return bool(re.search(r"\bCME\b", identity) and re.search(r"\bFUTURES?\b", identity)
                and not re.search(r"\b(?:CFDS?|MICRO|MNQ)\b|CONTRACTS? FOR DIFFERENCE", identity))


def _lot_settings(full: dict) -> tuple[int, int, int, int] | None:
    if not _is_enum(full.get("tradingMode", 0), 0, "ENABLED"):
        return None
    lot_size, minimum, maximum, increment = (
        _integer(full.get(field)) for field in ("lotSize", "minVolume", "maxVolume", "stepVolume")
    )
    if (lot_size is None or minimum is None or maximum is None or increment is None
            or not 0 < minimum <= lot_size <= maximum
            or increment <= 0 or (lot_size - minimum) % increment):
        return None
    return lot_size, minimum, maximum, increment


def _new_socket(url: str):
    try:
        from websocket import create_connection
    except ImportError:
        raise PlatformError("Install the cTrader extra with pip install .[ctrader].") from None
    try:
        # Credentials are sent in the TLS-protected WebSocket after the handshake.
        return create_connection(url, timeout=_SOCKET_TIMEOUT, redirect_limit=0,
                                 http_no_proxy=["demo.ctraderapi.com", "live.ctraderapi.com"])
    except Exception:
        raise PlatformError("Could not connect to the cTrader Open API.") from None


class _Protocol:
    def __init__(self, socket, account_id: int):
        self.socket = socket
        self.account_id = account_id

    def request(self, types: tuple[int, int], payload: dict, *,
                wire_id: str | None = None, authorize: Callable[[], None] | None = None) -> dict:
        order_request = authorize is not None
        message_id = uuid4().hex if wire_id is None else wire_id
        message = json.dumps({
            "clientMsgId": message_id,
            "payloadType": types[0],
            "payload": payload,
        }, separators=(",", ":"))
        self._set_timeout(_SOCKET_TIMEOUT)
        if authorize is not None:
            authorize()
        try:
            self.socket.send(message)
            return self._read(types[1], message_id, order_request)
        except _BrokerResponseError:
            raise
        except Exception:
            if order_request:
                raise OrderUncertain(
                    "cTrader did not confirm the order outcome. Check the broker before resubmitting."
                ) from None
            raise PlatformError("cTrader did not return a valid API response.") from None

    def _set_timeout(self, timeout: float) -> None:
        try:
            self.socket.settimeout(timeout)
        except Exception:
            raise PlatformError("The cTrader connection is unavailable.") from None

    def _read(self, expected: int, message_id: str, order_request: bool) -> dict:
        deadline = monotonic() + _SOCKET_TIMEOUT
        while (remaining := deadline - monotonic()) > 0:
            self._set_timeout(remaining)
            response = json.loads(self.socket.recv())
            if not isinstance(response, dict):
                raise ValueError("Invalid JSON envelope")
            payload_type = _integer(response.get("payloadType"))
            if payload_type not in (expected, *_ERRORS, _ORDER_ERROR):
                continue
            body = response.get("payload", {})
            if not isinstance(body, dict):
                raise ValueError("Invalid protocol payload")
            order = body.get("order")
            matched_order = (order_request and payload_type == expected and
                             isinstance(order, dict) and order.get("clientOrderId") == message_id)
            if response.get("clientMsgId") != message_id and not matched_order:
                continue
            if payload_type in (*_ERRORS, _ORDER_ERROR):
                raise _BrokerResponseError(body.get("errorCode"))
            return body
        raise TimeoutError("No correlated response")

    def account_request(self, types: tuple[int, int], **fields) -> dict:
        response = self.request(types, {"ctidTraderAccountId": self.account_id, **fields})
        if _integer(response.get("ctidTraderAccountId")) != self.account_id:
            raise PlatformError("cTrader did not confirm the configured account identifier.")
        return response


class CTrader:
    key = "ctrader"

    def __init__(self, env: Mapping[str, str]):
        self._client_id = env.get("CTRADER_CLIENT_ID", "").strip()
        self._secret = env.get("CTRADER_CLIENT_SECRET", "").strip()
        self._token = env.get("CTRADER_ACCESS_TOKEN", "").strip()
        self._account_id = _integer(env.get("CTRADER_ACCOUNT_ID", "").strip())
        self._mode = env.get("CTRADER_ENVIRONMENT", "demo").strip().lower()
        self._symbol_id = _integer(env.get("CTRADER_SYMBOL_ID", "").strip())
        self._symbol = env.get("CTRADER_SYMBOL", "").strip()
        self._contract_volume = _integer(env.get("CTRADER_VOLUME_PER_CONTRACT", "").strip())

    @contextmanager
    def _accounts(self) -> Iterator[tuple[_Protocol, dict]]:
        if self._mode not in _ENDPOINTS:
            raise PlatformError("CTRADER_ENVIRONMENT must be demo or live.")
        if not all((self._client_id, self._secret, self._token)):
            raise PlatformError("Enter the cTrader app credentials and an OAuth access token.")
        socket = _new_socket(_ENDPOINTS[self._mode])
        try:
            protocol = _Protocol(socket, self._account_id or 0)
            protocol.request(_APP_AUTH, {"clientId": self._client_id, "clientSecret": self._secret})
            accounts = protocol.request(_ACCOUNT_LIST, {"accessToken": self._token})
            yield protocol, accounts
        finally:
            with suppress(Exception):
                socket.close(timeout=0.3)

    @contextmanager
    def _open(self) -> Iterator[tuple[_Protocol, _Account]]:
        if self._account_id is None or self._account_id <= 0:
            raise PlatformError("Select the cTrader Open API account ID.")
        with self._accounts() as (protocol, accounts):
            account = _by_id(accounts, "ctidTraderAccount", "ctidTraderAccountId", self._account_id)
            if account is None:
                raise PlatformError("The cTrader access token does not authorize the configured account ID.")
            if account.get("isLive", False) is not (self._mode == "live"):
                raise PlatformError("The configured cTrader environment does not match the account.")
            protocol.account_request(_ACCOUNT_AUTH, accessToken=self._token)
            trader = protocol.account_request(_TRADER).get("trader")
            if not isinstance(trader, dict) or _integer(trader.get("ctidTraderAccountId")) != self._account_id:
                raise PlatformError("cTrader did not identify the configured trading account.")
            can_trade = (
                _is_enum(accounts.get("permissionScope"), 1, "SCOPE_TRADE")
                and _is_enum(trader.get("accessRights", 0), 0, "FULL_ACCESS")
                and _is_enum(trader.get("accountType"), 1, "NETTED")
                and trader.get("isLimitedRisk", False) is False
            )
            yield protocol, _Account(can_trade, trader)

    def _account_choices(self, accounts: dict) -> dict:
        mode_label = self._mode.title()
        choices = {}
        for account in _object_list(accounts, "ctidTraderAccount"):
            account_id = _integer(account.get("ctidTraderAccountId"))
            if account_id is None or account_id <= 0 or account.get("isLive", False) is not (self._mode == "live"):
                continue
            if account_id in choices:
                raise PlatformError("cTrader returned a duplicate account identifier.")
            login = _integer(account.get("traderLogin"))
            broker = account.get("brokerTitleShort")
            label = f"{mode_label} {login or account_id}"
            if isinstance(broker, str) and broker and len(broker) <= 100 and broker.isprintable():
                label = f"{broker} · {label}"
            choices[account_id] = {"value": str(account_id), "label": label}
        return choices

    def list_accounts(self) -> list[dict]:
        with self._accounts() as (_, accounts):
            return list(self._account_choices(accounts).values())

    def discover(self) -> dict:
        """List token-authorized accounts and identify native quarterly CME NQ listings."""
        with self._accounts() as (protocol, accounts):
            choices = self._account_choices(accounts)
            fields = {"CTRADER_ACCOUNT_ID": list(choices.values())}
            if not choices:
                return {"fields": fields, "note": f"The token does not authorize any cTrader {self._mode.title()} accounts."}
            account_id = self._account_id if self._account_id in choices else None
            if account_id is None and len(choices) == 1:
                account_id = next(iter(choices))
            if account_id is None:
                return {"fields": fields, "note": "Select an authorized account, then check for available native NQ contracts."}

            protocol.account_id = account_id
            protocol.account_request(_ACCOUNT_AUTH, accessToken=self._token)
            try:
                fields.update(self._discover_instruments(protocol))
            except PlatformError:
                return {"fields": fields, "note": "Account verified. The broker's instrument list could not be confirmed. You can connect read-only."}
            found = bool(fields["CTRADER_SYMBOL_ID"])
            note = ("Native NQ listings found. Confirm the broker's protocol volume for one exchange contract before enabling orders."
                    if found else "The selected account can connect in read-only mode. No native CME NQ contract was verified.")
            return {"fields": fields, "note": note}

    @staticmethod
    def _discover_instruments(protocol: _Protocol) -> dict:
        symbols = protocol.account_request(_SYMBOLS, includeArchivedSymbols=False)
        eligible = {}
        for light in _object_list(symbols, "symbol"):
            symbol_id = _integer(light.get("symbolId"))
            name = light.get("symbolName")
            if (symbol_id is None or symbol_id <= 0 or not isinstance(name, str)
                    or not _NQ_CONTRACT.fullmatch(name) or light.get("enabled") is not True):
                continue
            if symbol_id in eligible:
                raise PlatformError("cTrader returned a duplicate symbol identifier.")
            eligible[symbol_id] = light
        categories = (protocol.account_request(_CATEGORIES)
                      if any((_integer(light.get("symbolCategoryId")) or 0) > 0 for light in eligible.values()) else {})
        native = {}
        for symbol_id, light in eligible.items():
            category_id = _integer(light.get("symbolCategoryId")) or 0
            category = _by_id(categories, "symbolCategory", "id", category_id) if category_id > 0 else None
            if _native_identity(light, category):
                native[symbol_id] = light["symbolName"]

        details = protocol.account_request(_SYMBOL_DETAILS, symbolId=list(native)) if native else {}
        identifiers = []
        names = []
        for symbol_id, name in native.items():
            full = _by_id(details, "symbol", "symbolId", symbol_id)
            lot = _lot_settings(full) if full is not None else None
            if lot is None:
                continue
            label = f"{name} · Broker lot size {lot[0]} protocol units"
            identifiers.append({"value": str(symbol_id), "label": label, "values": {"CTRADER_SYMBOL": name}})
            names.append({"value": name, "label": label, "values": {"CTRADER_SYMBOL_ID": str(symbol_id)}})
        return {"CTRADER_SYMBOL_ID": identifiers, "CTRADER_SYMBOL": names}

    def _instrument(self, protocol: _Protocol) -> tuple[_Instrument | None, str]:
        if self._symbol_id is None or self._symbol_id <= 0 or not _NQ_CONTRACT.fullmatch(self._symbol):
            return None, "Set the exact listed quarterly NQ name and cTrader symbol ID."
        result = protocol.account_request(_SYMBOLS, includeArchivedSymbols=False)
        light = _by_id(result, "symbol", "symbolId", self._symbol_id)
        if light is None or light.get("symbolName") != self._symbol or light.get("enabled") is not True:
            return None, "The configured NQ contract is unavailable or its broker symbol differs."

        category_id = _integer(light.get("symbolCategoryId"))
        category = None
        if category_id is not None and category_id > 0:
            categories = protocol.account_request(_CATEGORIES)
            category = _by_id(categories, "symbolCategory", "id", category_id)
        if not _native_identity(light, category):
            return None, "The broker metadata does not identify this contract as native CME NQ futures."

        result = protocol.account_request(_SYMBOL_DETAILS, symbolId=[self._symbol_id])
        full = _by_id(result, "symbol", "symbolId", self._symbol_id)
        if full is None or not _is_enum(full.get("tradingMode", 0), 0, "ENABLED"):
            return None, "cTrader reports that opening trades is unavailable on this instrument."
        volumes = _lot_settings(full)
        if volumes is None or volumes[0] != self._contract_volume:
            return None, "Confirm the broker volume for one NQ contract and set CTRADER_VOLUME_PER_CONTRACT."
        lot_size, minimum, maximum, increment = volumes
        return _Instrument(
            self._symbol_id, self._symbol, lot_size, minimum, maximum, increment,
            full.get("enableShortSelling", False) is True,
        ), ""

    @staticmethod
    def _exposure(protocol: _Protocol, instrument: _Instrument) -> tuple[float, float, int]:
        result = protocol.account_request(_RECONCILE)
        signed = gross = pending = 0
        for position in _object_list(result, "position"):
            data = position.get("tradeData")
            if not isinstance(data, dict) or _integer(data.get("symbolId")) is None:
                raise PlatformError("cTrader returned unverifiable position exposure.")
            if _integer(data["symbolId"]) != instrument.symbol_id:
                continue
            volume = _integer(data.get("volume"))
            side = data.get("tradeSide")
            if volume is None or volume <= 0 or volume % instrument.volume_per_contract:
                raise PlatformError("cTrader exposure does not map to whole native NQ contracts.")
            contracts = volume // instrument.volume_per_contract
            if _is_enum(side, 1, "BUY"):
                signed += contracts
            elif _is_enum(side, 2, "SELL"):
                signed -= contracts
            else:
                raise PlatformError("cTrader returned an unknown open-position direction.")
            gross += contracts

        for order in _object_list(result, "order"):
            data = order.get("tradeData")
            if not isinstance(data, dict) or _integer(data.get("symbolId")) is None:
                raise PlatformError("cTrader returned unverifiable working orders.")
            if _integer(data["symbolId"]) == instrument.symbol_id:
                pending += 1
        return float(signed), float(gross), pending

    @staticmethod
    def _balance(protocol: _Protocol, trader: dict) -> tuple[float | None, str | None]:
        balance = _integer(trader.get("balance"))
        precision = _integer(trader.get("moneyDigits", 2))
        asset_id = _integer(trader.get("depositAssetId"))
        currency = None
        if asset_id is not None:
            asset = _by_id(protocol.account_request(_ASSETS), "asset", "assetId", asset_id)
            name = asset.get("name") if asset else None
            if isinstance(name, str):
                currency = name
        if balance is None or precision is None or not 0 <= precision <= 12:
            return None, currency
        return balance / (10 ** precision), currency

    def snapshot(self) -> Snapshot:
        with self._open() as (protocol, account):
            balance, currency = self._balance(protocol, account.document)
            market, note = self._instrument(protocol)
            position = gross = pending = None
            if market:
                position, gross, pending = self._exposure(protocol, market)
            if not note and not account.can_trade:
                note = "Trading requires an OAuth trade scope and a full-access netted account."
            return Snapshot(
                account=str(protocol.account_id), mode=self._mode, instrument=self._symbol,
                balance=balance, currency=currency, position=position, gross_position=gross,
                pending_orders=pending, can_trade=bool(market and account.can_trade), note=note,
            )

    def submit(self, order: MarketOrder, authorize: Callable[[], None]) -> Receipt:
        if order.side not in ("buy", "sell") or type(order.quantity) is not int or order.quantity < 1:
            raise OrderRejected("cTrader requires a buy or sell order for whole NQ contracts.")
        with self._open() as (protocol, account):
            market, note = self._instrument(protocol)
            if not market or not account.can_trade:
                raise OrderRejected(note or "This cTrader account is not enabled for netted trading.")
            position, gross, pending = self._exposure(protocol, market)
            if pending:
                raise OrderRejected("The selected cTrader contract has working orders.")
            if gross != abs(position) or (order.expected_position is not None and position != order.expected_position):
                raise OrderRejected("cTrader position changed or is no longer netted. Review a fresh order preview.")
            if order.side == "sell" and order.quantity > position and not market.can_sell:
                raise OrderRejected("cTrader does not allow short sales on the selected instrument.")
            volume = order.quantity * market.volume_per_contract
            if not market.minimum <= volume <= market.maximum or (volume - market.minimum) % market.increment:
                raise OrderRejected("The requested size is outside the cTrader symbol's volume limits.")
            try:
                response = protocol.request(
                    _NEW_MARKET_ORDER,
                    {
                        "ctidTraderAccountId": protocol.account_id,
                        "symbolId": market.symbol_id,
                        "orderType": 1,  # MARKET
                        "tradeSide": 1 if order.side == "buy" else 2,
                        "timeInForce": 3,  # IMMEDIATE_OR_CANCEL
                        "volume": volume,
                        "clientOrderId": order.request_id,
                    },
                    wire_id=order.request_id, authorize=authorize,
                )
            except _BrokerResponseError as exc:
                if exc.code in {
                    "TRADING_BAD_VOLUME", "TRADING_DISABLED", "TRADING_NOT_ALLOWED",
                    "SHORT_SELLING_NOT_ALLOWED", "SYMBOL_NOT_FOUND", "MARKET_CLOSED",
                    "NOT_ENOUGH_MONEY",
                }:
                    raise OrderRejected(str(exc)) from None
                raise OrderUncertain(
                    "cTrader returned an ambiguous order error. Check the broker before resubmitting."
                ) from None
            return self._receipt(response, protocol.account_id, order.request_id)

    @staticmethod
    def _receipt(response: dict, account_id: int, request_id: str) -> Receipt:
        execution = response.get("executionType")
        order = response.get("order")
        if _integer(response.get("ctidTraderAccountId")) != account_id:
            raise OrderUncertain("cTrader did not confirm the order against the requested account.")
        if _is_enum(execution, 7, "ORDER_REJECTED"):
            raise OrderRejected("cTrader rejected the market order.")
        if not isinstance(order, dict) or order.get("clientOrderId", request_id) != request_id:
            raise OrderUncertain("cTrader did not return a matching order record.")
        order_id = _integer(order.get("orderId"))
        if order_id is None or order_id <= 0:
            raise OrderUncertain("cTrader did not return a valid order identifier.")
        if _is_enum(execution, 3, "ORDER_FILLED"):
            return Receipt(str(order_id), "filled", "cTrader confirmed the order fill.")
        if _is_enum(execution, 2, "ORDER_ACCEPTED"):
            return Receipt(str(order_id), "accepted", "cTrader accepted the order. Check the broker for its fill.")
        if _is_enum(execution, 11, "ORDER_PARTIAL_FILL"):
            return Receipt(str(order_id), "partial", "cTrader reported a partial fill. Check the broker for its remainder.")
        raise OrderUncertain("cTrader did not confirm the final order state. Check the broker before resubmitting.")
