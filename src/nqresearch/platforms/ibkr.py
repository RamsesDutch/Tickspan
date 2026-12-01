"""IBKR Client Portal Gateway support for an explicitly configured NQ future."""

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
import math
import re
import ssl
from threading import Lock
from time import monotonic, sleep

from .base import (
    MarketOrder,
    OrderRejected,
    OrderUncertain,
    PlatformError,
    Receipt,
    Snapshot,
    TransportError,
    request_json,
)

_GATEWAY = "https://localhost:5000/v1/api"
_TERMINAL = {"filled", "cancelled", "apicancelled"}
_EXCHANGES = {"CME", "GLOBEX"}
_ACKNOWLEDGED = {"pendingsubmit", "presubmitted", "submitted", "filled"}
_SLOW_ENDPOINTS = {"/portfolio/accounts", "/iserver/account/orders"}
_ACCOUNT_ID = re.compile(r"[A-Z]{1,5}[0-9]{1,20}")
_CONID = re.compile(r"[1-9][0-9]{0,17}")
_REQUEST_LOCK = Lock()
_LAST_BY_ENDPOINT: dict[str, float] = {}
_LAST_REQUEST = float("-inf")


def _pace(endpoint: str) -> None:
    """Respect the local Gateway's per-session global and endpoint pacing."""
    global _LAST_REQUEST
    with _REQUEST_LOCK:
        next_request = _LAST_REQUEST + 0.11
        if endpoint in _SLOW_ENDPOINTS:
            endpoint_available = _LAST_BY_ENDPOINT.get(endpoint, float("-inf")) + 5.1
            next_request = max(next_request, endpoint_available)
        delay = next_request - monotonic()
        if delay > 0:
            sleep(delay)
        _LAST_REQUEST = monotonic()
        if endpoint in _SLOW_ENDPOINTS:
            _LAST_BY_ENDPOINT[endpoint] = _LAST_REQUEST


