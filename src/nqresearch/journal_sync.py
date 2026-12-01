"""Import TopstepX trade legs and verify the provenance of journal exits."""

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone
import re
from time import time_ns

from .journal import TradeJournal
from .platforms.base import PlatformError
from .platforms.topstepx import TopstepX, _broker_id, _iso_timestamp, _number, _side, _strict_positive_int


MAX_SYNC_WINDOW = timedelta(days=32)
ORDER_LOOKBACK = timedelta(days=7)
EXACT_ORDER_LOOKUPS = 4
BRACKET_ORDER_TYPES = {1: "take_profit", 3: "stop_loss", 4: "stop_loss", 5: "stop_loss"}


def _moment(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        if value.utcoffset() is not None:
            return value.astimezone(timezone.utc)
    else:
        normalized = _iso_timestamp(value)
        if normalized is not None:
            return datetime.fromisoformat(normalized)
    raise ValueError("Choose journal sync dates with a timezone.")


def _id(value: object) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value):
        value = int(value)
    return _broker_id(value)


def normalize_topstep_trade(row: object, account_id: int) -> dict:
    """Convert one account-scoped ProjectX leg without dropping corrections or zero P&L."""
    if not isinstance(row, dict) or type(row.get("accountId")) is not int or row["accountId"] != account_id:
        raise PlatformError("TopstepX returned a trade for an unexpected account.")
    leg_id, order_id = _broker_id(row.get("id")), _broker_id(row.get("orderId"))
    contract, timestamp = row.get("contractId"), _iso_timestamp(row.get("creationTimestamp"))
    side, quantity = _side(row.get("side")), row.get("size")
    price, pnl = _number(row.get("price")), _number(row.get("profitAndLoss"))
    fees, commissions = _number(row.get("fees")), _number(row.get("commissions"))
    execution_id, voided = _broker_id(row.get("fillId")), row.get("voided", False)
    if (leg_id is None or order_id is None or not isinstance(contract, str) or not contract.strip()
            or timestamp is None or side is None or not _strict_positive_int(quantity) or price is None
            or "profitAndLoss" not in row or (row["profitAndLoss"] is not None and pnl is None)
            or (row.get("fees") is not None and fees is None)
            or (row.get("commissions") is not None and commissions is None) or type(voided) is not bool
            or (row.get("fillId") is not None and execution_id is None)):
        raise PlatformError("TopstepX returned an unrecognized journal trade leg.")
    return {"id": leg_id, "order_id": order_id, "execution_id": execution_id, "contract_id": contract,
            "timestamp": timestamp, "side": side, "quantity": quantity, "price": price, "pnl": pnl,
            "closing_quantity": quantity if pnl is not None else 0,
            "fees": fees, "commissions": commissions, "voided": voided}


def topstep_journal_accounts(adapter: TopstepX) -> tuple[str, list[dict]]:
    """Use the existing authenticated session to discover active and past accounts."""
    current, rows, active = adapter.journal_account_directory()
    accounts = []
    for row in rows:
        account = str(row["id"])
        name, simulated = row.get("name"), row.get("simulated")
        mode = "simulated" if simulated is True else "live" if simulated is False else "unknown"
        accounts.append({"platform": "topstepx", "account": account, "mode": mode, "currency": "USD",
                         "label": name.strip()[:96] if isinstance(name, str) and name.strip() else account,
                         "active": row["id"] in active})
    return current, accounts


def _dashboard_orders(records: Iterable[Mapping], account: str) -> dict[str, Mapping]:
    dispatches, orders = {}, {}
    for row in records:
        request_id = row.get("request_id")
        if not isinstance(request_id, str):
            continue
        if row.get("event") == "dispatch" and row.get("platform") == "topstepx" and _id(row.get("account")) == account:
            dispatches[request_id] = row
        elif row.get("event") == "resolved" and row.get("status") == "accepted":
            order_id = _id(row.get("order_id"))
            dispatch = dispatches.get(request_id)
            if order_id is not None and dispatch is not None and dispatch.get("action") not in {"cancel", "modify"}:
                orders[order_id] = dispatch
    return orders


