"""MetaTrader 5 desktop terminal integration for native CME NQ futures."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import import_module
import math
import re
from threading import Lock
from time import time
from types import ModuleType

from ..models import POINT_VALUE, TICK_SIZE
from .base import MarketOrder, OrderRejected, OrderUncertain, PlatformError, Receipt, Snapshot


# The SDK has process-global terminal state. Hold the lock across the entire
# preflight and submission so another dashboard poll cannot detach the terminal.
_TERMINAL_LOCK = Lock()
_NQ_MATURITY = re.compile(r"@?NQ[HMUZ](?:[0-9]{4}|[0-9]{2}|[0-9])(?:[._-][A-Z0-9]+)?")
_CME_EXCHANGES = {"CME", "XCME", "CMEGROUP", "CMEGLOBEX", "CHICAGOMERCANTILEEXCHANGE"}
_ACCOUNT_MODES = {0: "demo", 1: "contest", 2: "live"}
# Some trading server rejections have a documented outcome. Treat transport
# failures, generic errors, locked requests, and new codes as indeterminate.
_REJECTION_CODES = frozenset({
    10004, 10006, 10007, 10013, 10014, 10015, 10016, 10017, 10018, 10019,
    10020, 10021, 10022, 10024, 10026, 10027, 10029, 10030, 10032,
    10033, 10034, 10035, 10036, 10038, 10039, 10040, 10041, 10042, 10043,
    10044, 10045, 10046,
})


def _sdk() -> ModuleType:
    try:
        return import_module("MetaTrader5")
    except (ImportError, OSError) as exc:
        raise PlatformError(
            "Install the MetaTrader5 Python package on Windows x64 and open the desktop terminal."
        ) from exc


def _number(value: object) -> float | None:
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return None


class MetaTrader5:
    """Discover a terminal account and pin its exact login and server for routing."""

    key = "metatrader"

    def __init__(self, env: Mapping[str, str]) -> None:
        account_id = env.get("NQ_MT5_ACCOUNT_ID", "").strip()
        self._login = int(account_id) if re.fullmatch(r"[0-9]{1,20}", account_id) else 0
        if account_id and not self._login:
            raise PlatformError("MetaTrader 5 requires a numeric account ID.")
        self._server = env.get("NQ_MT5_SERVER", "").strip()
        self._symbol = env.get("NQ_MT5_SYMBOL", "").strip()
        self._terminal_path = env.get("NQ_MT5_TERMINAL_PATH", "").strip()
        self._password = env.get("NQ_MT5_PASSWORD", "")

    @contextmanager
    def _terminal(self, *, discover: bool = False) -> Iterator[ModuleType]:
        if not discover and not (self._login and self._server):
            raise PlatformError("Select the discovered MetaTrader 5 account and server first.")
        if discover and self._password and not (self._login and self._server):
            raise PlatformError("Enter the account login and broker server when supplying a MetaTrader 5 password.")
        with _TERMINAL_LOCK:
            mt5 = _sdk()
            args = (self._terminal_path,) if self._terminal_path else ()
            login = {"login": self._login, "server": self._server, "password": self._password} if (
                discover and self._password
            ) else {}
            if not mt5.initialize(*args, timeout=5_000, **login):
                raise PlatformError("Could not connect to MetaTrader 5. Check the desktop terminal.")
            try:
                yield mt5
            finally:
                mt5.shutdown()

    def _account(self, mt5: ModuleType):
        account = mt5.account_info()
        if account is None:
            raise PlatformError("MetaTrader 5 did not return account information.")
        if ((self._login and account.login != self._login)
                or (self._server and account.server != self._server)):
            raise PlatformError("The current MetaTrader 5 login or server differs from the configured account.")
        return account

    def discover(self) -> dict:
        with self._terminal(discover=True) as mt5:
            terminal = mt5.terminal_info()
            if not terminal or not terminal.connected:
                raise PlatformError("The MetaTrader 5 terminal is disconnected from its broker.")
            account = self._account(mt5)
            if (type(account.login) is not int or account.login <= 0
                    or not isinstance(account.server, str) or not account.server):
                raise PlatformError("MetaTrader 5 did not confirm a logged-in trading account.")
            symbols = mt5.symbols_get(group="NQ*,@NQ*")
            if symbols is None:
                raise PlatformError("MetaTrader 5 did not return the broker's symbol list.")
            contracts = sorted(
                (symbol for symbol in symbols if not self._instrument_note(mt5, account, symbol)),
                key=lambda symbol: (symbol.expiration_time, symbol.name),
            )
            return {
                "fields": {
                    "NQ_MT5_ACCOUNT_ID": [{"value": str(account.login), "label": str(account.login)}],
                    "NQ_MT5_SERVER": [{"value": account.server, "label": account.server}],
                    "NQ_MT5_SYMBOL": [{
                        "value": symbol.name,
                        "label": f"{symbol.name} · {datetime.fromtimestamp(symbol.expiration_time, UTC):%Y-%m-%d}",
                    } for symbol in contracts],
                },
                "note": "MetaTrader 5 account verified." if contracts else
                "Account verified. This broker did not expose a verifiable native CME NQ contract.",
            }

    def _instrument(self, mt5: ModuleType, account):
        if not _NQ_MATURITY.fullmatch(self._symbol.upper()):
            return None, "Configure an exact quarterly E-mini NQ contract symbol."
        symbol = mt5.symbol_info(self._symbol)
        if symbol is None:
            return None, "The broker does not expose the configured NQ contract."
        if not symbol.visible:
            if not mt5.symbol_select(self._symbol, True):
                return None, "The configured NQ contract could not be selected in Market Watch."
            symbol = mt5.symbol_info(self._symbol)
            if symbol is None:
                return None, "The configured NQ contract is unavailable after selection."

        if symbol.name != self._symbol:
            return None, "MetaTrader 5 returned a different contract from the selected symbol."
        note = self._instrument_note(mt5, account, symbol)
        return (None, note) if note else (symbol, "")

    @staticmethod
    def _instrument_note(mt5: ModuleType, account, symbol) -> str:
        # The Python extension may omit symbol constants that are defined by
        # MQL5. The trade calculation mode for exchange futures is 33.
        exchange_futures = getattr(mt5, "SYMBOL_CALC_MODE_EXCH_FUTURES", 33)
        exchange = re.sub("[^A-Z0-9]", "", str(getattr(symbol, "exchange", "")).upper())
        expiry = _number(getattr(symbol, "expiration_time", None))
        if (
            not _NQ_MATURITY.fullmatch(symbol.name.upper())
            or getattr(symbol, "custom", None) is not False
            or symbol.trade_calc_mode != exchange_futures
            or exchange not in _CME_EXCHANGES
            or symbol.trade_tick_size != TICK_SIZE
            or getattr(symbol, "currency_profit", None) != "USD"
            or expiry is None or not time() < expiry < 253402214400
        ):
            return "The broker metadata could not verify an unexpired CME E-mini NQ futures contract."
        if getattr(account, "currency", None) != "USD":
            return "A USD account is required to verify the NQ dollar tick value."
        expected_tick_value = POINT_VALUE * TICK_SIZE
        if _number(symbol.trade_tick_value) != expected_tick_value:
            return "The broker lot does not match one E-mini NQ contract's dollar tick value."
        return ""

    @staticmethod
    def _filling_mode(mt5: ModuleType, symbol) -> int | None:
        exchange = getattr(mt5, "SYMBOL_TRADE_EXECUTION_EXCHANGE", 3)
        if symbol.trade_exemode != exchange:
            return None
        flags = symbol.filling_mode
        if flags & getattr(mt5, "SYMBOL_FILLING_FOK", 1):
            return mt5.ORDER_FILLING_FOK
        if flags & getattr(mt5, "SYMBOL_FILLING_IOC", 2):
            return mt5.ORDER_FILLING_IOC
        return None

    @staticmethod
    def _order_permission(mt5: ModuleType, account, symbol) -> str:
        terminal = mt5.terminal_info()
        if not terminal or not terminal.connected:
            return "The terminal is disconnected."
        if terminal.tradeapi_disabled or not (terminal.trade_allowed and account.trade_allowed and account.trade_expert):
            return "Enable algorithmic trading and external Python trading in the MetaTrader 5 terminal."
        if account.trade_mode not in _ACCOUNT_MODES:
            return "The MetaTrader 5 account type is unavailable."
        if account.margin_mode != getattr(mt5, "ACCOUNT_MARGIN_MODE_EXCHANGE", 1):
            return "Order routing requires an exchange-netting account."
        if (
            symbol.trade_mode != getattr(mt5, "SYMBOL_TRADE_MODE_FULL", 4)
            or not symbol.order_mode & getattr(mt5, "SYMBOL_ORDER_MARKET", 1)
        ):
            return "The broker does not currently allow both directions of market orders on this contract."
        if MetaTrader5._filling_mode(mt5, symbol) is None:
            return "Order routing requires exchange execution with immediate-or-cancel or fill-or-kill."
        return ""

    def _exposure(self, mt5: ModuleType) -> tuple[float, float, int]:
        positions = mt5.positions_get(symbol=self._symbol)
        pending = mt5.orders_get(symbol=self._symbol)
        if positions is None or pending is None:
            raise PlatformError("MetaTrader 5 could not verify positions and pending orders.")
        signed = []
        for position in positions:
            volume = _number(position.volume)
            if volume is None or volume <= 0 or not volume.is_integer():
                raise PlatformError("MetaTrader 5 positions have unsupported fractional or invalid volume.")
            if position.type == mt5.POSITION_TYPE_BUY:
                signed.append(volume)
            elif position.type == mt5.POSITION_TYPE_SELL:
                signed.append(-volume)
            else:
                raise PlatformError("MetaTrader 5 returned an unknown position direction.")
        return math.fsum(signed), math.fsum(map(abs, signed)), len(pending)

    def snapshot(self) -> Snapshot:
        with self._terminal() as mt5:
            account = self._account(mt5)
            symbol, note = self._instrument(mt5, account)
            values = {
                "account": str(account.login),
                "mode": _ACCOUNT_MODES.get(account.trade_mode, "unknown"),
                "instrument": self._symbol or "—",
                "balance": _number(account.balance),
                "currency": account.currency,
            }
            if note:
                return Snapshot(**values, note=note)
            try:
                position, gross, pending = self._exposure(mt5)
            except PlatformError as exc:
                return Snapshot(**values, note=str(exc))
            permission = self._order_permission(mt5, account, symbol)
            if pending and not permission:
                permission = "Resolve pending orders on this NQ contract before routing another order."
            return Snapshot(
                **values, position=position, gross_position=gross, pending_orders=pending,
                can_trade=not permission, note=permission or f"Connected to MetaTrader 5 ({self._server}).",
            )

    def submit(self, order: MarketOrder, authorize: Callable[[], None]) -> Receipt:
        if order.side not in {"buy", "sell"} or type(order.quantity) is not int or order.quantity <= 0:
            raise OrderRejected("MetaTrader 5 requires buy or sell and a positive whole-contract quantity.")
        with self._terminal() as mt5:
            account = self._account(mt5)
            symbol, note = self._instrument(mt5, account)
            if note:
                raise OrderRejected(note)
            permission = self._order_permission(mt5, account, symbol)
            if permission:
                raise OrderRejected(permission)

            minimum = _number(symbol.volume_min)
            maximum = _number(symbol.volume_max)
            step = _number(symbol.volume_step)
            if (
                minimum is None or maximum is None or step is None or step <= 0
                or not minimum <= order.quantity <= maximum
            ):
                raise OrderRejected("Order size is outside the broker's volume limits for this contract.")
            steps = (order.quantity - minimum) / step
            if not math.isclose(steps, round(steps), rel_tol=0.0, abs_tol=1e-8):
                raise OrderRejected("Order size does not match the broker's lot increment.")

            tick = mt5.symbol_info_tick(self._symbol)
            buy = order.side == "buy"
            price = _number(getattr(tick, "ask" if buy else "bid", None))
            if price is None or price <= 0:
                raise OrderRejected("MetaTrader 5 did not provide an executable bid or ask.")
            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": self._symbol,
                "volume": float(order.quantity),
                "type": mt5.ORDER_TYPE_BUY if buy else mt5.ORDER_TYPE_SELL,
                "price": price,
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": self._filling_mode(mt5, symbol),
                "comment": "NQ-" + re.sub(r"[^A-Za-z0-9]", "", order.request_id)[:24],
            }
            check = mt5.order_check(request)
            if check is None:
                raise OrderRejected("MetaTrader 5 could not preflight the order.")
            if check.retcode != 0:
                raise OrderRejected(f"MetaTrader 5 preflight rejected the order (code {check.retcode}).")

            position, gross, pending = self._exposure(mt5)
            if pending:
                raise OrderRejected("Resolve pending orders on this NQ contract before routing another order.")
            if gross != abs(position) or (order.expected_position is not None and position != order.expected_position):
                raise OrderRejected("MetaTrader 5 exposure differs from the order preview. Refresh the account.")
            self._account(mt5)
            authorize()
            try:
                result = mt5.order_send(request)
            except Exception as exc:
                raise OrderUncertain("MetaTrader 5 response unavailable. Check terminal order history.") from exc

            retcode = getattr(result, "retcode", None)
            status = {
                mt5.TRADE_RETCODE_PLACED: "accepted",
                mt5.TRADE_RETCODE_DONE: "filled",
                mt5.TRADE_RETCODE_DONE_PARTIAL: "partial",
            }.get(retcode)
            if status:
                ticket = getattr(result, "order", 0) or getattr(result, "deal", 0)
                return Receipt(order_id=str(ticket) if ticket else None, status=status,
                               message=f"MetaTrader 5 trade server code {retcode}.")
            if retcode in _REJECTION_CODES:
                raise OrderRejected(f"MetaTrader 5 rejected the order (code {retcode}).")
            raise OrderUncertain(
                f"MetaTrader 5 order outcome is unconfirmed (code {retcode}). Check terminal order history."
            )
