"""Track local market-close rules and save their levels for explicit rearming."""

from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock, Thread
import json
import os

from .market import ExitTrade, LiveMarket, MarketSource
from .platforms.topstepx import is_tick_price
from .trading import GateError, TradeController


_POSITION_FIELDS = ("account", "contract_id", "position_id", "position_timestamp",
                    "side", "quantity", "average_price", "tick_size")
_MAX_SAVED_PLANS = 64
_SAVED_MESSAGE = "Saved dashboard exits are inactive. Re-arm them to protect this position."
_VERIFYING_MESSAGE = "Saved dashboard exits are inactive."


@dataclass(frozen=True, slots=True)
class ExitRule:
    scope: dict
    observation: ExitTrade
    stop: float | None = None
    target: float | None = None
    phase: str = "armed"
    message: str = "Dashboard tracks live trades and sends a market close at the trigger."
    trigger_field: str | None = None
    trigger_price: float | None = None


@dataclass(frozen=True, slots=True)
class ExitLevels:
    stop: float | None
    target: float | None


def _position_key(scope: dict) -> tuple | None:
    account, contract, position, timestamp, side, quantity, average, tick = (
        scope.get(key) for key in _POSITION_FIELDS
    )
    if (not all(isinstance(value, str) and 0 < len(value) <= 96
                for value in (account, contract, position, timestamp))
            or side not in ("long", "short") or type(quantity) is not int or quantity <= 0
            or not all(type(value) in (int, float) and 0 < value <= 1e308
                       for value in (average, tick))):
        return None
    return account, contract, position, timestamp, side, quantity, average, tick


def _scope_is_current(scope: dict, state: dict) -> bool:
    snapshot = state.get("snapshot") or {}
    pending = snapshot.get("contract_pending_orders")
    if pending is None:
        pending = snapshot.get("pending_orders")
    return (state.get("armed") is True and state.get("platform") == "topstepx"
            and state.get("allow_broker_orders") is True and not state.get("review_required")
            and all(scope[key] == state.get(key) for key in
                    ("connection_revision", "authorization_generation", "trade_revision"))
            and snapshot.get("account") == scope["account"] and snapshot.get("instrument") == scope["contract_id"]
            and pending == 0
            and snapshot.get("position") == scope["quantity"] * (1 if scope["side"] == "long" else -1)
            and snapshot.get("gross_position") == scope["quantity"]
            and all(snapshot.get(key) in (None, scope[key])
                    for key in ("position_id", "position_timestamp", "average_price")))


def _field_hit(side: str, field: str, level: float, price: float) -> bool:
    lower = (side == "long") == (field == "stop")
    return price <= level if lower else price >= level


def _same_feed(observed: ExitTrade | None, reference: ExitTrade) -> bool:
    return (observed is not None and observed.revision == reference.revision
            and observed.continuity == reference.continuity
            and observed.trade.contract_id == reference.trade.contract_id)


