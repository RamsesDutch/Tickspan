"""TopstepX simulated-account adapter for the ProjectX Gateway REST API."""

from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, DecimalException
from math import fsum, isclose, isfinite
import re
from threading import Lock
from time import monotonic

from .base import (
    MarketOrder,
    OrderRejected,
    OrderUncertain,
    PlatformError,
    Receipt,
    Snapshot,
    TransportError,
)
from .topstepx_http import BASE_URL, request_json

NQ_SYMBOL = "F.US.ENQ"
FUTURES_CONTRACT = re.compile(r"CON\.(?P<symbol>F\.[A-Z0-9]{2,4}\.[A-Z0-9]{1,16})\.(?P<expiry>[FGHJKMNQUVXZ][0-9]{2})")
FUTURES_NAME = re.compile(r"(?P<root>[A-Z0-9]{1,16}?)(?P<expiry>[FGHJKMNQUVXZ][0-9]{1,2})")
TOKEN_CACHE_SECONDS = 23 * 60 * 60
CATALOG_CACHE_SECONDS = 30
JOURNAL_ACCOUNTS_CACHE_SECONDS = 60
RECENT_FILL_DAYS = 7
RECENT_FILL_LIMIT = 100
ORDER_PAGE_SIZE = 100
ORDER_PAGE_LIMIT = 5
ORDER_TYPES = {"limit": 1, "market": 2, "stop": 4}
ORDER_KINDS = {
    1: "limit", 2: "market", 3: "stop_limit", 4: "stop", 5: "trailing_stop",
    6: "join_bid", 7: "join_ask",
}
PRICE_FIELDS = {"limit": "limitPrice", "stop": "stopPrice"}
WORKING_STATUSES = {1: "open", 6: "pending", 7: "pending_cancellation", 8: "suspended"}
BRACKET_MODE_REJECTION = (
    "Brackets cannot be used with Position Brackets. You must enable Auto OCO Brackets."
)
REJECTION_CODES = {
    1: "account unavailable",
    2: "rejected by the gateway",
    3: "insufficient funds",
    4: "account violation",
    5: "outside trading hours",
    8: "contract unavailable",
    9: "contract inactive",
    10: "account disallowed",
}
_IDENTITY_READS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="topstepx-identity")


@dataclass(frozen=True, slots=True)
class _Credentials:
    username: str
    api_key: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class _Profile:
    credentials: _Credentials
    account_id: int
    contract: str
    allow_orders: bool


@dataclass(frozen=True, slots=True)
class _Instrument:
    id: str
    symbol: str
    name: str
    description: str
    tick_size: float
    tick_value: float


@dataclass(slots=True)
class _Session:
    token: str | None = field(default=None, repr=False)
    token_expires_at: float = 0.0
    catalog: tuple[_Instrument, ...] = ()
    catalog_expires_at: float = 0.0
    journal_accounts: tuple[tuple[dict, ...], frozenset[int]] | None = None
    journal_accounts_expires_at: float = 0.0
    lock: Lock = field(default_factory=Lock)
    catalog_lock: Lock = field(default_factory=Lock)
    journal_accounts_lock: Lock = field(default_factory=Lock)


def _strict_positive_int(value: object) -> bool:
    return type(value) is int and value > 0


def _broker_id(value: object) -> str | None:
    return str(value) if _strict_positive_int(value) and value < 2**63 else None


def _number(value: object) -> float | None:
    if type(value) not in (int, float):
        return None
    try:
        result = float(value)
    except OverflowError:
        return None
    return result if isfinite(result) else None


def _price(value: object) -> float | None:
    result = _number(value)
    return result if result is not None and result > 0 else None


def is_tick_price(value: object, tick_size: object) -> bool:
    """Compare the published decimal tick and candidate price without binary remainder."""
    price = _price(value)
    tick = _price(tick_size)
    if price is None or tick is None or price >= 2**51:
        return False
    try:
        return Decimal(str(price)) % Decimal(str(tick)) == 0
    except DecimalException:
        return False


def _order_price(value: object, tick_size: float) -> float:
    if not is_tick_price(value, tick_size):
        raise OrderRejected(f"TopstepX order prices must be positive and aligned to the {tick_size:g} tick.")
    price = float(value)
    return price


def _iso_timestamp(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 48:
        return None
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.tzinfo is not None:
            return timestamp.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, OverflowError):
        pass
    return None


def _side(value: object) -> str | None:
    return ("buy", "sell")[value] if type(value) is int and value in (0, 1) else None


def _position_side(value: object) -> str | None:
    return ("long", "short")[value - 1] if type(value) is int and value in (1, 2) else None


def _success(data: object) -> bool:
    return (
        isinstance(data, dict)
        and data.get("success") is True
        and type(data.get("errorCode")) is int
        and data["errorCode"] == 0
    )


def contract_symbol(contract_id: object) -> str | None:
    """Get a futures product identity from an exact ProjectX expiry ID."""
    match = FUTURES_CONTRACT.fullmatch(contract_id) if isinstance(contract_id, str) else None
    return match["symbol"] if match is not None else None


