"""Durable account fill history and realized-trade analytics."""

from bisect import bisect_right
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping
import csv
from dataclasses import dataclass
from datetime import datetime, timezone as utc_timezone
from io import StringIO
from itertools import groupby
from math import fsum, isfinite
from pathlib import Path
import re
import sqlite3
from threading import RLock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


REASONS = {
    "stop_loss": "Stop loss hit",
    "take_profit": "Take profit hit",
    "trader_close": "Trader close",
    "reversal": "Reversal",
    "unknown": "Unknown",
}
REASON_SOURCES = {"broker": 3, "dashboard": 2, "journal": 1, "unknown": 0}
MAX_NOTE_LENGTH = 2_000
DEFAULT_TIMEZONE = "UTC"
_ID = re.compile(r"[A-Za-z0-9_.-]{1,100}")
_MONTH = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    key TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    account TEXT NOT NULL,
    label TEXT NOT NULL,
    mode TEXT NOT NULL,
    currency TEXT NOT NULL,
    active INTEGER,
    last_synced_at TEXT
);
CREATE TABLE IF NOT EXISTS fills (
    account_key TEXT NOT NULL REFERENCES accounts(key),
    id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    contract_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    price REAL NOT NULL,
    pnl REAL,
    fees REAL,
    commissions REAL,
    voided INTEGER NOT NULL,
    entry_at TEXT,
    entry_price REAL,
    execution_id TEXT,
    closing_quantity INTEGER,
    PRIMARY KEY (account_key, id)
);
CREATE INDEX IF NOT EXISTS fills_account_time ON fills(account_key, timestamp);
CREATE INDEX IF NOT EXISTS fills_account_order ON fills(account_key, order_id);
CREATE TABLE IF NOT EXISTS fill_events (
    account_key TEXT NOT NULL,
    id TEXT NOT NULL,
    received_ns INTEGER NOT NULL,
    stream_id TEXT,
    PRIMARY KEY (account_key, id),
    FOREIGN KEY (account_key, id) REFERENCES fills(account_key, id)
);
CREATE INDEX IF NOT EXISTS fill_events_account_time ON fill_events(account_key, received_ns);
CREATE TABLE IF NOT EXISTS order_reasons (
    account_key TEXT NOT NULL REFERENCES accounts(key),
    order_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    source TEXT NOT NULL,
    priority INTEGER NOT NULL,
    detail TEXT,
    PRIMARY KEY (account_key, order_id)
);
CREATE TABLE IF NOT EXISTS coverage (
    account_key TEXT NOT NULL REFERENCES accounts(key),
    start TEXT NOT NULL,
    end TEXT NOT NULL,
    PRIMARY KEY (account_key, start)
);
CREATE TABLE IF NOT EXISTS annotations (
    trade_id TEXT PRIMARY KEY,
    reason TEXT,
    note TEXT
);
"""
_CSV_FIELDS = (
    "id", "account_key", "account_label", "currency", "contract_id", "direction",
    "quantity", "entry_at", "entry_price", "exit_at", "exit_price", "duration_seconds",
    "gross_pnl", "fees", "net_pnl", "reason", "reason_source", "note", "exit_order_id",
    "entry_order_ids",
)


def _identifier(value, label: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not _ID.fullmatch(str(value)):
        raise ValueError(f"Invalid journal {label}.")
    return str(value)


def _timestamp(value) -> str:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError("Invalid journal timestamp.") from None
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Journal timestamps must include a UTC offset.")
    return value.astimezone(utc_timezone.utc).isoformat(timespec="microseconds")


def _number(value, label: str, *, optional: bool = False):
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"Invalid journal {label}.")
    return float(value)


def _money(value):
    return None if value is None else round(value, 8)


def _account_data(account: Mapping) -> dict:
    platform = _identifier(account.get("platform"), "platform").lower()
    broker_account = _identifier(account.get("account"), "account")
    mode = str(account.get("mode") or "unknown")
    currency = str(account.get("currency") or "USD").upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("Choose a valid journal currency.")
    label = account.get("label")
    active = account.get("active")
    if active is not None and type(active) is not bool:
        raise ValueError("Invalid journal account status.")
    return {
        "key": f"{platform}:{broker_account}", "platform": platform,
        "account": broker_account, "mode": mode, "currency": currency,
        "label": str(label).strip()[:120] if label else "", "active": active,
    }


def _fill_data(fill: Mapping) -> dict:
    side = fill.get("side")
    if side not in {"buy", "sell"}:
        raise ValueError("Journal fills require a buy or sell side.")
    quantity = fill.get("quantity")
    if type(quantity) is not int or quantity <= 0 or quantity >= 2**63:
        raise ValueError("Journal fills require a positive whole number of contracts.")
    voided = fill.get("voided", False)
    if type(voided) is not bool:
        raise ValueError("Invalid journal fill status.")
    timestamp = _timestamp(fill.get("timestamp"))
    entry_at = _timestamp(fill["entry_at"]) if fill.get("entry_at") is not None else None
    if entry_at is not None and entry_at > timestamp:
        raise ValueError("Journal entry cannot occur after the exit.")
    closing_quantity = fill.get("closing_quantity")
    if closing_quantity is not None and (type(closing_quantity) is not int or not 0 <= closing_quantity <= quantity):
        raise ValueError("Invalid journal closing quantity.")
    return {
        "id": _identifier(fill.get("id"), "fill ID"),
        "order_id": _identifier(fill.get("order_id"), "order ID"),
        "contract_id": _identifier(fill.get("contract_id"), "contract ID"),
        "timestamp": timestamp, "side": side, "quantity": quantity,
        "price": _number(fill.get("price"), "fill price"),
        "pnl": _number(fill.get("pnl"), "fill P&L", optional=True),
        "fees": _number(fill.get("fees"), "fill fees", optional=True),
        "commissions": _number(fill.get("commissions"), "fill commissions", optional=True),
        "voided": voided, "entry_at": entry_at,
        "entry_price": _number(fill.get("entry_price"), "entry price", optional=True),
        "execution_id": _identifier(fill["execution_id"], "execution ID")
        if fill.get("execution_id") is not None else None,
        "closing_quantity": closing_quantity,
    }


def _reason_data(reason, source) -> tuple[str, str]:
    if any(value is not None and not isinstance(value, str) for value in (reason, source)):
        raise ValueError("Invalid journal exit attribution.")
    reason = {"manual": "trader_close"}.get(reason, reason) or "unknown"
    source = {"broker_bracket": "broker", "dashboard_order": "dashboard"}.get(source, source) or "unknown"
    if reason not in REASONS or source not in REASON_SOURCES:
        raise ValueError("Invalid journal exit attribution.")
    return (reason, source) if reason != "unknown" and source != "unknown" else ("unknown", "unknown")


def _range(month, zone) -> tuple[str, str | None, str | None]:
    if month == "all":
        return "all", None, None
    month = datetime.now(zone).strftime("%Y-%m") if month is None else month
    if not isinstance(month, str) or not _MONTH.fullmatch(month):
        raise ValueError("Choose a journal month in YYYY-MM format or all.")
    year, number = map(int, month.split("-"))
    if not 2 <= year <= 9998:
        raise ValueError("The journal month is out of range.")
    start = datetime(year, number, 1, tzinfo=zone)
    end = datetime(year + 1, 1, 1, tzinfo=zone) if number == 12 else datetime(year, number + 1, 1, tzinfo=zone)
    return month, _timestamp(start), _timestamp(end)


def _zone(name: str):
    if name in ("UTC", "Etc/UTC"):
        return utc_timezone.utc
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        raise ValueError("Choose a supported journal time zone.") from None


def _cost(fill) -> float | None:
    parts = [fill[field] for field in ("fees", "commissions") if fill[field] is not None]
    return sum(parts) if parts else None


@dataclass
class _Lot:
    fill: sqlite3.Row
    quantity: int
    cost_per_contract: float | None

    def take(self, quantity: int) -> dict:
        self.quantity -= quantity
        return {
            "fill_id": self.fill["id"], "order_id": self.fill["order_id"],
            "execution_id": self.fill["execution_id"],
            "timestamp": self.fill["timestamp"], "price": self.fill["price"],
            "quantity": quantity, "fees": _money(self.cost_per_contract * quantity)
            if self.cost_per_contract is not None else None,
        }


def _consume(lots: deque, quantity: int) -> list[dict]:
    legs = []
    while quantity and lots:
        lot = lots[0]
        used = min(quantity, lot.quantity)
        legs.append(lot.take(used))
        quantity -= used
        if not lot.quantity:
            lots.popleft()
    return legs


def _annotation_fields(reason: str, source: str, override: str | None, note: str | None) -> dict:
    if override is not None:
        reason, source = override, "journal"
    return {"reason": reason, "reason_source": source, "reason_label": REASONS[reason], "note": note or ""}


def _trade(fill, account, legs: list[dict], quantity: int, evidence: tuple[str, str, str | None], annotation) -> dict:
    matched = sum(leg["quantity"] for leg in legs)
    broker_entry = fill["entry_price"] is not None or fill["entry_at"] is not None
    inferred_entry = matched == quantity
    entry_price, entry_at = fill["entry_price"], fill["entry_at"]
    if inferred_entry:
        if entry_price is None:
            entry_price = sum(leg["price"] * leg["quantity"] for leg in legs) / quantity
        if entry_at is None:
            entry_at = legs[0]["timestamp"]
    cost = _cost(fill)
    exit_fees = cost * quantity / fill["quantity"] if cost is not None else None
    known_costs = [leg["fees"] for leg in legs if leg["fees"] is not None]
    if exit_fees is not None:
        known_costs.append(exit_fees)
    total_cost = sum(known_costs) if known_costs else None
    fees_complete = inferred_entry and len(known_costs) == len(legs) + 1
    gross = fill["pnl"]
    reason, source, detail = evidence
    override, note = (annotation["reason"], annotation["note"]) if annotation is not None else (None, None)
    return {
        "id": f'{account["key"]}:{fill["id"]}', "account_key": account["key"],
        "account_label": account["label"], "currency": account["currency"],
        "contract_id": fill["contract_id"], "direction": "long" if fill["side"] == "sell" else "short",
        "quantity": quantity, "entry_at": entry_at, "entry_price": _money(entry_price),
        "exit_at": fill["timestamp"], "exit_price": fill["price"],
        "points": _money((fill["price"] - entry_price) * (1 if fill["side"] == "sell" else -1))
        if entry_price is not None else None,
        "duration_seconds": (
            (datetime.fromisoformat(fill["timestamp"]) - datetime.fromisoformat(entry_at)).total_seconds()
            if entry_at else None
        ),
        "gross_pnl": gross, "fees": _money(total_cost), "fees_complete": fees_complete,
        "net_pnl": _money(gross - total_cost) if gross is not None and fees_complete else None,
        **_annotation_fields(reason, source, override, note),
        "observed_reason": reason, "observed_reason_source": source, "observed_reason_detail": detail,
        "exit_fill_id": fill["id"], "exit_order_id": fill["order_id"],
        "exit_execution_id": fill["execution_id"], "exit_fees": _money(exit_fees),
        "entry_order_ids": list(dict.fromkeys(leg["order_id"] for leg in legs)),
        "entry_legs": legs, "matched_quantity": matched, "unmatched_quantity": quantity - matched,
        "entry_source": "broker" if broker_entry else "fifo" if inferred_entry else "unavailable",
    }


def _window_partition(timestamp: str, starts: tuple, ends: tuple) -> int | None:
    index = bisect_right(starts, timestamp) - 1
    return index if index >= 0 and timestamp < ends[index] else None


def _execution_order(rows: Iterable):
    for _, same_timestamp in groupby(rows, key=lambda row: row["timestamp"]):
        executions = defaultdict(list)
        for row in same_timestamp:
            key = (row["account_key"], row["contract_id"], row["execution_id"] or row["order_id"])
            executions[key].append(row)
        for legs in executions.values():
            # A reversal can report a new opening lot with the same time as
            # its closing legs. Process the broker closing legs first.
            yield from sorted(legs, key=lambda row: row["closing_quantity"] == 0)


def _reconstruct(rows: Iterable, accounts: dict, evidence: dict, annotations: dict, windows: dict):
    positions = defaultdict(deque)
    position_exits = defaultdict(list)
    previous = {}
    trades = []
    for fill in _execution_order(rows):
        account_key, contract = fill["account_key"], fill["contract_id"]
        scope = (account_key, contract)
        lots = positions[scope]
        starts, ends = windows.get(account_key, ((), ()))
        partition = _window_partition(fill["timestamp"], starts, ends)
        stream_id = fill["stream_id"]
        if scope in previous:
            prior_partition, prior_stream = previous[scope]
            covered = partition is not None and partition == prior_partition
            streaming = stream_id is not None and stream_id == prior_stream
            if (starts or stream_id is not None or prior_stream is not None) and not (covered or streaming):
                lots.clear()
                position_exits.pop(scope, None)
        previous[scope] = partition, stream_id

        quantity = fill["quantity"]
        marked_close = fill["pnl"] is not None or fill["entry_at"] is not None or fill["entry_price"] is not None
        opposite = bool(lots and lots[0].fill["side"] != fill["side"])
        close_quantity = fill["closing_quantity"]
        if close_quantity is None:
            if marked_close:
                close_quantity = quantity
            else:
                close_quantity = min(quantity, sum(lot.quantity for lot in lots)) if opposite else 0
        if close_quantity:
            legs = _consume(lots, close_quantity) if opposite else []
            if not opposite:
                # A broker closure contradicting tracked inventory establishes
                # that the missing opening lots were outside the available history.
                lots.clear()
            trade_id = f'{account_key}:{fill["id"]}'
            trade = _trade(
                fill, accounts[account_key], legs, close_quantity,
                evidence.get((account_key, fill["order_id"]), ("unknown", "unknown", None)),
                annotations.get(trade_id),
            )
            trades.append(trade)
            if trade["unmatched_quantity"]:
                position_exits.pop(scope, None)
            else:
                position_exits[scope].append(trade)
                if not lots:
                    _mark_position_outcome(position_exits.pop(scope))
        remainder = quantity - close_quantity
        if remainder:
            if opposite and lots:
                lots.clear()
                position_exits.pop(scope, None)
            cost = _cost(fill)
            unit_cost = cost / quantity if cost is not None else None
            lots.append(_Lot(fill, remainder, unit_cost))
    return trades, sum(len(lots) for lots in positions.values())


def _mark_position_outcome(exits: list[dict]) -> None:
    if len(exits) < 2:
        return
    values = [trade["net_pnl"] for trade in exits]
    total = _money(fsum(values)) if None not in values else None
    for trade in exits:
        trade.update(position_id=exits[0]["id"], position_exit_count=len(exits), position_net_pnl=total)


def _safe_csv(value):
    if isinstance(value, list):
        return ", ".join(value)
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


class TradeJournal:
    """Store broker history by account, independent of the execution log."""

    def __init__(self, path: Path | str | None = None) -> None:
        if path is not None:
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._connection = sqlite3.connect(path if path is not None else ":memory:", check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA journal_mode = WAL")
        self._connection.executescript(_SCHEMA)

    def revision(self) -> tuple[int, int]:
        """Detect writes from this instance and from other dashboard processes."""
        with self._lock:
            external = self._connection.execute("PRAGMA data_version").fetchone()[0]
            return self._connection.total_changes, external

    @staticmethod
    def key(account: Mapping | str) -> str:
        if isinstance(account, str):
            platform, separator, broker_account = account.partition(":")
            if not separator:
                raise ValueError("Choose a valid journal account.")
            return f'{_identifier(platform, "platform").lower()}:{_identifier(broker_account, "account")}'
        return _account_data(account)["key"]

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def record(self, account: Mapping, fills: Iterable[Mapping], evidence: Mapping | None = None, *,
               start=None, end=None, complete: bool = False,
               stream_received_ns: int | None = None, stream_id: str | None = None,
               snapshot_started_ns: int | None = None) -> dict:
        """Upsert one account's normalized fills and an optional complete search window."""
        profile = _account_data(account)
        account_key = profile["key"]
        if (start is None) != (end is None) or (complete and start is None):
            raise ValueError("A journal coverage window requires both a start and an end.")
        if start is not None:
            start, end = _timestamp(start), _timestamp(end)
            if start >= end:
                raise ValueError("A journal coverage window must end after it starts.")
        reasons = {}
        rows = []
        for fill in fills:
            row = _fill_data(fill)
            if profile["platform"] == "topstepx" and row["closing_quantity"] is None:
                row["closing_quantity"] = row["quantity"] if row["pnl"] is not None else 0
            rows.append(row)
            if fill.get("exit_reason") is not None:
                reason, source = _reason_data(fill.get("exit_reason"), fill.get("reason_source"))
                if reason != "unknown":
                    reasons[row["order_id"]] = (reason, source, None)
        for order_id, attribution in (evidence or {}).items():
            reason, source = _reason_data(attribution.get("reason"), attribution.get("source"))
            if reason != "unknown":
                detail = attribution.get("detail")
                reasons[_identifier(order_id, "order ID")] = (reason, source, str(detail)[:300] if detail else None)
        for row in rows:
            if start is not None and not start <= row["timestamp"] < end:
                raise ValueError("A broker fill falls outside the requested journal window.")
        now = _timestamp(datetime.now(utc_timezone.utc))
        with self._lock, self._connection as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT currency FROM accounts WHERE key = ?", (account_key,)).fetchone()
            if previous is not None and previous["currency"] != profile["currency"]:
                raise ValueError("The journal account currency changed. Verify the broker account before importing.")
            db.execute("""
                INSERT INTO accounts (key, platform, account, label, mode, currency, active)
                VALUES (:key, :platform, :account, :label, :mode, :currency, :active)
                ON CONFLICT (key) DO UPDATE SET
                    label = COALESCE(NULLIF(excluded.label, ''), accounts.label),
                    mode = COALESCE(NULLIF(excluded.mode, 'unknown'), accounts.mode),
                    active = COALESCE(excluded.active, accounts.active)
                WHERE (accounts.label, accounts.mode, accounts.active) IS NOT
                      (COALESCE(NULLIF(excluded.label, ''), accounts.label),
                       COALESCE(NULLIF(excluded.mode, 'unknown'), accounts.mode),
                       COALESCE(excluded.active, accounts.active))
            """, profile)
            if snapshot_started_ns is not None:
                # A history response may have begun before a live correction arrived.
                newer = {item["id"] for item in db.execute(
                    "SELECT id FROM fill_events WHERE account_key = ? AND received_ns >= ?",
                    (account_key, snapshot_started_ns),
                )}
                rows = [row for row in rows if row["id"] not in newer]
            upsert_fill = """
                INSERT INTO fills (account_key, id, order_id, contract_id, timestamp, side, quantity, price,
                                   pnl, fees, commissions, voided, entry_at, entry_price, execution_id, closing_quantity)
                VALUES (:account_key, :id, :order_id, :contract_id, :timestamp, :side, :quantity, :price,
                        :pnl, :fees, :commissions, :voided, :entry_at, :entry_price, :execution_id, :closing_quantity)
                ON CONFLICT (account_key, id) DO UPDATE SET
                    order_id = excluded.order_id, contract_id = excluded.contract_id,
                    timestamp = excluded.timestamp, side = excluded.side,
                    quantity = excluded.quantity, price = excluded.price, pnl = excluded.pnl,
                    fees = CASE WHEN :stream THEN COALESCE(excluded.fees, fills.fees) ELSE excluded.fees END,
                    commissions = CASE WHEN :stream THEN COALESCE(excluded.commissions, fills.commissions)
                                       ELSE excluded.commissions END,
                    voided = excluded.voided,
                    entry_at = COALESCE(excluded.entry_at, fills.entry_at),
                    entry_price = COALESCE(excluded.entry_price, fills.entry_price),
                    execution_id = COALESCE(excluded.execution_id, fills.execution_id),
                    closing_quantity = COALESCE(excluded.closing_quantity, fills.closing_quantity)
                WHERE (NOT :topstepx OR NOT fills.voided OR excluded.voided)
                  AND (fills.order_id, fills.contract_id, fills.timestamp, fills.side, fills.quantity,
                       fills.price, fills.pnl, fills.fees, fills.commissions, fills.voided,
                       fills.entry_at, fills.entry_price, fills.execution_id, fills.closing_quantity) IS NOT
                      (excluded.order_id, excluded.contract_id, excluded.timestamp, excluded.side, excluded.quantity,
                       excluded.price, excluded.pnl,
                       CASE WHEN :stream THEN COALESCE(excluded.fees, fills.fees) ELSE excluded.fees END,
                       CASE WHEN :stream THEN COALESCE(excluded.commissions, fills.commissions) ELSE excluded.commissions END,
                       excluded.voided, COALESCE(excluded.entry_at, fills.entry_at),
                       COALESCE(excluded.entry_price, fills.entry_price),
                       COALESCE(excluded.execution_id, fills.execution_id),
                       COALESCE(excluded.closing_quantity, fills.closing_quantity))
            """
            parameters = ({**row, "account_key": account_key, "stream": stream_received_ns is not None,
                           "topstepx": profile["platform"] == "topstepx"} for row in rows)
            if stream_received_ns is None:
                db.executemany(upsert_fill, parameters)
            else:
                for row in parameters:
                    previous = db.execute(
                        "SELECT received_ns, stream_id FROM fill_events WHERE account_key = ? AND id = ?",
                        (account_key, row["id"]),
                    ).fetchone()
                    if previous is not None and previous["received_ns"] > stream_received_ns:
                        continue
                    changed = db.execute(upsert_fill, row).rowcount
                    # The history request can save a fill before its live event
                    # is processed. Record continuity on the first stream sighting.
                    first_on_stream = stream_id is not None and (previous is None or previous["stream_id"] is None)
                    if changed or first_on_stream:
                        db.execute("""
                            INSERT INTO fill_events (account_key, id, received_ns, stream_id) VALUES (?, ?, ?, ?)
                            ON CONFLICT (account_key, id) DO UPDATE SET
                                received_ns = excluded.received_ns,
                                stream_id = COALESCE(fill_events.stream_id, excluded.stream_id)
                        """, (account_key, row["id"], stream_received_ns, stream_id))
            db.executemany("""
                INSERT INTO order_reasons (account_key, order_id, reason, source, priority, detail)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (account_key, order_id) DO UPDATE SET
                    reason = excluded.reason, source = excluded.source, priority = excluded.priority,
                    detail = CASE WHEN excluded.reason = order_reasons.reason AND excluded.source = order_reasons.source
                        THEN COALESCE(excluded.detail, order_reasons.detail) ELSE excluded.detail END
                WHERE excluded.priority > order_reasons.priority
                    OR (excluded.priority = order_reasons.priority
                        AND (excluded.reason IS NOT order_reasons.reason OR excluded.source IS NOT order_reasons.source
                             OR (excluded.detail IS NOT NULL AND excluded.detail IS NOT order_reasons.detail)))
            """, ((account_key, oid, reason, source, REASON_SOURCES[source], detail)
                  for oid, (reason, source, detail) in reasons.items()))
            if complete:
                self._mark_window(db, account_key, start, end)
            if complete or (rows and stream_received_ns is None):
                db.execute("UPDATE accounts SET last_synced_at = ? WHERE key = ?", (now, account_key))
        return {"account": account_key, "fills": len(rows), "complete": complete}

    @staticmethod
    def _mark_window(db, account_key: str, start: str, end: str) -> None:
        overlaps = db.execute(
            "SELECT start, end FROM coverage WHERE account_key = ? AND start <= ? AND end >= ?",
            (account_key, end, start),
        ).fetchall()
        db.executemany("DELETE FROM coverage WHERE account_key = ? AND start = ?",
                       ((account_key, row["start"]) for row in overlaps))
        start = min([start, *(row["start"] for row in overlaps)])
        end = max([end, *(row["end"] for row in overlaps)])
        db.execute("INSERT INTO coverage VALUES (?, ?, ?)", (account_key, start, end))

    def coverage(self, account: Mapping | str) -> dict:
        account_key = self.key(account)
        with self._lock:
            synced = self._connection.execute("SELECT last_synced_at FROM accounts WHERE key = ?", (account_key,)).fetchone()
            windows = self._connection.execute(
                "SELECT start, end FROM coverage WHERE account_key = ? ORDER BY start", (account_key,)
            ).fetchall()
        return {"account": account_key, "last_synced_at": synced["last_synced_at"] if synced else None,
                "windows": [dict(window) for window in windows]}

    def session_realized(self, account: Mapping | str, start: datetime, now: datetime) -> tuple[float | None, str | None]:
        """Net cash P&L from recorded legs after the broker covered the session start."""
        key, first, last = self.key(account), _timestamp(start), _timestamp(now)
        with self._lock:
            through = self._connection.execute(
                "SELECT MAX(end) FROM coverage WHERE account_key = ? AND start <= ? AND end > ?",
                (key, first, first),
            ).fetchone()[0]
            if through is None:
                return None, None
            amount, unknown_costs = self._connection.execute("""
                SELECT COALESCE(SUM(COALESCE(pnl, 0) - COALESCE(fees, 0) - COALESCE(commissions, 0)), 0),
                       COALESCE(SUM(fees IS NULL AND commissions IS NULL), 0)
                FROM fills WHERE account_key = ? AND timestamp >= ? AND timestamp <= ? AND NOT voided
            """, (key, first, last)).fetchone()
        if unknown_costs or not isfinite(amount):
            return None, min(through, last)
        return round(amount, 2) or 0.0, min(through, last)

    def try_session_realized(self, account: Mapping | str, start: datetime, now: datetime,
                             previous_revision: tuple[int, int] | None):
        """Skip a dashboard read while a journal import or fill commit holds the lock."""
        if not self._lock.acquire(blocking=False):
            return None
        try:
            revision = self.revision()
            value = self.session_realized(account, start, now) if revision != previous_revision else None
            return revision, value
        finally:
            self._lock.release()

    def opening_legs(self, account: Mapping | str, order_ids: Iterable[str]) -> dict[str, list[dict]]:
        """Find imported opening fills tied to a broker order ID."""
        account_key = self.key(account)
        order_ids = list(dict.fromkeys(_identifier(value, "order ID") for value in order_ids))
        result = defaultdict(list)
        with self._lock:
            for index in range(0, len(order_ids), 500):
                batch = order_ids[index:index + 500]
                placeholders = ','.join('?' for _ in batch)
                rows = self._connection.execute(f"""
                    SELECT id, execution_id, order_id, contract_id, timestamp, side, quantity, price
                    FROM fills WHERE NOT voided AND account_key = ? AND pnl IS NULL
                    AND (closing_quantity = 0 OR closing_quantity IS NULL)
                    AND order_id IN ({placeholders}) ORDER BY timestamp, LENGTH(id), id
                """, (account_key, *batch))
                for row in rows:
                    result[row["order_id"]].append(dict(row))
        return dict(result)

    def _accounts(self, current: Mapping | str | None) -> dict:
        current_key = self.key(current) if current is not None else None
        result = {}
        for row in self._connection.execute("""
            SELECT accounts.*, COUNT(fills.id) AS fills, MIN(fills.timestamp) AS first_fill,
                   MAX(fills.timestamp) AS last_fill
            FROM accounts
            LEFT JOIN fills ON fills.account_key = accounts.key AND NOT fills.voided
            GROUP BY accounts.key
            ORDER BY accounts.platform, accounts.label, accounts.account
        """):
            profile = dict(row)
            profile["current"] = profile["key"] == current_key
            profile["active"] = None if profile["active"] is None else bool(profile["active"])
            profile["label"] = profile["label"] or profile["account"]
            result[profile["key"]] = profile
        if isinstance(current, Mapping) and current_key not in result:
            profile = _account_data(current)
            profile["label"] = profile["label"] or profile["account"]
            result[current_key] = {**profile, "current": True, "fills": 0, "first_fill": None,
                                   "last_fill": None, "last_synced_at": None}
        return dict(sorted(result.items(), key=lambda item: not item[1]["current"]))

    def _trades(self, accounts: dict, end: str | None = None, contract_id: str | None = None):
        if not accounts:
            return [], 0
        clauses = [f"account_key IN ({','.join('?' for _ in accounts)})"]
        params = list(accounts)
        evidence = {
            (row["account_key"], row["order_id"]): (row["reason"], row["source"], row["detail"])
            for row in self._connection.execute(f"SELECT * FROM order_reasons WHERE {clauses[0]}", params)
        }
        annotations = {row["trade_id"]: row for row in self._connection.execute("SELECT * FROM annotations")}
        stored_windows = defaultdict(list)
        for row in self._connection.execute(f"SELECT * FROM coverage WHERE {clauses[0]} ORDER BY start", params):
            stored_windows[row["account_key"]].append((row["start"], row["end"]))
        windows = {account_key: tuple(zip(*ranges)) for account_key, ranges in stored_windows.items()}
        if end is not None:
            clauses.append("timestamp < ?")
            params.append(end)
        if contract_id is not None:
            clauses.append("contract_id = ?")
            params.append(contract_id)
        where = " AND ".join(clauses)
        rows = self._connection.execute(
            f"""SELECT fills.*, (
                    SELECT stream_id FROM fill_events WHERE account_key = fills.account_key AND id = fills.id
                ) AS stream_id
                FROM fills WHERE NOT voided AND {where} ORDER BY timestamp, LENGTH(id), id""", params,
        )
        return _reconstruct(rows, accounts, evidence, annotations, windows)

    def _selection(self, current, account_key):
        accounts = self._accounts(current)
        if account_key is None:
            return accounts, accounts
        if account_key not in accounts:
            raise ValueError("This journal account does not exist.")
        return accounts, {account_key: accounts[account_key]}

    def overview(self, account: Mapping | str | None = None, month: str | None = None,
                 current: Mapping | str | None = None, timezone: str = DEFAULT_TIMEZONE) -> dict:
        """Return realized activity and date-bucketed statistics for a calendar month."""
        timezone = timezone or DEFAULT_TIMEZONE
        zone = _zone(timezone)
        month, start, end = _range(month, zone)
        account_key = self.key(account) if account is not None and account != "all" else None
        with self._lock, self._connection as db:
            db.execute("BEGIN")
            accounts, selected = self._selection(current, account_key)
            trades, open_lots = self._trades(selected, end)
            windows = [self.coverage(key) for key in selected]
        trades = [trade for trade in trades if start is None or trade["exit_at"] >= start]
        trades.reverse()
        days = _days(trades, zone)
        currencies = sorted({item["currency"] for item in selected.values()})
        currency = currencies[0] if len(currencies) == 1 else None if currencies else "USD"
        per_account = defaultdict(list)
        for trade in trades:
            per_account[trade["account_key"]].append(trade)
        for key, profile in accounts.items():
            if key in selected:
                activity = per_account[key]
                profile["metrics"] = {
                    "trades": len(activity), "net_pnl": _day_total(activity, "net_pnl", profile["currency"]),
                    "valued_trades": sum(trade["net_pnl"] is not None for trade in activity),
                }
        common_through = [next((window["end"] for window in item["windows"]
                                if start is not None and window["start"] <= start < window["end"]), None)
                          for item in windows]
        complete_through = min(common_through) if common_through and all(common_through) else None
        coverage = {
            "fills": sum(item["fills"] for item in selected.values()),
            "unmatched_closes": sum(trade["unmatched_quantity"] > 0 for trade in trades),
            "last_synced_at": max((item["last_synced_at"] for item in selected.values()
                                   if item["last_synced_at"]), default=None),
            "earliest_fill": min((item["first_fill"] for item in selected.values()
                                  if item["first_fill"]), default=None),
            "open_lots": open_lots, "accounts": windows,
            "complete": bool(end and complete_through and complete_through >= end),
            "complete_through": min(end, complete_through) if end and complete_through else None,
        }
        return {
            "month": month, "timezone": timezone, "account": account_key,
            "accounts": list(accounts.values()), "metrics": _metrics(trades, days, currency),
            "days": days, "trades": trades, "coverage": coverage,
        }

    def trade(self, trade_id: str) -> dict:
        """Look up a single closed fill and the opening lots matched against it."""
        try:
            key, fill_id = trade_id.rsplit(":", 1)
            key = self.key(key)
            fill_id = _identifier(fill_id, "fill ID")
        except (AttributeError, ValueError):
            raise ValueError("This journal trade does not exist.") from None
        with self._lock:
            fill = self._connection.execute(
                "SELECT contract_id FROM fills WHERE account_key = ? AND id = ? AND NOT voided", (key, fill_id)
            ).fetchone()
            if fill is not None:
                accounts = self._accounts(None)
                trades, _ = self._trades({key: accounts[key]}, contract_id=fill["contract_id"])
                for trade in trades:
                    if trade["id"] == trade_id:
                        return trade
        raise ValueError("This journal trade does not exist.")

    def comparison_accounts(self, current: Mapping | None = None) -> list[dict]:
        """Local account choices for a session comparison."""
        current_key = self.key(current) if current else None
        with self._lock:
            accounts = [dict(key=row["key"], label=row["label"] or row["account"], current=row["key"] == current_key)
                        for row in self._connection.execute(
                            "SELECT key, label, account FROM accounts WHERE platform='topstepx' ORDER BY label, account"
                        )]
        if current_key and all(item["key"] != current_key for item in accounts):
            accounts.insert(0, dict(key=current_key, label=current.get("label") or current["account"], current=True))
        return accounts

    def comparison_trades(self, account: str, contract: str, start, end, *,
                          current: Mapping | None = None) -> list[dict]:
        """Closed fills entered and exited during the same observed window."""
        start, end = _timestamp(start), _timestamp(end)
        if start >= end:
            return []
        key = self.key(account)
        with self._lock, self._connection as db:
            db.execute("BEGIN")
            _, selected = self._selection(current, key)
            trades, _ = self._trades(selected, end, _identifier(contract, "contract ID"))
        return [trade for trade in trades if trade["entry_at"] is not None and trade["entry_at"] >= start
                and trade["exit_at"] >= start]

    def annotate(self, trade_id: str, reason: str | None = None, note: str | None = None) -> dict:
        """Save trader notes and a reason correction separately from broker data."""
        if reason is not None and (not isinstance(reason, str) or (reason not in REASONS and reason != "")):
            raise ValueError("Choose a valid journal exit reason.")
        if note is not None and (not isinstance(note, str) or len(note) > MAX_NOTE_LENGTH):
            raise ValueError(f"Journal notes must be {MAX_NOTE_LENGTH:,} characters or shorter.")
        with self._lock, self._connection as db:
            db.execute("BEGIN IMMEDIATE")
            trade = self.trade(trade_id)
            previous = db.execute("SELECT reason, note FROM annotations WHERE trade_id = ?", (trade_id,)).fetchone()
            old_reason, old_note = tuple(previous) if previous is not None else (None, None)
            reason = old_reason if reason is None else reason or None
            note = old_note if note is None else note or None
            if (reason, note) != (old_reason, old_note):
                db.execute("""
                    INSERT INTO annotations VALUES (?, ?, ?) ON CONFLICT (trade_id)
                    DO UPDATE SET reason = excluded.reason, note = excluded.note
                """, (trade_id, reason, note))
            trade.update(_annotation_fields(trade["observed_reason"], trade["observed_reason_source"], reason, note))
            return trade

    def export_csv(self, account: Mapping | str | None = None, month: str | None = None,
                   current: Mapping | str | None = None, timezone: str = DEFAULT_TIMEZONE) -> str:
        """Export exactly the closed fills included in the selected journal view."""
        _, start, end = _range(month, _zone(timezone or DEFAULT_TIMEZONE))
        account_key = self.key(account) if account is not None and account != "all" else None
        with self._lock, self._connection as db:
            db.execute("BEGIN")
            _, selected = self._selection(current, account_key)
            trades, _ = self._trades(selected, end)
        stream = StringIO(newline="")
        writer = csv.writer(stream)
        writer.writerow(_CSV_FIELDS)
        for trade in reversed(trades):
            if start is None or trade["exit_at"] >= start:
                writer.writerow([_safe_csv(trade[field]) for field in _CSV_FIELDS])
        return stream.getvalue()


