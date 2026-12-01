"""Tradovate REST connection for an explicitly selected native NQ future."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from math import isfinite
import re
from threading import Lock
from time import monotonic
from urllib.parse import urlencode

from ..models import POINT_VALUE, TICK_SIZE
from .base import (
    MarketOrder, OrderRejected, OrderUncertain, PlatformError, Receipt, Snapshot,
    TransportError, request_json,
)

_HOSTS = {
    "demo": "https://demo.tradovateapi.com/v1",
    "live": "https://live.tradovateapi.com/v1",
}
_NQ_SYMBOL = re.compile(r"NQ([HMUZ])([0-9]{1,2}|[0-9]{4})")
_EXPIRATION_MONTH = {"H": 3, "M": 6, "U": 9, "Z": 12}
_TERMINAL_ORDER_STATES = {"Canceled", "Completed", "Expired", "Filled", "Rejected"}
_AMBIGUOUS_FAILURES = {"UnknownReason", "RiskCheckTimeout", "ExecutionProviderUnavailable"}
_ACCOUNT_RESTRICTIONS = ("restricted", "closed", "readonly", "futuresDisabled")
_LOGIN_FIELDS = {
    "name": "TRADOVATE_USERNAME", "password": "TRADOVATE_PASSWORD",
    "appId": "TRADOVATE_APP_ID", "deviceId": "TRADOVATE_DEVICE_ID",
    "cid": "TRADOVATE_CID", "sec": "TRADOVATE_SEC",
}
_AUTH_SETTINGS = ("TRADOVATE_MODE", "TRADOVATE_ACCESS_TOKEN", "TRADOVATE_APP_VERSION", *_LOGIN_FIELDS.values())


@dataclass(frozen=True, slots=True)
class _Connection:
    token: str = field(repr=False)
    mode: str


@dataclass(frozen=True, slots=True)
class _Config(_Connection):
    account_id: int
    symbol: str
    operator_id: str


def _integer(value: object) -> bool:
    return type(value) is int and 0 < value <= 2**63 - 1


def _object(value: object, description: str) -> dict:
    if not isinstance(value, dict) or value.get("errorText") or "p-ticket" in value:
        raise PlatformError(f"Tradovate did not return usable {description}.")
    return value


def _number(value: object, expected: float) -> bool:
    return type(value) in (float, int) and value == expected


def _account_allows_futures(account: dict) -> bool:
    return account.get("active") is True and all(
        account.get(name, False) is False for name in _ACCOUNT_RESTRICTIONS
    )


def _valid_bearer(value: object) -> bool:
    return isinstance(value, str) and bool(value) and all(33 <= ord(char) <= 126 for char in value)


def _utc_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return timestamp if timestamp.tzinfo is not None else timestamp.replace(tzinfo=timezone.utc)


def _maturity_matches(value: object, symbol: str) -> bool:
    expiry = _utc_timestamp(value)
    if expiry is None:
        return False
    # Date-only expirations are treated as expired at the start of that day.
    month = _EXPIRATION_MONTH[symbol[2]]
    year_matches = str(expiry.year).endswith(symbol[3:])
    return expiry.month == month and year_matches and expiry > datetime.now(timezone.utc)


class Tradovate:
    key = "tradovate"

    def __init__(self, env: Mapping[str, str]) -> None:
        self._env = dict(env)
        self._auth_lock = Lock()
        self._token: str | None = None
        self._token_expires_at = 0.0
        self._cash_lock = Lock()
        self._cash_checked: float | None = None
        self._cash: float | None = None
        self._last_position: tuple[int, int, int] | None = None

    def with_choices(self, env: Mapping[str, str]) -> "Tradovate":
        """Reuse the existing session without sharing account-specific state."""
        adapter = Tradovate(env)
        if all(self._env.get(key) == env.get(key) for key in _AUTH_SETTINGS):
            with self._auth_lock:
                adapter._token, adapter._token_expires_at = self._token, self._token_expires_at
        return adapter

    def _api_token(self, mode: str) -> str:
        with self._auth_lock:
            if self._token is not None and monotonic() < self._token_expires_at:
                return self._token

            payload = {name: self._env.get(key, "") for name, key in _LOGIN_FIELDS.items()}
            password = payload["password"]
            if not all(value.strip() for value in payload.values()):
                raise PlatformError("Enter a Tradovate access token or complete the Tradovate API credentials.")
            payload = {name: value.strip() for name, value in payload.items()}
            payload["password"] = password
            app_version = self._env.get("TRADOVATE_APP_VERSION", "").strip() or "1.0"
            if len(payload["appId"]) > 64 or len(payload["deviceId"]) > 64 or len(app_version) > 64:
                raise PlatformError("Tradovate application and device fields must be at most 64 characters.")
            cid = payload["cid"]
            if not re.fullmatch(r"[0-9]{1,10}", cid) or int(cid) > 2**31 - 1:
                raise PlatformError("Tradovate CID must be a valid numeric application ID.")
            payload["cid"] = int(cid)
            payload["appVersion"] = app_version
            try:
                response = request_json(_HOSTS[mode] + "/auth/accesstokenrequest",
                                        method="POST", payload=payload)
            except TransportError:
                raise PlatformError("Could not authenticate with Tradovate. Check the environment and API access.") from None

            if not isinstance(response, dict) or response.get("errorText") or "p-ticket" in response:
                raise PlatformError("Tradovate did not issue an access token. Check the API credentials and device approval.")
            token = response.get("accessToken")
            expiry = _utc_timestamp(response.get("expirationTime"))
            seconds_left = ((expiry - datetime.now(timezone.utc)).total_seconds() if expiry is not None else 0)
            if not _valid_bearer(token) or seconds_left <= 30:
                raise PlatformError("Tradovate returned an invalid or expired access token.")
            self._token = token
            self._token_expires_at = monotonic() + seconds_left - 30
            return token

    def _connection(self) -> _Connection:
        mode = self._env.get("TRADOVATE_MODE", "demo").strip().lower()
        if mode not in _HOSTS:
            raise PlatformError("TRADOVATE_MODE must be demo or live.")
        supplied = self._env.get("TRADOVATE_ACCESS_TOKEN", "").strip()
        if supplied and not _valid_bearer(supplied):
            raise PlatformError("Set TRADOVATE_ACCESS_TOKEN to a valid bearer token.")
        return _Connection(supplied or self._api_token(mode), mode)

    def _settings(self) -> _Config:
        account = self._env.get("TRADOVATE_ACCOUNT_ID", "").strip()
        symbol = self._env.get("TRADOVATE_CONTRACT", "").strip().upper()
        operator = self._env.get("TRADOVATE_OPERATOR_ID", "").strip()
        if not re.fullmatch(r"[1-9][0-9]{0,18}", account) or not _integer(int(account)):
            raise PlatformError("Set TRADOVATE_ACCOUNT_ID to your numeric account ID.")
        if not _NQ_SYMBOL.fullmatch(symbol):
            raise PlatformError("Set TRADOVATE_CONTRACT to your exact dated NQ symbol (for example NQZ6).")
        if len(operator) > 64 or any(not (32 <= ord(char) <= 126) for char in operator):
            raise PlatformError("TRADOVATE_OPERATOR_ID must be a valid approved operator ID.")
        connection = self._connection()
        return _Config(connection.token, connection.mode, int(account), symbol, operator)

    def _call(self, config: _Connection, path: str, *, query: dict | None = None,
              payload: dict | None = None) -> object:
        suffix = f"?{urlencode(query)}" if query else ""
        return request_json(
            _HOSTS[config.mode] + path + suffix,
            method="POST" if payload is not None else "GET",
            headers={"Authorization": f"Bearer {config.token}"}, payload=payload,
        )

    def _account(self, config: _Config) -> dict:
        account = _object(self._call(config, "/account/item", query={"id": config.account_id}), "account information")
        name = account.get("name")
        if (type(account.get("id")) is not int or account["id"] != config.account_id
                or not isinstance(name, str) or not name.strip() or len(name) > 64):
            raise PlatformError("Tradovate did not verify the selected account.")
        return account

    def _contract(self, config: _Config) -> int:
        contract = _object(self._call(config, "/contract/find", query={"name": config.symbol}), "contract metadata")
        return self._verify_contract(config, config.symbol, contract)

    def _verify_contract(self, connection: _Connection, symbol: str, contract: dict) -> int:
        contract_id, maturity_id = contract.get("id"), contract.get("contractMaturityId")
        if contract.get("name") != symbol or not (_integer(contract_id) and _integer(maturity_id)):
            raise PlatformError("Tradovate did not verify the exact selected NQ contract.")

        maturity = _object(
            self._call(connection, "/contractMaturity/item", query={"id": maturity_id}), "contract maturity",
        )
        product_id = maturity.get("productId")
        if (not _integer(maturity.get("id")) or maturity["id"] != maturity_id or not _integer(product_id)
                or not _maturity_matches(maturity.get("expirationDate"), symbol)):
            raise PlatformError("Tradovate could not verify the selected contract's unexpired maturity.")

        product = _object(self._call(connection, "/product/item", query={"id": product_id}), "product metadata")
        exchange_id = product.get("exchangeId")
        if (not _integer(product.get("id")) or product["id"] != product_id or product.get("name") != "NQ"
                or product.get("productType") != "Futures" or not _integer(exchange_id)
                or product.get("status") in ("Inactive", "Locked", "ReadyForContracts")
                or not _number(product.get("valuePerPoint"), POINT_VALUE)
                or not _number(product.get("tickSize"), TICK_SIZE)):
            raise PlatformError("Tradovate did not verify this instrument as the native E-mini NQ future.")

        exchange = _object(self._call(connection, "/exchange/item", query={"id": exchange_id}), "exchange metadata")
        if (not _integer(exchange.get("id")) or exchange["id"] != exchange_id
                or (exchange.get("name") != "CME" and exchange.get("micCode") != "XCME")):
            raise PlatformError("Tradovate did not verify CME as the instrument's exchange.")
        return contract_id

    def _account_choices(self, connection: _Connection) -> list[dict]:
        rows = self._call(connection, "/account/list")
        if not isinstance(rows, list):
            raise PlatformError("Tradovate did not return authorized accounts.")
        accounts = {}
        for row in rows:
            if (not isinstance(row, dict) or not _integer(row.get("id")) or row.get("active") is not True
                    or not isinstance(row.get("name"), str) or not row["name"].strip()):
                continue
            account_id = str(row["id"])
            accounts[account_id] = {"value": account_id, "label": f"{row['name'].strip()[:64]} ({account_id})"}
        return list(accounts.values())

    def list_accounts(self) -> list[dict]:
        return self._account_choices(self._connection())

    def discover(self) -> dict:
        connection = self._connection()
        accounts = self._account_choices(connection)
        rows = self._call(connection, "/contract/suggest", query={"t": "NQ", "l": 12})
        if not isinstance(rows, list):
            raise PlatformError("Tradovate did not return available contracts.")
        contracts = {}
        for row in rows[:12]:
            symbol = row.get("name") if isinstance(row, dict) else None
            if not isinstance(symbol, str) or not _NQ_SYMBOL.fullmatch(symbol) or symbol in contracts:
                continue
            try:
                self._verify_contract(connection, symbol, row)
            except TransportError:
                raise
            except PlatformError:
                continue
            contracts[symbol] = {"value": symbol, "label": symbol}
            if len(contracts) == 4:
                break

        if not accounts:
            note = "Tradovate authenticated. No active account was returned for this environment."
        elif not contracts:
            note = "Tradovate authenticated. No unexpired native CME E-mini NQ contract was verified."
        else:
            note = "Tradovate authenticated. Select an account and a verified CME E-mini NQ contract."
        return {"fields": {"TRADOVATE_ACCOUNT_ID": accounts,
                           "TRADOVATE_CONTRACT": list(contracts.values())}, "note": note}

    def _positions(self, config: _Config, contract_id: int) -> tuple[int, int]:
        positions = self._call(config, "/position/deps", query={"masterid": config.account_id})
        if not isinstance(positions, list):
            raise PlatformError("Tradovate did not return visible positions.")
        quantities = []
        for row in positions:
            if (not isinstance(row, dict) or not _integer(row.get("accountId"))
                    or row["accountId"] != config.account_id or not _integer(row.get("contractId"))
                    or type(row.get("netPos")) is not int or abs(row["netPos"]) > 2**31 - 1):
                raise PlatformError("Tradovate returned an incomplete position.")
            if row["contractId"] == contract_id:
                quantities.append(row["netPos"])
        return sum(quantities), sum(map(abs, quantities))

    def _working_orders(self, config: _Config, contract_id: int) -> int:
        orders = self._call(config, "/order/deps", query={"masterid": config.account_id})
        if not isinstance(orders, list):
            raise PlatformError("Tradovate did not return visible working orders.")
        pending = 0
        for row in orders:
            if (not isinstance(row, dict) or not _integer(row.get("accountId"))
                    or row["accountId"] != config.account_id
                    or not isinstance(row.get("ordStatus"), str) or not row["ordStatus"]):
                raise PlatformError("Tradovate returned incomplete order information.")
            if row["ordStatus"] in _TERMINAL_ORDER_STATES:
                continue
            order_contract = row.get("contractId")
            # Some order records do not identify a contract. Treat that exposure as unknown.
            if order_contract == contract_id or not _integer(order_contract):
                pending += 1
        return pending

    def _balance(self, config: _Config) -> float | None:
        # Tradovate recommends against using its cash snapshot endpoint as a live feed.
        with self._cash_lock:
            now = monotonic()
            if self._cash_checked is not None and now - self._cash_checked < 60:
                return self._cash
            self._cash_checked, self._cash = now, None
            try:
                balance = _object(self._call(
                    config, "/cashBalance/getcashbalancesnapshot", payload={"accountId": config.account_id},
                ), "cash balance").get("cashUSD")
            except PlatformError:
                return None
            if type(balance) in (float, int) and abs(balance) <= 1e18 and isfinite(balance):
                self._cash = float(balance)
            return self._cash

    def snapshot(self) -> Snapshot:
        config = self._settings()
        account = self._account(config)
        self._last_position = None
        position = gross = pending = None
        can_trade = False
        try:
            contract_id = self._contract(config)
            position, gross = self._positions(config, contract_id)
            pending = self._working_orders(config, contract_id)
            self._last_position = contract_id, position, gross
            can_trade = _account_allows_futures(account)
            note = "Tradovate verified the selected CME NQ future and account."
            if not can_trade:
                note = "The selected Tradovate account does not permit futures orders."
        except PlatformError as exc:
            note = str(exc)
        balance = self._balance(config)
        return Snapshot(
            account=account["name"], mode=config.mode, instrument=config.symbol,
            account_id=str(config.account_id),
            balance=balance, currency="USD" if balance is not None else None,
            position=position, gross_position=gross, pending_orders=pending,
            can_trade=can_trade, note=note,
        )

    def submit(self, order: MarketOrder, authorize: Callable[[], None]) -> Receipt:
        if (order.side not in ("buy", "sell") or type(order.quantity) is not int
                or not 1 <= order.quantity <= 2**31 - 1
                or not isinstance(order.request_id, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", order.request_id)):
            raise OrderRejected("Invalid Tradovate order.")
        config = self._settings()
        account = self._account(config)
        if not _account_allows_futures(account):
            raise OrderRejected("The selected Tradovate account does not permit futures orders.")
        contract_id = self._contract(config)
        if self._working_orders(config, contract_id):
            raise OrderRejected("Tradovate reports working orders for the selected or an unknown contract.")
        position, gross = self._positions(config, contract_id)
        if gross != abs(position) or (
            self._last_position is not None and self._last_position != (contract_id, position, gross)
        ):
            raise OrderRejected("Tradovate exposure changed or could not be verified. Preview the order again.")

        payload = {
            "accountSpec": account["name"],
            "accountId": config.account_id,
            "clOrdId": order.request_id,
            "action": "Buy" if order.side == "buy" else "Sell",
            "symbol": config.symbol,
            "orderQty": order.quantity,
            "orderType": "Market",
            "timeInForce": "Day",
            "isAutomated": True,
        }
        if config.operator_id:
            payload["customTag50"] = config.operator_id
        authorize()
        try:
            response = self._call(config, "/order/placeorder", payload=payload)
        except TransportError as exc:
            if exc.status_code in {400, 401, 403, 404, 405, 422, 429}:
                raise OrderRejected(f"Tradovate declined the request (HTTP {exc.status_code}).") from None
            raise OrderUncertain("Tradovate did not confirm the order. Check its order book before sending another.") from None

        if isinstance(response, dict):
            if "p-ticket" in response:
                raise OrderRejected("Tradovate rate-limited the request.")
            failure = response.get("failureReason")
            if (isinstance(failure, str) and failure not in {"", "Success", *_AMBIGUOUS_FAILURES}
                    and re.fullmatch(r"[A-Z][A-Za-z0-9]{1,63}", failure)):
                raise OrderRejected(f"Tradovate rejected the order ({failure}).")
            order_id = response.get("orderId")
            if failure in (None, "", "Success") and not response.get("errorText") and _integer(order_id):
                return Receipt(str(order_id), "accepted", "Tradovate acknowledged the order. Check brokerage fills for execution.")
        raise OrderUncertain("Tradovate did not confirm the order. Check its order book before sending another.")