def _dashboard_exit(fill: dict, dispatch: Mapping) -> dict | None:
    if fill["contract_id"] != dispatch.get("instrument"):
        return None
    if dispatch.get("action") == "close":
        position_side = dispatch.get("side")
        expected_side = {"long": "sell", "short": "buy"}.get(position_side)
        if fill["side"] != expected_side:
            return None
        if dispatch.get("source") == "dashboard_protection":
            reason = dispatch.get("exit_reason")
            if reason in {"stop_loss", "take_profit"}:
                return {"reason": reason, "source": "dashboard_order", "detail": "Dashboard protection close receipt"}
            return None
        return {"reason": "manual", "source": "dashboard_order", "detail": "Dashboard close receipt"}
    if (dispatch.get("action") is None and dispatch.get("source") in {None, "dashboard_order"}
            and dispatch.get("kind") in {"market", "limit", "stop"} and dispatch.get("side") == fill["side"]):
        return {"reason": "manual", "source": "dashboard_order", "detail": "Dashboard order receipt"}
    return None


def record_topstep_trade_event(journal: TradeJournal, account: Mapping, fill: dict, received_ns: int, stream_id: str | None,
                               dispatch_records: Iterable[Mapping] = ()) -> None:
    """Persist a live leg with any locally known exit evidence."""
    evidence = {}
    if fill["pnl"] is not None and not fill["voided"]:
        orders = _dashboard_orders(dispatch_records, str(account["account"]))
        attribution = _dashboard_exit(fill, orders.get(fill["order_id"], {}))
        if attribution is not None:
            evidence[fill["order_id"]] = attribution
    journal.record(account, (fill,), evidence, stream_received_ns=received_ns, stream_id=stream_id)


def _bracket_exit(fill: dict, order: dict, openings: list[dict], dashboard: Mapping | None) -> dict | None:
    parent_id, order_type = _broker_id(order.get("parentOrderId")), order.get("type")
    if (parent_id is None or parent_id == fill["order_id"] or type(order_type) is not int
            or order.get("contractId") != fill["contract_id"] or _side(order.get("side")) != fill["side"]):
        return None
    reason = BRACKET_ORDER_TYPES.get(order_type)
    if reason is None:
        return None
    entry_side = "buy" if fill["side"] == "sell" else "sell"
    # The dashboard uses a Stop order for its stop-loss slot and a Limit order
    # for its take-profit slot. The accepted parent dispatch proves the slot.
    if (dashboard is not None and dashboard.get("instrument") == fill["contract_id"]
            and dashboard.get("side") == entry_side and dashboard.get("action") is None
            and order_type in (1, 4) and _strict_positive_int(dashboard.get(f"{reason}_ticks"))):
        return {"reason": reason, "source": "broker_bracket", "detail": f"Bracket on dashboard parent order {parent_id}"}
    # ProjectX allows different order types in either slot. For externally
    # configured brackets, corroborate the role with the exact opening order
    # and the direction of its child's recorded trigger or limit price.
    level = _number(order.get("limitPrice") if reason == "take_profit" else order.get("stopPrice"))
    if order_type == 5 and level is None:
        level = _number(order.get("trailPrice"))
    entries = [leg["price"] for leg in openings if leg["contract_id"] == fill["contract_id"]
               and leg["side"] == entry_side and leg["timestamp"] <= fill["timestamp"]]
    if level is None or not entries:
        return None
    direction = 1 if entry_side == "buy" else -1
    if reason == "stop_loss":
        direction *= -1
    if all((level - entry_price) * direction > 0 for entry_price in entries):
        return {"reason": reason, "source": "broker_bracket", "detail": f"Attached exit on broker parent order {parent_id}"}
    return None


