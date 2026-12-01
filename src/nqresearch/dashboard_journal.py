"""Coordinate the dashboard's read-only broker history and local journal."""

from datetime import datetime, timedelta, timezone
from hashlib import blake2s
import json
from queue import Empty, Full, Queue
from re import fullmatch
from secrets import token_hex
from sqlite3 import Error as DatabaseError
from threading import Condition, Event, Lock, Thread
from time import monotonic, time_ns
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .journal import TradeJournal
from .journal_sync import MAX_SYNC_WINDOW, normalize_topstep_trade, record_topstep_trade_event, sync_topstep_journal
from .platforms.base import PlatformError
from .trading import GateError, TradeController


_MAX_REALIZED_HISTORY_AGE = timedelta(minutes=6)


class DashboardJournal:
    def __init__(self, journal: TradeJournal, controller: TradeController) -> None:
        self.store = journal
        self.controller = controller
        self._sync_lock = Lock()
        self._wake = Event()
        self._stop = Event()
        self._change_condition = Condition()
        self._instance = token_hex(16)
        self._events = Queue(maxsize=1024)
        self._event_sequence = 0
        self._worker: Thread | None = None
        self._writer: Thread | None = None
        self._financial_lock = Lock()
        self._realized_cache: tuple | None = None

    def start(self) -> None:
        self._worker = Thread(target=self._watch, name="topstepx-trade-journal", daemon=True)
        self._writer = Thread(target=self._write_events, name="topstepx-journal-fills", daemon=True)
        self._writer.start()
        self._worker.start()

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        self._publish_change()
        if self._writer is not None:
            self._writer.join(1)
        if self._worker is not None:
            self._worker.join(1)
        if (self._writer is None or not self._writer.is_alive()) and self._sync_lock.acquire(blocking=False):
            try:
                self.store.close()
            finally:
                self._sync_lock.release()

    def notify(self) -> None:
        self._wake.set()
        self._publish_change()

    def _publish_change(self) -> None:
        with self._change_condition:
            self._change_condition.notify_all()

    def _change_token(self, source: tuple | None, revision: tuple[int, int]) -> str:
        identity = (self._instance, source[0] if source else None, source[2] if source else None, revision)
        return blake2s(json.dumps(identity, sort_keys=True).encode(), digest_size=16).hexdigest()

    def wait_for_change(self, token: str, timeout: float = 20) -> str:
        """Wake a visible journal after a local commit or a connected account change."""
        deadline = monotonic() + timeout
        with self._change_condition:
            while True:
                cursor = self._change_token(self.controller.journal_source(), self.store.revision())
                remaining = deadline - monotonic()
                if cursor != token or self._stop.is_set() or remaining <= 0:
                    return cursor
                # Detect commits made by another workstation process sharing this SQLite file.
                self._change_condition.wait(min(2, remaining))

    def ingest_trade(self, session: int, account_id: int, row: dict, *, stream_id: str | None = None) -> None:
        """Queue verified account activity without holding up the broker event feed."""
        source = self.controller.journal_source()
        if self._stop.is_set() or source is None or source[0] != session or str(source[2]["account"]) != str(account_id):
            return
        self._event_sequence += 1
        try:
            fill = normalize_topstep_trade(row, account_id)
            self._events.put_nowait((source[2], fill, time_ns(), stream_id, self._event_sequence))
        except (Full, PlatformError):
            self._wake.set()

    def _write_events(self) -> None:
        previous_stream, previous_sequence, segment = None, 0, None
        while not self._stop.is_set() or not self._events.empty():
            try:
                account, fill, received_ns, stream_id, sequence = self._events.get(timeout=.25)
            except Empty:
                continue
            # Missing sequence numbers indicate a dropped or failed record.
            if stream_id != previous_stream or sequence != previous_sequence + 1:
                segment = token_hex(16) if stream_id is not None else None
            try:
                evidence = self.controller.journal_exit_evidence() if fill["pnl"] is not None else ()
                record_topstep_trade_event(self.store, account, fill, received_ns, segment, evidence)
            except (DatabaseError, OSError, ValueError):
                self._wake.set()
            else:
                previous_stream, previous_sequence = stream_id, sequence
                self._publish_change()

    def overview(self, *, account: str | None, month: str | None, token: str,
                 previous_tag: str | None = None) -> tuple[str, dict | None]:
        source = self.controller.journal_source()
        current = source[2] if source is not None else None
        month = datetime.now(timezone.utc).strftime("%Y-%m") if month is None else month
        change_cursor = self._change_token(source, self.store.revision())
        identity = (token, account, month, change_cursor)
        revision = blake2s(json.dumps(identity, sort_keys=True).encode(), digest_size=16).hexdigest()
        tag = '"' + revision + '"'
        if previous_tag == tag:
            return tag, None
        return tag, {
            **self.store.overview(account=account, month=month, current=current, timezone="UTC"),
            "sync_available": source is not None,
            "change_cursor": change_cursor,
        }

    def account_financials(self, state: dict) -> dict | None:
        snapshot = state.get("snapshot")
        if snapshot is None:
            return None
        result = {"account": snapshot["account"], "connection_revision": state["connection_revision"],
                  "currency": snapshot.get("currency"), "balance": snapshot.get("balance"),
                  "realized_pnl": None, "realized_through": None}
        if state["platform"] != "topstepx":
            return result
        try:
            now = datetime.now(timezone.utc)
            local = now.astimezone(ZoneInfo("America/Chicago"))
            start = local.replace(hour=17, minute=0, second=0, microsecond=0)
            if local < start:
                start -= timedelta(days=1)
            if start.weekday() in (4, 5):
                start -= timedelta(days=start.weekday() - 3)
            account = f'topstepx:{snapshot["account"]}'
            key = account, start
            if self._financial_lock.acquire(blocking=False):
                try:
                    cached = self._realized_cache
                    clock = monotonic()
                    previous = cached[1] if cached and cached[0] == key and clock < cached[2] else None
                    reading = self.store.try_session_realized(account, start, now, previous)
                    if reading is not None and reading[1] is not None:
                        self._realized_cache = key, reading[0], clock + 5, reading[1]
                finally:
                    self._financial_lock.release()
            cached = self._realized_cache
            if cached is not None and cached[0] == key:
                amount, through = cached[3]
                result["realized_through"] = through
                if through is not None and now - datetime.fromisoformat(through) <= _MAX_REALIZED_HISTORY_AGE:
                    result["realized_pnl"] = amount
        except (DatabaseError, ZoneInfoNotFoundError, ValueError):
            # A journal failure must not interrupt the other dashboard state.
            pass
        return result

    def export(self, *, account: str | None, month: str | None) -> str:
        source = self.controller.journal_source()
        return self.store.export_csv(account=account, month=month,
                                     current=source[2] if source else None, timezone="UTC")

    def _import_history(self, source: tuple, start: datetime, end: datetime, account: str | None = None) -> dict:
        session, adapter, current = source
        with self._sync_lock:
            if not self.controller.account_event_current(session):
                raise GateError("The TopstepX account changed. Sync the selected account again.")
            evidence = self.controller.journal_exit_evidence()
            result = {"imported_fills": 0, "attributed_exits": 0, "warning": None}
            cursor = start
            while cursor < end:
                if self._stop.is_set() or not self.controller.account_event_current(session):
                    raise GateError("The TopstepX account changed. Sync the selected account again.")
                until = min(end, cursor + MAX_SYNC_WINDOW)
                chunk = sync_topstep_journal(
                    adapter, self.store, start=cursor, end=until, account_id=account or current["account"],
                    dispatch_records=evidence,
                )
                self._publish_change()
                result["account"] = chunk["account"]
                result["imported_fills"] += chunk["imported_fills"]
                result["attributed_exits"] += chunk["attributed_exits"]
                result["warning"] = result["warning"] or chunk["warning"]
                cursor = until
            return {**result, "start": start, "end": end}

    def sync(self, data: dict) -> dict:
        source = self.controller.journal_source()
        if source is None:
            raise GateError("Connect TopstepX to sync trades.")
        now = datetime.now(timezone.utc)
        month = data.get("month") or now.strftime("%Y-%m")
        account = data.get("account")
        if account is not None and (not isinstance(account, str) or
                                   account and not fullmatch(r"topstepx:[1-9][0-9]{0,9}", account)):
            raise ValueError("Choose a TopstepX account to sync.")
        if month == "all":
            month = now.strftime("%Y-%m")
        if not isinstance(month, str) or not fullmatch(r"20[0-9]{2}-(0[1-9]|1[0-2])", month):
            raise ValueError("Choose a journal month to sync.")
        first = datetime.fromisoformat(month + "-01").replace(tzinfo=timezone.utc)
        if first > now:
            raise ValueError("Choose a month that has started.")
        previous = (first - timedelta(days=1)).replace(day=1)
        next_month = (first + timedelta(days=32)).replace(day=1)
        result = self._import_history(source, previous, min(now, next_month), account)
        return {**result, "message": "TopstepX history synced."}

    def _watch(self) -> None:
        last_session = None
        last_full_sync = 0.0
        recent_change = False
        follow_up = False
        while not self._stop.is_set():
            self._wake.clear()
            source = self.controller.journal_source()
            if source is None:
                last_session = None
                self._wake.wait(2)
                continue
            now = datetime.now(timezone.utc)
            first_sync = source[0] != last_session
            full_sync = first_sync or monotonic() - last_full_sync >= 300
            if first_sync:
                lookback = timedelta(days=45)
            elif full_sync:
                lookback = timedelta(days=3)
            else:
                lookback = timedelta(minutes=30)
            try:
                self._import_history(source, now - lookback, now)
            except (PlatformError, GateError, OSError, DatabaseError, ValueError):
                # The last good journal remains visible and manual sync can
                # report an account or connectivity error immediately.
                pass
            else:
                last_session = source[0]
                if full_sync:
                    last_full_sync = monotonic()
            if self._stop.wait(12):
                break
            # Live rows can precede their order or updated fees in REST history.
            # Recheck once after the burst, plus the periodic gap reconciliation.
            follow_up = recent_change
            recent_change = self._wake.wait(5 if follow_up else 300)