class DashboardProtection:
    """Share one armed rule across chart windows and retain inactive plans locally."""

    def __init__(self, controller: TradeController, market: LiveMarket, *,
                 storage: Path | None = None, storage_writable: bool = True) -> None:
        self._controller = controller
        self._market = market
        self._lock = Lock()
        self._revision = 0
        self._rule: ExitRule | None = None
        self._worker: Thread | None = None
        self._closed = False
        self._storage = storage
        self._storage_writable = storage_writable
        self._plans = self._load_plans()
        market.observe_exit_trades(self.observe, self.keeps_feed_alive)

    def _load_plans(self) -> dict[tuple, ExitLevels]:
        if self._storage is None:
            return {}
        try:
            with self._storage.open("r", encoding="utf-8") as stream:
                rows = json.loads(stream.read(131_072))
        except (OSError, ValueError, RecursionError):
            return {}
        plans = {}
        if isinstance(rows, list):
            for row in rows[-_MAX_SAVED_PLANS:]:
                if not isinstance(row, dict) or (key := _position_key(row)) is None:
                    continue
                levels = ExitLevels(row.get("stop"), row.get("target"))
                if (levels.stop is not None or levels.target is not None) and all(
                    level is None or is_tick_price(level, key[-1]) for level in (levels.stop, levels.target)
                ):
                    plans[key] = levels
        return plans

    def _set_plan(self, key: tuple, levels: ExitLevels | None) -> None:
        if self._plans.get(key) == levels:
            return
        plans = dict(self._plans)
        plans.pop(key, None)
        if levels is not None:
            plans[key] = levels
            if len(plans) > _MAX_SAVED_PLANS:
                plans.pop(next(iter(plans)))
        if self._storage is not None:
            if not self._storage_writable:
                raise GateError("Start the dashboard with broker order access to change saved exits.")
            temporary = None
            try:
                self._storage.parent.mkdir(parents=True, exist_ok=True)
                with NamedTemporaryFile("w", encoding="utf-8", dir=self._storage.parent, delete=False) as stream:
                    temporary = Path(stream.name)
                    json.dump([dict(zip(_POSITION_FIELDS, position), stop=plan.stop, target=plan.target)
                               for position, plan in plans.items()], stream, separators=(",", ":"), allow_nan=False)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self._storage)
            except OSError:
                raise GateError("Could not save the dashboard exit levels. Check local storage and try again.") from None
            finally:
                if temporary is not None:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        pass
        self._plans = plans

    def _change(self, rule: ExitRule | None) -> None:
        self._rule = rule
        self._revision += 1

    def _saved_position(self, state: dict, *, allow_stale: bool = False) -> tuple | None:
        if not self._plans:
            return None
        position = self._controller.protection_position(state, allow_stale=allow_stale)
        if position is None:
            return None
        snapshot = state.get("snapshot") or {}
        return _position_key({
            "account": snapshot.get("account"), "contract_id": snapshot.get("instrument"),
            "position_id": position.get("id"), "position_timestamp": position.get("timestamp"),
            "side": position.get("side"), "quantity": position.get("quantity"),
            "average_price": position.get("average_price"), "tick_size": snapshot.get("tick_size"),
        })

    def _status(self, state: dict, observed: ExitTrade | None, position: tuple | None = None,
                *, verified: bool = True) -> dict:
        rule = self._rule
        snapshot = state.get("snapshot") or {}
        live = (observed is not None and observed.revision == state.get("connection_revision")
                and observed.trade.contract_id == snapshot.get("instrument"))
        available = bool(
            live and state.get("platform") == "topstepx" and state.get("armed") is True
            and state.get("allow_broker_orders") is True and not state.get("in_flight")
            and not state.get("review_required") and snapshot.get("can_manage")
            and not self._closed and (rule is None or rule.phase != "triggered")
        )
        scope = {
            "connection_revision": state.get("connection_revision"),
            "authorization_generation": state.get("authorization_generation"),
            "account": snapshot.get("account"), "contract_id": snapshot.get("instrument"),
        }
        if rule is not None and any(rule.scope[key] != scope[key] for key in
                                    ("connection_revision", "account", "contract_id")):
            rule = None
        if position is not None and rule is not None and position != _position_key(rule.scope):
            rule = None
        active = rule is not None and rule.phase in ("armed", "triggered")
        saved = self._plans.get(position) if position is not None else None
        show_saved = saved is not None and not active and (rule is None or rule.phase != "closed")
        if show_saved:
            identity = dict(zip(_POSITION_FIELDS, position))
            levels = saved
            phase, message = "saved", _SAVED_MESSAGE if verified else _VERIFYING_MESSAGE
            if rule is not None and rule.phase == "failed":
                phase, message = "failed", f"{rule.message} {message}"
        else:
            phase, message = (rule.phase, rule.message) if rule is not None else ("off", "")
            identity = rule.scope if rule is not None else {}
            levels = ExitLevels(rule.stop, rule.target) if active else ExitLevels(None, None)
        return {
            "revision": self._revision, "status": phase,
            "can_configure": available and (not show_saved or verified),
            "saved_levels": show_saved, "position_verified": show_saved and verified,
            "can_cancel_saved": show_saved and verified and self._storage_writable and not self._closed,
            "message": message,
            "connection_revision": scope.get("connection_revision"),
            "authorization_generation": scope.get("authorization_generation"),
            "account": scope.get("account"), "contract_id": scope.get("contract_id"),
            "position_id": identity.get("position_id"), "position_timestamp": identity.get("position_timestamp"),
            "side": identity.get("side"), "quantity": identity.get("quantity"),
            "average_price": identity.get("average_price"),
            "last_price": observed.trade.price if live else None,
            "stop": levels.stop, "target": levels.target,
            "trigger_field": rule.trigger_field if rule is not None else None,
            "trigger_price": rule.trigger_price if rule is not None else None,
        }

    def read(self) -> dict:
        checked = self._rule
        state = self._controller.state()
        position = self._saved_position(state)
        verified = position is not None
        if position is None:
            position = self._saved_position(state, allow_stale=True)
        with self._lock:
            observed = self._market.exit_trade()
            if checked is self._rule and checked is not None and checked.phase == "armed":
                if (not _scope_is_current(checked.scope, state)
                        or (verified and position != _position_key(checked.scope))):
                    self._suspend("The account, orders, or order placement changed. Confirm new protection.")
                elif not _same_feed(observed, checked.observation):
                    self._suspend("Live trade data paused or became stale. Confirm new protection.")
            return self._status(state, observed, position, verified=verified)

    def _suspend(self, message: str) -> None:
        current = self._rule
        if current is not None and current.phase == "armed":
            self._change(replace(current, phase="suspended", message=message))

    def configure(self, data: dict) -> dict:
        field = data.get("field")
        if field not in ("stop", "target") or data.get("confirmed") is not True:
            raise GateError("Confirm a dashboard stop loss or take profit.")
        return self._arm(data, field=field)

    def rearm(self, data: dict) -> dict:
        if data.get("confirmed") is not True:
            raise GateError("Confirm the saved dashboard exits before re-arming them.")
        return self._arm(data, field=None)

    def _arm(self, data: dict, *, field: str | None) -> dict:
        with self._lock:
            self._check_revision(data)
            reference = self._market.exit_trade()
        if reference is None:
            raise GateError("Start the live trade feed and wait for a fresh trade before setting protection.")
        scope = self._controller.verify_exit_position(data)
        position = _position_key(scope)
        if position is None:
            raise GateError("TopstepX could not verify the exact open position for dashboard exits.")
        price = data.get("price")
        if field is not None and not is_tick_price(price, scope["tick_size"]):
            raise GateError("Use a positive trigger price on the contract's tick grid.")
        state = self._controller.state()
        with self._lock:
            self._check_revision(data)
            observed = self._market.exit_trade()
            if (not _same_feed(observed, reference) or observed.revision != scope["connection_revision"]
                    or observed.trade.contract_id != scope["contract_id"]):
                raise GateError("Live trade data changed. Wait for fresh trades and review the trigger again.")
            if not _scope_is_current(scope, state):
                raise GateError("The account, orders, or order placement changed. Review the current position.")
            current = self._rule
            already_armed = (
                current is not None and current.phase == "armed" and current.scope == scope
                and _same_feed(observed, current.observation)
            )
            if field is None:
                saved = self._plans.get(position)
                if saved is None or already_armed:
                    raise GateError("Choose the inactive dashboard exits saved for this exact open position.")
                rule = ExitRule(scope, observed, stop=saved.stop, target=saved.target)
            else:
                saved = self._plans.get(position)
                other = "target" if field == "stop" else "stop"
                if not already_armed and saved is not None and getattr(saved, other) is not None:
                    raise GateError("Restore or remove the other saved exit before changing this level.")
                rule = replace(current, observation=observed) if already_armed else ExitRule(scope, observed)
                rule = replace(rule, **{field: price})
            if any(level is not None and _field_hit(scope["side"], key, level, observed.trade.price)
                   for key, level in (("stop", rule.stop), ("target", rule.target))):
                raise GateError("Use a stop on the loss side of the latest trade and a target on the profit side.")
            self._set_plan(position, ExitLevels(rule.stop, rule.target))
            self._change(rule)
            return self._status(state, observed)

    def _check_revision(self, data: dict) -> None:
        if self._closed:
            raise GateError("The dashboard is shutting down.")
        if type(data.get("revision")) is not int or data["revision"] != self._revision:
            raise GateError("The protection changed. Review the current chart levels.")
        if self._rule is not None and self._rule.phase == "triggered":
            raise GateError("The market-close request is in progress.")

    def cancel(self, data: dict) -> dict:
        state = self._controller.state()
        saved_position = self._saved_position(state)
        with self._lock:
            self._check_revision(data)
            rule = self._rule
            field = data.get("field")
            if field not in (None, "stop", "target") or any(
                data.get(key) != state.get(key) for key in ("connection_revision", "authorization_generation")
            ):
                raise GateError("Choose the current position's dashboard exits.")
            if rule is not None and rule.phase == "armed" and _scope_is_current(rule.scope, state):
                position = _position_key(rule.scope)
                levels = ExitLevels(rule.stop, rule.target)
                active = True
            else:
                position = saved_position
                levels = self._plans.get(position) if position is not None else None
                active = False
            if (position is None or levels is None or data.get("position_id") != position[2]
                    or (field is not None and getattr(levels, field) is None)):
                raise GateError("Choose the current position's dashboard exits.")
            if not active and any(data.get(key) != value for key, value in zip(_POSITION_FIELDS[:-1], position)):
                raise GateError("Choose the saved exits for this exact open position.")
            remaining = replace(levels, **{field: None}) if field is not None else None
            if remaining is not None and remaining.stop is None and remaining.target is None:
                remaining = None
            self._set_plan(position, remaining)
            if active:
                self._change(replace(rule, stop=remaining.stop, target=remaining.target) if remaining is not None else None)
            elif rule is not None and rule.phase in ("armed", "suspended") and _position_key(rule.scope) == position:
                self._change(None)
            else:
                self._change(rule)
            return self._status(state, self._market.exit_trade(), saved_position)

    def keeps_feed_alive(self, source: MarketSource) -> bool:
        rule = self._rule
        return bool(rule is not None and rule.phase in ("armed", "triggered")
                    and source.revision == rule.observation.revision
                    and _same_feed(self._market.exit_trade(), rule.observation))

    def observe(self, observed: ExitTrade) -> None:
        with self._lock:
            rule = self._rule
            if self._closed or rule is None or rule.phase != "armed":
                return
            if not _same_feed(observed, rule.observation):
                self._suspend("Live trade data paused or became stale. Confirm new protection.")
                return
            if observed.sequence <= rule.observation.sequence or not observed.fresh():
                return
            for field, level in (("stop", rule.stop), ("target", rule.target)):
                if level is not None and _field_hit(rule.scope["side"], field, level, observed.trade.price):
                    triggered = replace(rule, phase="triggered", trigger_field=field, trigger_price=observed.trade.price,
                                        message="Trigger reached. Checking the position before sending a market close.")
                    self._change(triggered)
                    self._worker = Thread(target=self._dispatch, args=(triggered, observed),
                                          name="topstepx-protection", daemon=True)
                    self._worker.start()
                    return

    def _dispatch(self, rule: ExitRule, observed: ExitTrade) -> None:
        def still_fresh() -> bool:
            return (not self._closed and self._rule is rule and observed.fresh()
                    and _same_feed(self._market.exit_trade(), observed))

        phase = "failed"
        try:
            reason = "stop_loss" if rule.trigger_field == "stop" else "take_profit"
            receipt = self._controller.close_protected_position(rule.scope, still_fresh, exit_reason=reason)["receipt"]
            if receipt["status"] == "accepted":
                phase = "closed"
                message = "TopstepX confirmed the position closed."
            else:
                message = receipt["message"] or "Check the market-close outcome in TopstepX."
        except GateError as exc:
            message = str(exc)
        except Exception:
            message = "The market-close outcome could not be verified. Check TopstepX."
        with self._lock:
            if not self._closed and self._rule is rule:
                self._change(replace(rule, phase=phase, message=message))
            self._worker = None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._change(None)
            worker = self._worker
        if worker is not None:
            worker.join()