def _day_total(trades: list, field: str, currency: str | None):
    amounts = [trade[field] for trade in trades if trade[field] is not None]
    return _money(fsum(amounts)) if currency and (amounts or not trades) else None


def _days(trades: list, zone) -> list:
    by_day = defaultdict(list)
    for trade in reversed(trades):
        day = datetime.fromisoformat(trade["exit_at"]).astimezone(zone).date().isoformat()
        by_day[day].append(trade)
    days = []
    for day, activity in by_day.items():
        grouped = defaultdict(list)
        for trade in activity:
            grouped[trade["account_key"]].append(trade)
        accounts = [{
            "key": key, "label": rows[0]["account_label"], "currency": rows[0]["currency"],
            "net_pnl": _day_total(rows, "net_pnl", rows[0]["currency"]), "trades": len(rows),
        } for key, rows in grouped.items()]
        currencies = {row["currency"] for row in activity}
        currency = next(iter(currencies)) if len(currencies) == 1 else None
        days.append({
            "date": day, "net_pnl": _day_total(activity, "net_pnl", currency), "currency": currency,
            "trades": len(activity), "valued_trades": sum(trade["net_pnl"] is not None for trade in activity),
            "accounts": sorted(accounts, key=lambda item: item["label"]),
            "instruments": sorted({trade["contract_id"] for trade in activity}),
        })
    return days