class IBKR:
    """Use the logged-in local Gateway, with TLS verification enabled."""

    key = "ibkr"

    def __init__(self, env: Mapping[str, str]) -> None:
        self._account = env.get("NQ_IBKR_ACCOUNT_ID", "").strip()
        conid = env.get("NQ_IBKR_CONID", "").strip()
        ca_file = env.get("NQ_IBKR_CA_FILE", "").strip()
        self._mode = env.get("NQ_IBKR_MODE", "paper").strip().lower()
        if self._account and not _ACCOUNT_ID.fullmatch(self._account):
            raise PlatformError("IBKR requires an exact account ID such as DU123456.")
        if conid and not _CONID.fullmatch(conid):
            raise PlatformError("IBKR requires the numeric conid for a single NQ expiry.")
        if self._mode not in {"paper", "live"}:
            raise PlatformError("NQ_IBKR_MODE must be paper or live.")
        try:
            self._context = ssl.create_default_context(cafile=ca_file or None)
        except (OSError, ValueError):
            raise PlatformError("Could not load the trusted IBKR Gateway PEM file.") from None
        self._conid = int(conid) if conid else None

    def _query(self, endpoint: str, *, method: str = "GET"):
        _pace(endpoint)
        try:
            return request_json(_GATEWAY + endpoint, method=method, context=self._context)
        except TransportError as exc:
            if exc.status_code in {401, 403}:
                raise PlatformError("Sign in to the local IBKR Client Portal Gateway.") from None
            if exc.status_code == 429:
                raise PlatformError("The IBKR Gateway rate limit is active. Check the Gateway before reconnecting.") from None
            raise PlatformError("IBKR Gateway request failed. Check your local session and TLS certificate.") from None

    def _native_symbol(self, conid: int) -> str | None:
        data = self._query(f"/iserver/contract/{conid}/info")
        if not isinstance(data, dict):
            return None
        local_symbol = data.get("local_symbol")
        if (
            data.get("con_id") != conid
            or data.get("symbol") != "NQ"
            or data.get("instrument_type") != "FUT"
            or data.get("exchange") not in _EXCHANGES
            or data.get("currency") != "USD"
            or _finite(data.get("multiplier")) != 20
            or not isinstance(local_symbol, str)
            or not re.fullmatch(r"NQ[HMUZ][0-9]{1,4}", local_symbol)
        ):
            return None
        return local_symbol

    def _future_expiries(self) -> dict[int, date]:
        contracts = self._query("/trsrv/futures?symbols=NQ")
        entries = contracts.get("NQ") if isinstance(contracts, dict) else None
        if not isinstance(entries, list):
            raise PlatformError("IBKR did not provide the active NQ expiry list.")
        today = datetime.now(UTC).date()
        dates = {}
        duplicates = set()
        for item in entries:
            if not isinstance(item, dict) or item.get("symbol") != "NQ":
                continue
            conid = item.get("conid")
            if type(conid) is not int or not _CONID.fullmatch(str(conid)):
                continue
            expiry = _expiry(item.get("expirationDate"))
            if expiry is not None and expiry > today:
                if conid in dates:
                    duplicates.add(conid)
                dates[conid] = expiry
        return {conid: expiry for conid, expiry in dates.items() if conid not in duplicates}

    def _contract(self) -> str:
        local_symbol = self._native_symbol(self._conid)
        if local_symbol is None:
            raise PlatformError("The configured IBKR conid must resolve to a native CME E-mini NQ future.")
        if self._conid not in self._future_expiries():
            raise PlatformError("The configured IBKR NQ expiry is missing or has reached expiration.")
        return local_symbol

    def _positions(self) -> tuple[float, float]:
        entries = self._query(f"/portfolio/{self._account}/position/{self._conid}")
        if not isinstance(entries, list):
            raise PlatformError("IBKR positions are unavailable.")
        sizes = []
        for item in entries:
            if (
                not isinstance(item, dict)
                or item.get("acctId") != self._account
                or item.get("conid") != self._conid
            ):
                raise PlatformError("IBKR positions could not be verified for the configured account and contract.")
            quantity = _finite(item.get("position"))
            if quantity is None or not quantity.is_integer():
                raise PlatformError("IBKR returned an invalid NQ position size.")
            sizes.append(quantity)
        return sum(sizes, 0.0), sum(map(abs, sizes), 0.0)

    def _pending(self) -> int:
        payload = self._query("/iserver/account/orders")
        orders = payload.get("orders") if isinstance(payload, dict) and payload.get("snapshot") is True else None
        if not isinstance(orders, list):
            raise PlatformError("IBKR working-order snapshot is unavailable.")
        open_count = 0
        for item in orders:
            if not isinstance(item, dict):
                raise PlatformError("IBKR returned a malformed order.")
            account = item.get("account") or item.get("acct")
            if not isinstance(account, str) or not account:
                raise PlatformError("IBKR returned an order without an account identifier.")
            if account != self._account:
                continue
            conid = item.get("conid")
            if not isinstance(conid, (int, str)) or not str(conid).isdigit():
                raise PlatformError("IBKR returned an order without a contract identifier.")
            if int(conid) != self._conid:
                continue
            status = item.get("status")
            if not isinstance(status, str) or not status:
                raise PlatformError("IBKR returned an order without a status.")
            if status.lower() not in _TERMINAL:
                open_count += 1
        return open_count

    def _session_accounts(self) -> tuple[dict, dict[str, dict]]:
        session = self._query("/iserver/auth/status", method="POST")
        if not isinstance(session, dict):
            raise PlatformError("IBKR did not return a brokerage session.")
        if isinstance(session.get("success"), dict):
            session = session["success"].get("value")
        if (
            not isinstance(session, dict)
            or session.get("authenticated") is not True
            or session.get("connected") is not True
            or session.get("competing") is not False
        ):
            raise PlatformError("Sign in to the local IBKR Gateway and close any competing brokerage session.")

        trade_accounts = self._query("/iserver/accounts")
        if not isinstance(trade_accounts, dict) or type(trade_accounts.get("isPaper")) is not bool:
            raise PlatformError("IBKR did not confirm the account environment.")
        mode = "paper" if trade_accounts["isPaper"] else "live"
        if mode != self._mode:
            raise PlatformError("The logged-in IBKR environment differs from NQ_IBKR_MODE.")
        account_ids = trade_accounts.get("accounts")
        if not isinstance(account_ids, list):
            raise PlatformError("IBKR did not return the brokerage session's account list.")

        portfolio = self._query("/portfolio/accounts")
        if not isinstance(portfolio, list):
            raise PlatformError("The IBKR portfolio account list is unavailable.")
        candidates = {}
        for item in portfolio:
            account_id = item.get("accountId") if isinstance(item, dict) else None
            if isinstance(account_id, str) and _ACCOUNT_ID.fullmatch(account_id) and account_id in account_ids:
                candidates[account_id] = item
        return trade_accounts, candidates

    def _account_choices(self, trade_accounts: dict, accounts: dict) -> list[dict]:
        selected = trade_accounts.get("selectedAccount")
        return [{
            "value": account_id,
            "label": f"{account_id} ({self._mode})",
        } for account_id in sorted(accounts, key=lambda value: (value != selected, value))]

    def list_accounts(self) -> list[dict]:
        return self._account_choices(*self._session_accounts())

    def discover(self) -> dict:
        account_choices = self.list_accounts()
        if not account_choices:
            raise PlatformError("No accessible portfolio account was returned by the IBKR Gateway.")
        expiries = self._future_expiries()
        contract_choices = []
        for conid, expiry in sorted(expiries.items(), key=lambda item: item[1])[:8]:
            symbol = self._native_symbol(conid)
            if symbol:
                contract_choices.append({"value": str(conid), "label": f"{symbol} · {expiry.isoformat()}"})
        return {
            "fields": {"NQ_IBKR_ACCOUNT_ID": account_choices, "NQ_IBKR_CONID": contract_choices},
            "note": "IBKR Gateway account verified." if contract_choices else
            "Account verified. The Gateway did not expose a verifiable native CME NQ contract.",
        }

    def snapshot(self) -> Snapshot:
        trade_accounts, accounts = self._session_accounts()
        account = accounts.get(self._account)
        if account is None:
            raise PlatformError("The configured account is unavailable in the IBKR portfolio.")

        currency = account.get("currency")
        note_parts = []
        balance = None
        try:
            ledger = self._query(f"/portfolio/{self._account}/ledger")
            base = ledger.get("BASE") if isinstance(ledger, dict) else None
            if isinstance(base, dict):
                balance = _finite(base.get("netliquidationvalue"))
        except PlatformError:
            note_parts.append("Account value is unavailable.")

        if self._conid is None:
            return Snapshot(
                account=self._account, mode=self._mode, instrument="—", balance=balance,
                currency=currency if isinstance(currency, str) else None,
                note=" ".join(["Select a verified CME NQ expiry to enable instrument routing.", *note_parts]),
            )

        instrument = self._contract()
        position, gross = self._positions()
        pending = None
        if trade_accounts.get("selectedAccount") == self._account:
            try:
                pending = self._pending()
            except PlatformError:
                note_parts.append("Working-order visibility is unavailable.")
        else:
            note_parts.append("Select the configured account in IBKR for working-order visibility.")
        can_trade = (
            pending is not None
            and account.get("brokerageAccess") is True
            and account.get("noClientTrading") is False
        )
        if not can_trade and pending is not None:
            note_parts.append("The IBKR account is not authorized for order entry.")
        return Snapshot(
            account=self._account,
            mode=self._mode,
            instrument=instrument,
            balance=balance,
            currency=currency if isinstance(currency, str) else None,
            position=position,
            gross_position=gross,
            pending_orders=pending,
            can_trade=can_trade,
            note=" ".join(note_parts),
        )

    def submit(self, order: MarketOrder, authorize: Callable[[], None]) -> Receipt:
        if not self._account or self._conid is None:
            raise OrderRejected("Select an IBKR account and a verified NQ expiry before routing orders.")
        if order.side not in {"buy", "sell"} or type(order.quantity) is not int or order.quantity <= 0:
            raise OrderRejected("IBKR requires a buy or sell for a positive whole number of contracts.")
        body = {"orders": [{
            "acctId": self._account,
            "conid": self._conid,
            "cOID": order.request_id,
            "orderType": "MKT",
            "side": order.side.upper(),
            "tif": "DAY",
            "quantity": order.quantity,
        }]}
        endpoint = f"/iserver/account/{self._account}/orders"
        _pace(endpoint)
        authorize()
        try:
            payload = request_json(
                _GATEWAY + endpoint,
                method="POST",
                payload=body,
                context=self._context,
            )
        except TransportError as exc:
            if exc.status_code in {401, 403}:
                raise OrderRejected("The IBKR Gateway rejected the order because the session was unauthorized.") from None
            raise OrderUncertain("IBKR did not confirm receipt. Check its order screen before placing another order.") from None

        item = payload[0] if isinstance(payload, list) and len(payload) == 1 else payload
        if isinstance(item, dict):
            if item.get("id") and isinstance(item.get("message"), list):
                raise OrderUncertain(
                    "IBKR requested an order confirmation. This application left it unanswered. "
                    "Check IBKR before sending another order."
                )
            if item.get("error"):
                raise OrderRejected("IBKR rejected the order. Check the broker's order screen for details.")
            status = item.get("order_status")
            if item.get("order_id") and isinstance(status, str) and status.lower() in _ACKNOWLEDGED:
                result = "filled" if status.lower() == "filled" else "accepted"
                return Receipt(str(item["order_id"]), result, f"Broker status {status}.")
        raise OrderUncertain("IBKR returned an unrecognized order response. Check IBKR before sending another order.")


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _expiry(value: object) -> date | None:
    raw = str(value)
    if re.fullmatch(r"[0-9]{8}", raw):
        try:
            return date.fromisoformat(raw)
        except ValueError:
            pass
    return None