def _instrument(contract: object) -> _Instrument | None:
    if not isinstance(contract, dict) or not isinstance(contract.get("id"), str):
        return None
    match = FUTURES_CONTRACT.fullmatch(contract["id"])
    if match is None or match["symbol"] != contract.get("symbolId"):
        return None
    tick_size, tick_value = _price(contract.get("tickSize")), _price(contract.get("tickValue"))
    if tick_size is None or tick_value is None:
        return None
    name = contract.get("name")
    symbol = match["symbol"]
    expiry = match["expiry"]
    if symbol == NQ_SYMBOL and (expiry[0] not in "HMUZ" or tick_size != 0.25 or tick_value != 5.0):
        return None
    if name is None and symbol == NQ_SYMBOL:
        name = "NQ" + expiry
    rooted = FUTURES_NAME.fullmatch(name) if isinstance(name, str) else None
    if (rooted is None or rooted["expiry"][0] != expiry[0]
            or not expiry[1:].endswith(rooted["expiry"][1:])
            or (symbol == NQ_SYMBOL and rooted["root"] != "NQ")):
        return None
    description = contract.get("description")
    description = description.strip()[:160] if isinstance(description, str) else ""
    return _Instrument(contract["id"], rooted["root"], name, description, tick_size, tick_value)


class TopstepX:
    key = "topstepx"

    def __init__(self, env: Mapping[str, str]) -> None:
        self._env = dict(env)
        self._session = _Session()
        self._market_contract: str | None = None
        self._active_instrument: _Instrument | None = None
        self._market_lock = Lock()

    def with_choices(self, env: Mapping[str, str]) -> "TopstepX":
        """Carry the login to a new account or contract under unchanged credentials."""
        adapter = TopstepX(env)
        if all(self._env.get(key) == env.get(key) for key in ("TOPSTEPX_USERNAME", "TOPSTEPX_API_KEY")):
            adapter._session = self._session
        return adapter

    def with_instrument(self, contract: str) -> "TopstepX":
        """Select another expiry on this account without another API login."""
        self._profile()
        if contract_symbol(contract) is None:
            raise PlatformError("Choose an active futures contract from the TopstepX instrument list.")
        return self.with_choices({**self._env, "TOPSTEPX_CONTRACT_ID": contract})

    def _configured(self, *fields: str) -> tuple[str, ...]:
        values = [self._env.get(field, "").strip() for field in fields]
        missing = [field for field, value in zip(fields, values) if not value]
        if missing:
            raise PlatformError("Configure " + ", ".join(missing) + " to connect TopstepX.")
        return tuple(values)

    def _credentials(self) -> _Credentials:
        username, api_key = self._configured("TOPSTEPX_USERNAME", "TOPSTEPX_API_KEY")
        return _Credentials(username, api_key)

    def _profile(self) -> _Profile:
        credentials = self._credentials()
        account_id, contract = self._configured("TOPSTEPX_ACCOUNT_ID", "TOPSTEPX_CONTRACT_ID")
        if not re.fullmatch(r"[0-9]{1,18}", account_id) or int(account_id) == 0:
            raise PlatformError("TOPSTEPX_ACCOUNT_ID must be a positive numeric account ID.")
        if contract_symbol(contract) is None:
            raise PlatformError("TOPSTEPX_CONTRACT_ID must be a dated TopstepX futures contract ID.")
        return _Profile(credentials, int(account_id), contract,
                        self._env.get("TOPSTEPX_ALLOW_ORDERS") == "1")

    def _access_token(self, credentials: _Credentials) -> str:
        session = self._session
        with session.lock:
            if session.token is not None and monotonic() < session.token_expires_at:
                return session.token

            try:
                data = request_json(
                    BASE_URL + "/api/Auth/loginKey", method="POST",
                    payload={"userName": credentials.username, "apiKey": credentials.api_key},
                )
            except TransportError:
                raise PlatformError("Could not authenticate with TopstepX.") from None

            if not _success(data) or not isinstance(data.get("token"), str) or not data["token"]:
                raise PlatformError("TopstepX authentication failed. Check API access and credentials.")
            session.token = data["token"]
            session.token_expires_at = monotonic() + TOKEN_CACHE_SECONDS
            return session.token

    @property
    def market_contract(self) -> str | None:
        with self._market_lock:
            return self._market_contract

    def market_token(self, contract: str) -> str:
        if self.market_contract != contract:
            raise PlatformError("Select a verified active TopstepX contract for quotes.")
        return self._access_token(self._credentials())

    def _read(self, credentials: _Credentials, path: str, payload: dict, field: str, expected: type):
        data = self._read_response(credentials, path, payload, field)
        if not isinstance(data.get(field), expected):
            raise PlatformError(f"TopstepX returned an invalid {field} response.")
        return data[field]

    def _read_response(self, credentials: _Credentials, path: str, payload: dict, field: str) -> dict:
        token = self._access_token(credentials)
        try:
            data = self._post(path, payload, token)
        except TransportError as error:
            if error.status_code != 401:
                raise PlatformError(f"TopstepX could not read {field}.") from None

            # Renewal is safe for a read. An order submission never takes this path.
            with self._session.lock:
                if self._session.token == token:
                    self._session.token = None
            try:
                data = self._post(path, payload, self._access_token(credentials))
            except TransportError:
                raise PlatformError(f"TopstepX could not read {field}.") from None

        if not _success(data):
            raise PlatformError(f"TopstepX returned an invalid {field} response.")
        return data

    @staticmethod
    def _post(path: str, payload: dict, token: str):
        return request_json(
            BASE_URL + path, method="POST",
            headers={"Authorization": f"Bearer {token}"}, payload=payload,
        )

    def _accounts(self, credentials: _Credentials) -> list:
        return self._read(credentials, "/api/Account/search",
                          {"onlyActiveAccounts": True}, "accounts", list)

    def _account_rows(self, profile: _Profile, path: str, field: str, **query) -> list[dict]:
        rows = self._read(
            profile.credentials, path, {"accountId": profile.account_id, **query}, field, list,
        )
        if any(not isinstance(item, dict) or type(item.get("accountId")) is not int
               or item["accountId"] != profile.account_id or not isinstance(item.get("contractId"), str)
               for item in rows):
            raise PlatformError(f"TopstepX returned unexpected account {field}.")
        return rows

    def journal_account_directory(self) -> tuple[str, tuple[dict, ...], frozenset[int]]:
        """Return the selected account and this session's accessible account history scope."""
        profile = self._profile()
        session = self._session
        with session.journal_accounts_lock:
            if session.journal_accounts is None or monotonic() >= session.journal_accounts_expires_at:
                rows = self._read(profile.credentials, "/api/Account/search",
                                  {"onlyActiveAccounts": False}, "accounts", list)
                active_rows = self._accounts(profile.credentials)
                for listing in (rows, active_rows):
                    if any(not isinstance(row, dict) or _broker_id(row.get("id")) is None for row in listing):
                        raise PlatformError("TopstepX returned an invalid journal account list.")
                # A newly active account can appear between two consecutive searches.
                # Use its most recent metadata and retain inactive rows from the wider search.
                directory = {row["id"]: row for row in (*rows, *active_rows)}
                session.journal_accounts = (tuple(directory.values()), frozenset(row["id"] for row in active_rows))
                session.journal_accounts_expires_at = monotonic() + JOURNAL_ACCOUNTS_CACHE_SECONDS
            accounts, active = session.journal_accounts
            return str(profile.account_id), tuple(dict(account) for account in accounts), active

    def journal_trade_rows(self, account_id: int, start: str, end: str) -> list[dict]:
        """Read all returned trade legs for the requested account and time window."""
        profile = self._profile()
        scope = _Profile(profile.credentials, account_id, profile.contract, False)
        return self._account_rows(scope, "/api/Trade/search", "trades", startTimestamp=start, endTimestamp=end)

    def journal_order_rows(self, account_id: int, start: str, end: str, wanted: set[str]) -> dict[str, dict]:
        """Read order provenance with a bounded number of history requests."""
        credentials = self._profile().credentials
        matching = {}
        seen = set()
        offset = 0
        for _ in range(ORDER_PAGE_LIMIT):
            data = self._read_response(credentials, "/api/Order/v2/query", {
                "filter": {"accountId": account_id, "createdAfter": start, "createdBefore": end},
                "pageSize": ORDER_PAGE_SIZE, "pageOffset": offset, "sortBy": 1, "sortDirection": 1,
                "includeTotalCount": False,
            }, "journal orders")
            page = data.get("orders")
            if not isinstance(page, list) or len(page) > ORDER_PAGE_SIZE:
                raise PlatformError("TopstepX returned an invalid journal order page.")
            for row in page:
                order_id = self._journal_order_id(row, account_id)
                if order_id in seen:
                    raise PlatformError("TopstepX returned a repeated journal order ID.")
                seen.add(order_id)
                if order_id in wanted:
                    matching[order_id] = row
            if len(page) < ORDER_PAGE_SIZE or wanted <= matching.keys():
                break
            offset += len(page)
        return matching

    def journal_order_row(self, account_id: int, order_id: str) -> dict:
        """Read exact order provenance when the order predates the history pages."""
        row = self._read(self._profile().credentials, "/api/Order/searchById",
                         {"accountId": account_id, "orderId": int(order_id)}, "order", dict)
        if self._journal_order_id(row, account_id) != order_id:
            raise PlatformError("TopstepX returned a different journal order.")
        return row

    @staticmethod
    def _journal_order_id(row: object, account_id: int) -> str:
        order_id = _broker_id(row.get("id")) if isinstance(row, dict) else None
        if (order_id is None or type(row.get("accountId")) is not int or row["accountId"] != account_id
                or not isinstance(row.get("contractId"), str)):
            raise PlatformError("TopstepX returned an unexpected account journal order.")
        return order_id

    def _positions(self, profile: _Profile) -> list[dict]:
        return self._account_rows(profile, "/api/Position/searchOpen", "positions")

    def _working_orders(self, profile: _Profile) -> list[dict]:
        # The open-only endpoint omits suspended Auto OCO legs. Include every
        # working state so cancellation and exposure checks see the same orders.
        orders = []
        ids = set()
        total = None
        for _ in range(ORDER_PAGE_LIMIT):
            data = self._read_response(profile.credentials, "/api/Order/v2/query", {
                "filter": {"accountId": profile.account_id, "statuses": list(WORKING_STATUSES)},
                "pageSize": ORDER_PAGE_SIZE, "pageOffset": len(orders),
                "sortBy": 1, "sortDirection": 0, "includeTotalCount": True,
            }, "orders")
            page = data.get("orders")
            count = data.get("totalCount")
            if (not isinstance(page, list) or len(page) > ORDER_PAGE_SIZE
                    or (count is not None and (type(count) is not int or count < len(orders) + len(page)))
                    or (total is not None and total != count)):
                raise PlatformError("TopstepX returned an inconsistent working order list.")
            total = count
            for item in page:
                if (not isinstance(item, dict) or type(item.get("accountId")) is not int
                        or item["accountId"] != profile.account_id or not isinstance(item.get("contractId"), str)
                        or type(item.get("status")) is not int or item["status"] not in WORKING_STATUSES):
                    raise PlatformError("TopstepX returned an unexpected working order.")
                order_id = _broker_id(item.get("id"))
                if order_id is None or order_id in ids:
                    raise PlatformError("TopstepX returned an invalid or repeated working order ID.")
                ids.add(order_id)
                orders.append(item)
            if total == len(orders) or (total is None and len(page) < ORDER_PAGE_SIZE):
                return orders
            if not page:
                break
        raise PlatformError("TopstepX could not verify the complete working order list.")

    def _catalog(self, credentials: _Credentials) -> tuple[_Instrument, ...]:
        session = self._session
        with session.catalog_lock:
            if monotonic() >= session.catalog_expires_at:
                rows = self._read(credentials, "/api/Contract/available", {"live": False}, "contracts", list)
                instruments: dict[str, _Instrument] = {}
                ambiguous: set[str] = set()
                for row in rows:
                    verified = _instrument(row)
                    if verified is None or row.get("activeContract") is not True:
                        continue
                    previous = instruments.setdefault(verified.id, verified)
                    if previous != verified:
                        ambiguous.add(verified.id)
                session.catalog = tuple(sorted(
                    (item for item in instruments.values() if item.id not in ambiguous),
                    key=lambda item: (item.symbol, item.name, item.id),
                ))
                session.catalog_expires_at = monotonic() + CATALOG_CACHE_SECONDS
            return session.catalog

    def list_instruments(self) -> list[dict]:
        """List verified active futures offered by the same simulated API session."""
        return [asdict(item) for item in self._catalog(self._profile().credentials)]

    def _contract_details(self, profile: _Profile) -> tuple[_Instrument, bool]:
        row = self._read(profile.credentials, "/api/Contract/searchById",
                         {"contractId": profile.contract}, "contract", dict)
        instrument = _instrument(row)
        if instrument is None or instrument.id != profile.contract:
            raise PlatformError("TopstepX did not confirm the configured futures contract.")
        return instrument, row.get("activeContract") is True

    def _ticket_tick(self, profile: _Profile) -> float:
        with self._market_lock:
            instrument = self._active_instrument
        if instrument is None:
            instrument, active = self._contract_details(profile)
            if not active:
                raise OrderRejected("The selected TopstepX futures contract is inactive.")
        return instrument.tick_size

    def list_accounts(self) -> list[dict]:
        accounts = {}
        for account in self._accounts(self._credentials()):
            if (not isinstance(account, dict) or account.get("isVisible") is not True
                    or account.get("simulated") is False
                    or not _strict_positive_int(account.get("id")) or account["id"] >= 10**18):
                continue
            account_id = str(account["id"])
            name = account.get("name")
            label = f"{name.strip()[:96]} ({account_id})" if isinstance(name, str) and name.strip() else account_id
            accounts[account_id] = {"value": account_id, "label": label}
        return list(accounts.values())

    def discover(self) -> dict:
        accounts = self.list_accounts()
        catalog = self._catalog(self._credentials())
        initial = self._env.get("TOPSTEPX_CONTRACT_ID")
        defaults = [item for item in catalog if item.symbol == "NQ" or item.id == initial]
        contracts = [{"value": item.id, "label": f"{item.name} ({item.id})"} for item in (defaults or catalog)]

        if not accounts:
            note = "TopstepX authenticated. No active visible account was returned. Check your linked Practice account."
        elif not contracts:
            note = "TopstepX authenticated. No verified active futures contract was returned."
        else:
            note = "TopstepX authenticated. Select a Practice account and an active futures contract."
        return {"fields": {"TOPSTEPX_ACCOUNT_ID": accounts,
                           "TOPSTEPX_CONTRACT_ID": contracts}, "note": note}

    def _snapshot_account(self, profile: _Profile) -> dict:
        accounts = self._accounts(profile.credentials)
        account = next((item for item in accounts if isinstance(item, dict)
                        and _strict_positive_int(item.get("id"))
                        and item["id"] == profile.account_id), None)
        if account is None:
            raise PlatformError("The configured TopstepX account is unavailable.")
        if account.get("simulated") is False:
            raise PlatformError("Choose an eligible simulated TopstepX account for this dashboard.")
        return account

    def _snapshot_exposure(self, profile: _Profile) -> tuple[list[dict], list[dict]]:
        # Reserve working orders before reading positions. A fill seen in both
        # observations remains conservatively counted until the next snapshot.
        working_orders = self._working_orders(profile)
        return working_orders, self._positions(profile)

    def snapshot(self, *, expedite: bool = False) -> Snapshot:
        profile = self._profile()
        if expedite:
            # The account and contract checks are independent. Exposure still
            # reads working orders before positions to account for fills.
            self._access_token(profile.credentials)
            account_request = _IDENTITY_READS.submit(self._snapshot_account, profile)
            contract_request = _IDENTITY_READS.submit(self._contract_details, profile)
            try:
                working_orders, positions = self._snapshot_exposure(profile)
                account = account_request.result()
                instrument, contract_active = contract_request.result()
            finally:
                # Join the related reads on failure before returning to the gate.
                wait((account_request, contract_request))
        else:
            account = self._snapshot_account(profile)
            instrument, contract_active = self._contract_details(profile)
            working_orders, positions = self._snapshot_exposure(profile)

        net_position = gross_position = 0
        selected_positions = []
        product = contract_symbol(profile.contract)
        another_expiry = False
        for item in positions:
            position_contract = item["contractId"]
            if position_contract != profile.contract:
                another_expiry |= product == contract_symbol(position_contract)
                continue
            details = self._position_details(item)
            selected_positions.append(details)
            side, size = details["side"], details["quantity"]
            net_position += size if side == "long" else -size
            gross_position += size

        restrictions = []
        if not profile.allow_orders:
            restrictions.append("Set TOPSTEPX_ALLOW_ORDERS=1 on your personal trading device.")
        if account.get("canTrade") is not True or account.get("isVisible") is not True:
            restrictions.append("This account does not permit orders.")
        if not contract_active:
            restrictions.append("This contract is inactive.")
        can_manage = not restrictions
        if another_expiry:
            restrictions.append(f"Another {instrument.symbol} expiry is open on this account.")
        working_order_ids = []
        cancelable_working_order_ids = []
        remaining = {"buy": 0, "sell": 0}
        working_another_expiry = False
        for item in working_orders:
            if item["contractId"] != profile.contract:
                working_another_expiry |= product == contract_symbol(item["contractId"])
                continue
            details = self._order_details(item)
            # Both legs of a linked bracket may appear in the broker response.
            # Reserve both until the gateway confirms an order is no longer working.
            remaining[details["side"]] += details["quantity"] - (details["filled_quantity"] or 0)
            working_order_ids.append(details["id"])
            if details["can_cancel"]:
                cancelable_working_order_ids.append(details["id"])
        if working_another_expiry and not another_expiry:
            restrictions.append(f"Another {instrument.symbol} expiry has working orders on this account.")

        with self._market_lock:
            self._market_contract = profile.contract if contract_active else None
            self._active_instrument = instrument if contract_active else None
        selected_position = selected_positions[0] if len(selected_positions) == 1 else {}
        return Snapshot(
            account=str(profile.account_id), mode="simulated", instrument=profile.contract,
            balance=_number(account.get("balance")), currency="USD", position=net_position, gross_position=gross_position,
            pending_orders=len(working_orders), can_trade=not restrictions,
            note=" ".join(restrictions) if restrictions else "TopstepX simulated account.",
            can_manage=can_manage, working_order_ids=tuple(working_order_ids),
            cancelable_working_order_ids=tuple(cancelable_working_order_ids),
            contract_pending_orders=len(working_order_ids),
            working_buy_quantity=remaining["buy"], working_sell_quantity=remaining["sell"],
            tick_size=instrument.tick_size, tick_value=instrument.tick_value,
            symbol=instrument.symbol, instrument_name=instrument.name,
            position_id=selected_position.get("id"), position_timestamp=selected_position.get("timestamp"),
            average_price=selected_position.get("average_price"),
        )

    def submit(self, order: MarketOrder, authorize: Callable[[], None]) -> Receipt:
        profile = self._profile()
        if not profile.allow_orders:
            raise OrderRejected("TopstepX order submission is disabled in local configuration.")
        if order.side not in ("buy", "sell") or not _strict_positive_int(order.quantity):
            raise OrderRejected("TopstepX requires a buy or sell for a whole number of futures contracts.")
        if order.kind not in ("market", "limit", "stop"):
            raise OrderRejected("TopstepX supports market, limit and stop entries.")
        payload = {
            "accountId": profile.account_id,
            "contractId": profile.contract,
            "type": ORDER_TYPES[order.kind],
            "side": 0 if order.side == "buy" else 1,
            "size": order.quantity,
            "customTag": f"nqresearch-{order.request_id}",
        }
        if order.kind not in PRICE_FIELDS and order.price is not None:
            raise OrderRejected("TopstepX market orders do not take an entry price.")

        direction = 1 if order.side == "buy" else -1
        for field, ticks, multiplier, kind in (
            ("stopLossBracket", order.stop_loss_ticks, -direction, "stop"),
            ("takeProfitBracket", order.take_profit_ticks, direction, "limit"),
        ):
            if ticks is not None:
                if not _strict_positive_int(ticks) or ticks >= 2**31:
                    raise OrderRejected("TopstepX bracket distances must be positive whole ticks.")
                payload[field] = {"ticks": multiplier * ticks, "type": ORDER_TYPES[kind]}

        tick_size = self._ticket_tick(profile)
        if order.kind in PRICE_FIELDS:
            payload[PRICE_FIELDS[order.kind]] = _order_price(order.price, tick_size)
        token = self._access_token(profile.credentials)
        authorize()
        try:
            data = self._post("/api/Order/place", payload, token)
        except TransportError:
            raise OrderUncertain("TopstepX did not confirm the order. Check your account before another order.") from None

        if isinstance(data, dict) and type(data.get("errorCode")) is int:
            broker_order = data.get("orderId")
            order_id = str(broker_order) if _strict_positive_int(broker_order) else None
            code = data["errorCode"]

            if _success(data) and order_id is not None:
                message = ("TopstepX accepted the order." if order.kind == "market"
                           else f"TopstepX accepted the {order.kind} order.")
                return Receipt(order_id=order_id, status="accepted", message=message)
            if code == 6 and order_id is not None:
                return Receipt(order_id=order_id, status="pending", message="TopstepX is processing the order.")
            if data.get("success") is False and code in REJECTION_CODES:
                message = f"TopstepX order rejected ({code}, {REJECTION_CODES[code]})."
                if code == 2 and data.get("errorMessage") == BRACKET_MODE_REJECTION:
                    message = "TopstepX rejected the attached brackets. Enable Auto OCO Brackets for this account."
                if order_id is not None:
                    message += f" TopstepX order ID {order_id}."
                raise OrderRejected(message)
            if order_id is not None:
                return Receipt(order_id=order_id, status="unknown", message=(
                    "TopstepX could not confirm order status. Check the account before another order."
                ))

        raise OrderUncertain("TopstepX did not confirm the order. Check your account before another order.")

    def verify_submitted(self, order: MarketOrder, order_id: str) -> str | None:
        """Read the exact order by ID when fills cannot be attributed from account totals."""
        if (not isinstance(order_id, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", order_id)
                or int(order_id) >= 2**63):
            return None
        profile = self._profile()
        item = self._read(profile.credentials, "/api/Order/searchById",
                          {"accountId": profile.account_id, "orderId": int(order_id)}, "order", dict)
        if (_broker_id(item.get("id")) != order_id
                or type(item.get("accountId")) is not int or item["accountId"] != profile.account_id
                or item.get("contractId") != profile.contract
                or item.get("customTag") != f"nqresearch-{order.request_id}"):
            return None
        details = self._order_details(item)
        if ((details["kind"], details["side"], details["quantity"]) != (order.kind, order.side, order.quantity)
                or (order.kind in PRICE_FIELDS and details["price"] != order.price)):
            return None

        filled, status = details["filled_quantity"], item.get("status")
        if type(status) is not int or filled is None:
            return None
        if status == 2 and filled == order.quantity:
            return "filled"
        if status in (3, 4) and 0 < filled < order.quantity:
            return "partial"
        if filled == 0 and status in (3, 4, 5):
            return {3: "cancelled", 4: "expired", 5: "rejected"}[status]
        if status in WORKING_STATUSES and order.kind in PRICE_FIELDS and filled < order.quantity:
            return "working"
        return None

    @staticmethod
    def _order_details(item: dict) -> dict:
        order_id, side, size = _broker_id(item.get("id")), _side(item.get("side")), item.get("size")
        if order_id is None or side is None or not _strict_positive_int(size):
            raise PlatformError("TopstepX returned an unrecognized working order.")
        order_type = item.get("type")
        kind = ORDER_KINDS.get(order_type, "unknown") if type(order_type) is int else "unknown"
        state_code = item.get("status")
        status = WORKING_STATUSES.get(state_code, "unknown") if type(state_code) is int else "unknown"
        price_field = PRICE_FIELDS.get(kind, "stopPrice")
        price = _price(item.get(price_field))
        filled = item.get("fillVolume")
        reported_fill_size = filled if type(filled) is int and 0 <= filled <= size else None
        can_cancel = reported_fill_size != size and (
            status in ("open", "suspended")
            or (status == "pending" and kind in ("stop", "limit", "stop_limit")
                and reported_fill_size is not None)
        )
        return {
            "id": order_id, "side": side, "kind": kind, "quantity": size, "price": price,
            "status": status, "filled_quantity": reported_fill_size,
            "parent_order_id": _broker_id(item.get("parentOrderId")),
            "linked_order_id": _broker_id(item.get("linkedOrderId")),
            "timestamp": _iso_timestamp(item.get("creationTimestamp")),
            "can_cancel": can_cancel,
            "can_modify": can_cancel and status == "open" and kind in PRICE_FIELDS and price is not None,
        }

    @staticmethod
    def _position_details(item: dict) -> dict:
        side, size = _position_side(item.get("type")), item.get("size")
        if side is None or not _strict_positive_int(size):
            raise PlatformError("TopstepX returned an unrecognized futures position.")
        return {
            "id": _broker_id(item.get("id")), "side": side, "quantity": size,
            "average_price": _price(item.get("averagePrice")),
            "timestamp": _iso_timestamp(item.get("creationTimestamp")),
        }

    def _recent_fills(self, profile: _Profile) -> list[dict]:
        start = datetime.now(timezone.utc) - timedelta(days=RECENT_FILL_DAYS)
        rows = self._account_rows(profile, "/api/Trade/search", "trades", startTimestamp=start.isoformat())
        fills = []
        for item in rows:
            if item["contractId"] != profile.contract or item.get("voided") is True:
                continue
            fill_id, order_id = _broker_id(item.get("id")), _broker_id(item.get("orderId"))
            side, size = _side(item.get("side")), item.get("size")
            price = _price(item.get("price"))
            timestamp = _iso_timestamp(item.get("creationTimestamp"))
            if (fill_id is None or order_id is None or side is None
                    or not _strict_positive_int(size) or price is None or timestamp is None):
                raise PlatformError("TopstepX returned an unrecognized futures fill.")
            fills.append({
                "id": fill_id, "order_id": order_id, "side": side, "quantity": size,
                "price": price, "timestamp": timestamp, "pnl": _number(item.get("profitAndLoss")),
                "fees": _number(item.get("fees")), "commissions": _number(item.get("commissions")),
                "opening": "profitAndLoss" in item and item["profitAndLoss"] is None,
            })
        fills.sort(key=lambda fill: (fill["timestamp"], int(fill["id"])), reverse=True)
        return fills

    @staticmethod
    def _position_bracket_ids(position: dict, orders: list[dict], fills: list[dict]) -> dict[str, str]:
        opened, average = position["timestamp"], position["average_price"]
        if position["id"] is None or opened is None or average is None:
            return {}
        entry_side = "buy" if position["side"] == "long" else "sell"
        children = [order for order in orders if order["parent_order_id"] is not None
                    and order["side"] != entry_side and order["price"] is not None
                    and order["kind"] in ("stop", "limit") and order["status"] == "open"
                    and order["quantity"] == position["quantity"] and order["filled_quantity"] == 0]
        if not children:
            return {}
        # Keep the chart's existing millisecond timestamp matching precision.
        opened_ms = opened[:23]
        opening = []
        for fill in fills:
            if fill["timestamp"][:23] < opened_ms:
                break
            opening.append(fill)
        # ProjectX reports opening legs separately. Prove that one order's
        # opening fills explain the exact position, including split fills.
        if not opening or opening[-1]["timestamp"][:23] != opened_ms:
            return {}
        parent = opening[0]["order_id"]
        if (any(not fill["opening"] or fill["side"] != entry_side or fill["order_id"] != parent
                for fill in opening) or len({fill["id"] for fill in opening}) != len(opening)):
            return {}
        quantity = sum(fill["quantity"] for fill in opening)
        if quantity != position["quantity"] or not isclose(
            fsum(fill["price"] * (fill["quantity"] / quantity) for fill in opening),
            average, rel_tol=0.0, abs_tol=1e-8,
        ):
            return {}
        bracket_ids = {}
        for field, kind in (("stop", "stop"), ("target", "limit")):
            matches = [order["id"] for order in children
                       if order["parent_order_id"] == parent and order["kind"] == kind and order["id"] != parent]
            if len(matches) == 1:
                bracket_ids[field] = matches[0]
        return bracket_ids

    def trade_details(self, include_fills: bool = True) -> dict:
        """Read the selected expiry and account using its existing login."""
        profile = self._profile()
        working_orders, positions = self._snapshot_exposure(profile)
        account_orders = [{**self._order_details(item), "contract_id": item["contractId"]} for item in working_orders]
        account_positions = [{**self._position_details(item), "contract_id": item["contractId"]} for item in positions]
        orders = [{key: value for key, value in item.items() if key != "contract_id"}
                  for item in account_orders if item["contract_id"] == profile.contract]
        selected_positions = [{key: value for key, value in item.items() if key != "contract_id"}
                              for item in account_positions if item["contract_id"] == profile.contract]
        fills = []
        fills_error = None
        if include_fills:
            try:
                fills = self._recent_fills(profile)
            except PlatformError as error:
                fills_error = str(error)
        if len(selected_positions) == 1:
            position = selected_positions[0]
            position["bracket_order_ids"] = self._position_bracket_ids(position, orders, fills)
        display_fills = [{key: value for key, value in fill.items() if key != "opening"}
                         for fill in fills[:RECENT_FILL_LIMIT]]
        return {"orders": orders, "positions": selected_positions, "fills": display_fills, "fills_error": fills_error,
                "account_orders": account_orders, "account_positions": account_positions,
                "working_order_count": len(account_orders), "contract_working_order_count": len(orders)}

    def _working_order(self, profile: _Profile, order_id: str) -> dict:
        if (not isinstance(order_id, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", order_id)
                or int(order_id) >= 2**63):
            raise OrderRejected("Choose a valid TopstepX order ID.")
        matches = [item for item in self._working_orders(profile)
                   if item["contractId"] == profile.contract and _broker_id(item.get("id")) == order_id]
        if len(matches) != 1:
            raise OrderRejected("This TopstepX order is no longer working on the selected futures contract.")
        return self._order_details(matches[0])

    def _manage_profile(self) -> _Profile:
        profile = self._profile()
        if not profile.allow_orders:
            raise OrderRejected("TopstepX order management is disabled in local configuration.")
        return profile

    def _manage(
        self, profile: _Profile, path: str, payload: dict, authorize: Callable[[], None], *,
        label: str, pending_code: int, rejection_codes: tuple[int, ...], order_id: str | None = None,
    ) -> Receipt:
        token = self._access_token(profile.credentials)
        authorize()
        unconfirmed = f"TopstepX did not confirm the {label}. Check the account before trying again."
        try:
            data = self._post(path, {"accountId": profile.account_id, **payload}, token)
        except TransportError:
            raise OrderUncertain(unconfirmed) from None
        if _success(data):
            return Receipt(order_id, "accepted", f"TopstepX accepted the {label}.")
        if isinstance(data, dict) and data.get("success") is False and type(data.get("errorCode")) is int:
            code = data["errorCode"]
            if code == pending_code:
                return Receipt(order_id, "pending", f"TopstepX is processing the {label}.")
            if code in rejection_codes:
                raise OrderRejected(f"TopstepX rejected the {label} (code {code}).")
        raise OrderUncertain(unconfirmed)

    def cancel_order(self, order_id: str, authorize: Callable[[], None]) -> Receipt:
        profile = self._manage_profile()
        if not self._working_order(profile, order_id)["can_cancel"]:
            raise OrderRejected("TopstepX has not confirmed that this order can be cancelled.")
        return self._manage(
            profile, "/api/Order/cancel", {"orderId": int(order_id)}, authorize,
            label="order cancellation", pending_code=4, rejection_codes=(1, 2, 3, 6), order_id=order_id,
        )

    def modify_order(
        self, order_id: str, price: float, authorize: Callable[[], None], *, expected_price: float,
        expected_side: str | None = None, expected_quantity: int | None = None,
        expected_kind: str | None = None, expected_filled_quantity: int | None = None,
    ) -> Receipt:
        profile = self._manage_profile()
        tick_size = self._ticket_tick(profile)
        price = _order_price(price, tick_size)
        expected_price = _order_price(expected_price, tick_size)
        order = self._working_order(profile, order_id)
        if not order["can_modify"]:
            raise OrderRejected("Only open TopstepX limit and stop orders can be repriced here.")
        if order["price"] != expected_price:
            raise OrderRejected("The TopstepX order price has changed. Refresh and review the order.")
        expected = {"side": expected_side, "quantity": expected_quantity, "kind": expected_kind,
                    "filled_quantity": expected_filled_quantity}
        if any(value is not None and order[field] != value for field, value in expected.items()):
            raise OrderRejected("The TopstepX working order has changed. Refresh and review the order.")
        return self._manage(
            profile, "/api/Order/modify", {"orderId": int(order_id), PRICE_FIELDS[order["kind"]]: price}, authorize,
            label="order modification", pending_code=4, rejection_codes=(1, 2, 3, 6), order_id=order_id,
        )

    def _confirm_close_position(
        self, profile: _Profile, *, expected_side: str, expected_quantity: int, expected_position_id: str | None,
        expected_position_timestamp: str | None, expected_average_price: float | None,
    ) -> dict:
        if expected_side not in ("long", "short") or not _strict_positive_int(expected_quantity):
            raise OrderRejected("Choose a valid size for the open TopstepX position.")
        if any(order["contractId"] == profile.contract for order in self._working_orders(profile)):
            raise OrderRejected("Cancel working orders on this TopstepX contract before closing the position.")
        positions = [self._position_details(item) for item in self._positions(profile)
                     if item["contractId"] == profile.contract]
        expected = {"side": expected_side, "quantity": expected_quantity, "id": expected_position_id,
                    "timestamp": expected_position_timestamp, "average_price": expected_average_price}
        if len(positions) != 1 or any(value is not None and positions[0][key] != value for key, value in expected.items()):
            raise OrderRejected("The TopstepX position has changed. Refresh and review the position.")
        return positions[0]

    def verify_protected_position(
        self, *, expected_side: str, expected_quantity: int, expected_position_id: str,
        expected_position_timestamp: str, expected_average_price: float | None = None,
    ) -> dict:
        """Verify a protection target from current broker data without submitting."""
        return self._confirm_close_position(
            self._manage_profile(), expected_side=expected_side, expected_quantity=expected_quantity,
            expected_position_id=expected_position_id, expected_position_timestamp=expected_position_timestamp,
            expected_average_price=expected_average_price,
        )

    def close_position(
        self, authorize: Callable[[], None], quantity: int | None = None, *,
        expected_side: str, expected_quantity: int, expected_position_id: str | None = None,
        expected_position_timestamp: str | None = None, expected_average_price: float | None = None,
    ) -> Receipt:
        profile = self._manage_profile()
        if quantity is not None and (not _strict_positive_int(quantity) or not _strict_positive_int(expected_quantity)
                                     or quantity > expected_quantity):
            raise OrderRejected("Choose a valid size for the open TopstepX position.")
        self._confirm_close_position(
            profile, expected_side=expected_side, expected_quantity=expected_quantity,
            expected_position_id=expected_position_id, expected_position_timestamp=expected_position_timestamp,
            expected_average_price=expected_average_price,
        )
        if quantity is not None:
            return self._manage(
                profile, "/api/Position/partialCloseContract",
                {"contractId": profile.contract, "size": quantity}, authorize,
                label="partial position close", pending_code=7, rejection_codes=(1, 2, 3, 4, 5, 6, 9),
            )
        return self._manage(
            profile, "/api/Position/closeContract", {"contractId": profile.contract}, authorize,
            label="position close", pending_code=6, rejection_codes=(1, 2, 3, 4, 5, 8),
        )