def _trade_outcomes(trades: list[dict]) -> list[float | None]:
    outcomes = []
    positions = defaultdict(list)
    for trade in trades:
        if "position_id" in trade:
            positions[trade["position_id"]].append(trade)
        else:
            outcomes.append(trade["net_pnl"])
    for exits in positions.values():
        first = exits[0]
        if len(exits) == first["position_exit_count"]:
            outcomes.append(first["position_net_pnl"])
        else:
            # A month may contain only part of a position's realized P&L.
            outcomes.extend(trade["net_pnl"] for trade in exits)
    return outcomes


def _metrics(trades: list, days: list, currency: str | None) -> dict:
    valued_trades = sum(trade["net_pnl"] is not None for trade in trades)
    outcomes = _trade_outcomes(trades)
    valued = [value for value in outcomes if value is not None]
    wins = [value for value in valued if value > 0]
    losses = [value for value in valued if value < 0]
    winning_pnl, losing_pnl = fsum(wins), fsum(losses)
    net_pnl = _day_total(trades, "net_pnl", currency)
    equity = []
    total = 0
    eligible_days = [day for day in days if day["net_pnl"] is not None] if currency else []
    complete_days = [day for day in eligible_days if day["valued_trades"] == day["trades"]]
    winning_days = sum(day["net_pnl"] > 0 for day in complete_days)
    losing_days = sum(day["net_pnl"] < 0 for day in complete_days)
    for day in eligible_days:
        total += day["net_pnl"]
        equity.append({"date": day["date"], "net_pnl": _money(total)})
    avg_win = _money(winning_pnl / len(wins)) if currency and wins else None
    avg_loss = _money(losing_pnl / len(losses)) if currency and losses else None
    best_day = max(complete_days, key=lambda day: day["net_pnl"], default=None)
    worst_day = min(complete_days, key=lambda day: day["net_pnl"], default=None)
    best_day_share = (best_day["net_pnl"] / net_pnl if net_pnl and net_pnl > 0 and best_day
                      and best_day["net_pnl"] > 0 and valued_trades == len(trades) else None)
    return {
        "currency": currency, "trades": len(trades), "trading_days": len(days),
        "wins": len(wins), "losses": len(losses), "breakeven": valued.count(0),
        "valued_outcomes": len(valued), "valued_trades": valued_trades,
        "unknown_pnl": len(trades) - valued_trades,
        "win_rate": len(wins) / len(valued) if valued else None,
        "winning_days": winning_days, "losing_days": losing_days, "valued_days": len(complete_days),
        "breakeven_days": len(complete_days) - winning_days - losing_days,
        "day_win_rate": winning_days / len(complete_days) if complete_days else None,
        "gross_pnl": _day_total(trades, "gross_pnl", currency),
        "fees": _day_total(trades, "fees", currency),
        "net_pnl": net_pnl,
        "winning_pnl": _money(winning_pnl) if currency and valued else None,
        "losing_pnl": _money(losing_pnl) if currency and valued else None,
        "avg_win": avg_win, "avg_loss": avg_loss,
        "payoff_ratio": avg_win / abs(avg_loss) if avg_win and avg_loss else None,
        "profit_factor": _money(winning_pnl / abs(losing_pnl)) if currency and losses else None,
        "best_day": best_day["net_pnl"] if best_day else None,
        "best_date": best_day["date"] if best_day else None,
        "best_day_share": best_day_share,
        "worst_day": worst_day["net_pnl"] if worst_day else None,
        "worst_date": worst_day["date"] if worst_day else None,
        "equity": equity,
    }