def _order_evidence(adapter: TopstepX, journal: TradeJournal, account: str, start: datetime, end: datetime,
                    fills: list[dict], dispatch_records: Iterable[Mapping]) -> tuple[dict, str | None]:
    dashboard = _dashboard_orders(dispatch_records, account)
    evidence, unidentified, openings = {}, {}, {}
    for fill in fills:
        if fill["voided"]:
            continue
        order_id = fill["order_id"]
        if fill["pnl"] is None:
            openings.setdefault(order_id, []).append(fill)
            continue
        candidate = _dashboard_exit(fill, dashboard.get(order_id, {}))
        if candidate is not None:
            evidence[order_id] = candidate
        else:
            unidentified[order_id] = fill
    if not unidentified:
        return evidence, None

    try:
        orders = adapter.journal_order_rows(int(account), (start - ORDER_LOOKBACK).isoformat(),
                                            end.isoformat(), set(unidentified))
    except PlatformError:
        return evidence, "Trade fills were saved. TopstepX order history could not be read for exit attribution."
    missing = sorted(unidentified.keys() - orders.keys(), key=lambda order: unidentified[order]["timestamp"], reverse=True)
    for order_id in missing[:EXACT_ORDER_LOOKUPS]:
        try:
            orders[order_id] = adapter.journal_order_row(int(account), order_id)
        except PlatformError:
            # Keep fill coverage even where TopstepX no longer returns an order.
            break
    order_ids = unidentified.keys() & orders.keys()
    parents = {_broker_id(orders[order_id].get("parentOrderId")) for order_id in order_ids}
    historical = journal.opening_legs(f"topstepx:{account}", parents - {None})
    current_ids = {fill["id"] for fill in fills}
    for parent_id, legs in historical.items():
        openings.setdefault(parent_id, []).extend(leg for leg in legs if leg["id"] not in current_ids)
    for order_id in order_ids:
        order = orders[order_id]
        parent_id = _broker_id(order.get("parentOrderId"))
        candidate = _bracket_exit(unidentified[order_id], order, openings.get(parent_id, []), dashboard.get(parent_id))
        if candidate is not None:
            evidence[order_id] = candidate
    warning = None
    if unidentified.keys() - orders.keys():
        warning = "Trade fills were saved. Some exit orders are missing from TopstepX order history."
    return evidence, warning


def sync_topstep_journal(adapter: TopstepX, journal: TradeJournal, *, start: str | datetime, end: str | datetime,
                         account_id: str | int | None = None,
                         dispatch_records: Iterable[Mapping] = ()) -> dict:
    """Read a bounded account-wide range and persist legs by their stable broker IDs."""
    start_at, requested_end = _moment(start), _moment(end)
    end_at = min(requested_end, datetime.now(timezone.utc))
    if not timedelta(0) < end_at - start_at <= MAX_SYNC_WINDOW:
        raise ValueError("Choose a journal sync window from the past of up to 32 days.")
    selected, accounts = topstep_journal_accounts(adapter)
    if account_id is None:
        account_id = selected
    if isinstance(account_id, str):
        account_id = account_id.removeprefix("topstepx:")
    account_id = _id(account_id)
    account = next((item for item in accounts if item["account"] == account_id), None)
    if account is None:
        raise PlatformError("TopstepX has not confirmed access to this journal account.")

    start_text, end_text = start_at.isoformat(timespec="microseconds"), end_at.isoformat(timespec="microseconds")
    fills = {}
    snapshot_started_ns = time_ns()
    for row in adapter.journal_trade_rows(int(account_id), start_text, end_text):
        fill = normalize_topstep_trade(row, int(account_id))
        if fill["timestamp"] == end_text:
            continue
        if not start_text <= fill["timestamp"] < end_text:
            raise PlatformError("TopstepX returned a trade outside the requested journal window.")
        existing = fills.setdefault(fill["id"], fill)
        if existing != fill:
            raise PlatformError("TopstepX returned conflicting versions of a journal trade leg.")
    legs = sorted(fills.values(), key=lambda fill: (fill["timestamp"], int(fill["id"])))
    evidence, warning = _order_evidence(adapter, journal, account_id, start_at, end_at, legs, dispatch_records)
    for item in accounts:
        if item is not account:
            journal.record(item, ())
    journal.record(account, legs, evidence, start=start_text, end=end_text, complete=True,
                   snapshot_started_ns=snapshot_started_ns)
    attributed = sum(not fill["voided"] and fill["pnl"] is not None and fill["order_id"] in evidence for fill in legs)
    return {"account": f"topstepx:{account_id}", "start": start_text, "end": end_text,
            "imported_fills": len(legs), "attributed_exits": attributed, "warning": warning}
