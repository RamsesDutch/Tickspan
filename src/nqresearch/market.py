"""Read-only TopstepX market quotes for the verified dashboard connection."""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import islice
from math import isfinite
from threading import Condition, Event, Lock, Thread
from time import monotonic

from .market_bars import Backfill, Interval, MarketHistory, TradeBuffer, detect_range, parse_before, stream_bars
from .platforms.base import PlatformError
from .platforms.topstepx_market import (
    MarketAuthenticationError, MarketConnectionError, MarketQuote, MarketTrade, MarketUnavailable, stream_quotes,
)

HISTORY_SECONDS = 900
STALE_SECONDS = 15
IDLE_SECONDS = 12
CHANGE_WAIT_SECONDS = 2.0
MAX_EMBEDDED_BARS = 16
RECONNECT_MIN_SECONDS = 1
RECONNECT_MAX_SECONDS = 30
SHADOW_BOOK_AGE = timedelta(seconds=5)
SHADOW_BOOK_HISTORY = 512


@dataclass(frozen=True, slots=True)
class MarketSource:
    contract: str
    revision: int
    token: Callable[[], str] = field(repr=False, compare=False)
    tick_size: float | None = None
    tick_value: float | None = None
    symbol: str | None = None
    instrument_name: str | None = None


@dataclass(frozen=True, slots=True)
class Observed:
    quote: MarketQuote
    received: datetime
    clock: float
    segment: int


@dataclass(frozen=True, slots=True)
class LastPrice:
    value: float
    at: datetime
    clock: float
    segment: int
    from_trade: bool


@dataclass(frozen=True, slots=True)
class ExitTrade:
    trade: MarketTrade
    revision: int
    sequence: int
    continuity: int
    observed: float

    def fresh(self) -> bool:
        age = (_now() - self.trade.timestamp).total_seconds()
        return -2 <= age < STALE_SECONDS and monotonic() - self.observed < STALE_SECONDS


@dataclass(frozen=True, slots=True)
class MarketObservation:
    """One pinned trade and the book observed before it, or a terminal gap."""

    contract: str
    revision: int
    segment: int
    sequence: int
    received: datetime
    trade: MarketTrade | None = None
    quote: MarketQuote | None = None
    quote_received: datetime | None = None
    gap: str | None = None


@dataclass(slots=True)
class _ShadowLease:
    source: MarketSource
    observer: Callable[[MarketObservation], None]
    stop: Event | None = None
    sequence: int = 0
    keep_alive: Callable[[], bool] | None = None


class _Lease(Event):
    """Stop the transport when its active route or demand ends."""

    def __init__(self, expired: Callable[[], bool]) -> None:
        super().__init__()
        self._expired = expired

    def is_set(self) -> bool:
        if super().is_set():
            return True
        if self._expired():
            self.set()
        return super().is_set()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="milliseconds") if value is not None else None


def _positive_price(value) -> bool:
    return type(value) in (int, float) and isfinite(value) and value > 0


def _instrument_details(source: MarketSource | None) -> dict:
    return {
        "contract": source.contract if source is not None else None,
        "revision": source.revision if source is not None else None,
        "tick_size": source.tick_size if source is not None else None,
        "tick_value": source.tick_value if source is not None else None,
        "symbol": source.symbol if source is not None else None,
        "instrument_name": source.instrument_name if source is not None else None,
    }


class LiveMarket:
    """Coalesce verified market quotes for local viewers without sending orders."""

    def __init__(
        self, source: Callable[[], MarketSource | None], *, stream: Callable = stream_quotes,
        history: MarketHistory | None = None,
    ) -> None:
        self._read_source = source
        self._stream = stream
        self._lock = Lock()
        self._changes = Condition(self._lock)
        self._cursor = 0
        self._trade_cursor = 0
        self._account_update: tuple[int, int] | None = None
        self._source: MarketSource | None = None
        self._worker: Thread | None = None
        self._worker_source: MarketSource | None = None
        self._replacement: MarketSource | None = None
        self._stop: Event | None = None
        self._closed = False
        self._chart_requested = False
        self._last_view = 0.0
        self._segment = 0
        self._status = "disconnected"
        self._message = "Connect TopstepX to view live futures quotes."
        self._latest: Observed | None = None
        self._books: deque[Observed] = deque(maxlen=SHADOW_BOOK_HISTORY)
        self._last: LastPrice | None = None
        self._chart_close: tuple[datetime, float] | None = None
        self._points: deque[Observed] = deque(maxlen=HISTORY_SECONDS)
        self._history = history if history is not None else MarketHistory()
        self._trades = TradeBuffer()
        self._trade_floor: datetime | None = None
        self._trade_status = "disconnected"
        self._exit_trade: ExitTrade | None = None
        self._exit_sequence = 0
        self._exit_observer: Callable[[ExitTrade], None] | None = None
        self._keep_exit_feed: Callable[[MarketSource], bool] | None = None
        self._shadow: _ShadowLease | None = None
        self._shadow_paused = False

    def observe_exit_trades(self, observer: Callable[[ExitTrade], None],
                            keep_alive: Callable[[MarketSource], bool]) -> None:
        self._exit_observer = observer
        self._keep_exit_feed = keep_alive

    def exit_trade(self) -> ExitTrade | None:
        # One immutable reference, without taking the market lock during broker dispatch.
        observation = self._exit_trade
        return observation if observation is not None and observation.fresh() else None

    def observe_shadow(self, observer: Callable[[MarketObservation], None], *,
                       expected_revision: int, expected_contract: str,
                       keep_alive: Callable[[], bool] | None = None, respect_pause: bool = False) -> None:
        """Attach a queue-only observer to one verified route until a terminal gap."""
        with self._lock:
            self._sync_source()
            source = self._source
            if (source is None or source.revision != expected_revision
                    or source.contract != expected_contract):
                raise PlatformError("Select a verified TopstepX contract before starting Shadow.")
            if respect_pause and self._shadow_paused:
                raise PlatformError("Start the market feed to resume Shadow.")
            if self._shadow is not None:
                raise PlatformError("A Shadow market feed is already attached.")
            current = (self._worker_source == source and self._stop is not None
                       and not Event.is_set(self._stop))
            if current and self._trade_status == "unavailable":
                if not respect_pause:
                    raise PlatformError("Restart the market feed to retry its trade subscription.")
                self._stop.set()
                current = False
            self._shadow_paused = False
            self._shadow = _ShadowLease(source, observer, self._stop if current else None, keep_alive=keep_alive)
            if self._worker is None:
                self._launch(source)
            elif not current:
                self._replacement = source
                self._status = "connecting"
                self._message = "Starting the market feed for Shadow."
                self._publish_change()

    def shadow_paused(self, source: MarketSource) -> bool:
        with self._lock:
            return self._source == source and self._shadow_paused

    def release_shadow(self, observer: Callable[[MarketObservation], None]) -> None:
        """Release the matching observer while preserving any active chart feed."""
        with self._lock:
            lease = self._shadow
            if lease is not None and lease.observer == observer:
                self._shadow = None

    def _shadow_gap(self, message: str) -> None:
        lease = self._shadow
        if lease is None:
            return
        self._shadow = None
        try:
            lease.observer(MarketObservation(lease.source.contract, lease.source.revision, self._segment,
                                             lease.sequence + 1, _now(), gap=message))
        except Exception:
            # The observer is subordinate to the chart and broker protection.
            pass

    def _shadow_book(self, trade: MarketTrade, segment: int, received: datetime, clock: float) -> Observed | None:
        # Quotes and prints share a transport but their provider clocks can interleave.
        oldest = clock - SHADOW_BOOK_AGE.total_seconds()
        for book in reversed(self._books):
            if book.segment != segment or book.clock < oldest:
                break
            if clock < book.clock or not timedelta(0) <= received - book.received <= SHADOW_BOOK_AGE:
                continue
            at = book.quote.timestamp
            if at is None or timedelta(0) <= trade.timestamp - at <= SHADOW_BOOK_AGE:
                return book
        return None

    def _shadow_trade(self, source: MarketSource, stop: Event, trade: MarketTrade,
                      segment: int, received: datetime, clock: float) -> None:
        lease = self._shadow
        if lease is None or lease.source != source or lease.stop is not stop:
            return
        if self._read_source() != source:
            self._shadow_gap("The TopstepX connection or contract changed.")
            return
        if not -2 <= (received - trade.timestamp).total_seconds() < STALE_SECONDS:
            self._shadow_gap("The market feed delivered a stale or future trade.")
            return
        book = self._shadow_book(trade, segment, received, clock)
        lease.sequence += 1
        try:
            # Queue-only callback. Serializing with the market lock guarantees
            # no trade from this lease will be emitted after a terminal gap.
            lease.observer(MarketObservation(source.contract, source.revision, segment, lease.sequence, received,
                                             trade, book.quote if book else None, book.received if book else None))
        except Exception:
            self._shadow_gap("The Shadow worker could not accept market observations.")

    def read(self) -> dict:
        with self._lock:
            now = self._sync_source()
            return self._snapshot(now)

    def read_changes(self, cursor: int | None, *, chart: tuple[str, int, str] | None = None) -> dict:
        """Wait for a feed update, optionally including the active chart's cached delta."""
        if chart is not None:
            interval, after, tail = chart
            parse_before(tail, _now())
        with self._changes:
            now = self._sync_source()
            # A timeout also refreshes heartbeat and stale status on a quiet feed.
            if cursor == self._cursor and self._source is not None:
                self._changes.wait_for(lambda: self._cursor != cursor or self._closed, CHANGE_WAIT_SECONDS)
                now = self._sync_source()
            result = self._snapshot(now, compact=True)
        if chart is not None and result["can_pause"] and result["trade_cursor"] > after:
            delta = self.bars(interval, live_only=True, after=after, tail=tail)
            if ((result["contract"], result["revision"]) == (delta["contract"], delta["revision"])
                    and result["stream_segment"] == delta["stream_segment"]
                    and len(delta["bars"]) <= MAX_EMBEDDED_BARS):
                result["chart"] = delta
        return result

    def _publish_change(self) -> None:
        self._cursor += 1
        self._changes.notify_all()

    def notice_account_update(self, revision: int, account_update: int) -> None:
        """Notify market viewers of a verified account change without another broker read."""
        with self._changes:
            previous = self._account_update
            if not self._closed and (previous is None or (revision, account_update) > previous):
                self._account_update = revision, account_update
                self._publish_change()

    def market_range(self, source: MarketSource, interval: Interval) -> dict:
        bars = self._history.latest_cached(source.revision, source.contract, interval)
        return detect_range(interval, bars, _now())

    def bars(
        self, interval: str, *, before: str | None = None, live_only: bool = False,
        after: int | None = None, tail: str | None = None,
    ) -> dict:
        timeframe = Interval.parse(interval)
        now = _now()
        cursor = parse_before(before, now)
        if live_only and cursor is not None:
            raise ValueError("Choose either historical bars or live updates.")
        if (after is not None or tail is not None) and (not live_only or after is None or tail is None):
            raise ValueError("Use a trade cursor and latest chart bar together for live updates.")
        tail_at = parse_before(tail, now)
        with self._lock:
            self._sync_source()
            source = self._source

        if source is None:
            return self._empty_chart(timeframe, "disconnected", "Connect TopstepX to view futures bars.")
        backfill = self._history.read(source.revision, source.contract, source.token,
                                      timeframe, now, cursor, live_only)

        with self._lock:
            self._sync_source()
            if self._source != source:
                return self._empty_chart(timeframe, "disconnected", "The market connection changed.")
            if cursor is None and not live_only and self._last is None and backfill.status == "ready" and backfill.bars:
                self._remember_chart_close(timeframe, backfill)
            trades = self._trades.snapshot() if cursor is None else None
            trade_floor, trade_status = self._trade_floor, self._trade_status
            trade_cursor, segment = self._trade_cursor, self._segment

        current_time = _now()
        overlay = ()
        if trades and backfill.bars:
            anchor = backfill.bars[-1].at
            since = None
            if live_only and tail_at is not None and after is not None:
                added = trade_cursor - after
                if 0 <= added <= len(trades):
                    changed_at = min((trade.timestamp for trade in islice(reversed(trades), added)
                                      if anchor <= trade.timestamp <= current_time), default=None)
                    changed_bar = timeframe.bucket(anchor, changed_at) if changed_at is not None else None
                    since = min(tail_at, changed_bar) if changed_bar is not None else tail_at
            overlay = stream_bars(timeframe, backfill, trades, trade_floor, current_time, since=since)
        if live_only:
            bars = overlay
        elif overlay:
            bars_by_time = {bar.at: bar for bar in backfill.bars}
            bars_by_time.update((bar.at, bar) for bar in overlay)
            bars = sorted(bars_by_time.values(), key=lambda bar: bar.at)
        else:
            bars = backfill.bars
        status, message = backfill.status, backfill.message
        if live_only:
            status = "ready" if bars else "empty"
            message = ""
        if trade_status == "unavailable" and cursor is None:
            message = message or "TopstepX did not confirm the live trade feed. Chart bars update from history."
        latest_bar = bars[-1] if bars else backfill.bars[-1] if backfill.bars else None
        forming = None
        if cursor is None and latest_bar is not None and latest_bar.partial and trade_status == "live" and trades:
            max_age = timedelta(seconds=STALE_SECONDS)
            earliest = max(latest_bar.at, current_time - max_age)
            last_trade_at = trades.newest(earliest, current_time)
            close_at = timeframe.end(latest_bar.at)
            if last_trade_at is not None and current_time < min(close_at, last_trade_at + max_age):
                forming = {"at": _iso(latest_bar.at), "close_at": _iso(close_at),
                           "fresh_until": _iso(last_trade_at + max_age)}
        return {**_instrument_details(source), "interval": timeframe.label,
                "status": status, "message": message, "stream_status": trade_status,
                "has_more": not live_only and bool(backfill.bars),
                "bars": [bar.payload() for bar in bars], "forming": forming, "trade_cursor": trade_cursor,
                "stream_segment": segment}

    @staticmethod
    def _empty_chart(interval: Interval, status: str, message: str) -> dict:
        return {**_instrument_details(None), "interval": interval.label,
                "status": status, "message": message, "stream_status": status,
                "has_more": False, "bars": [], "forming": None}

    def start(self, *, expected_revision: int | None = None) -> dict:
        with self._lock:
            now = self._sync_source()
            source = self._source
            if source is not None and (expected_revision is None or source.revision == expected_revision):
                self._shadow_paused = False
                self._chart_requested = True
                if self._worker is None:
                    self._launch(source)
                elif self._worker_source != source or Event.is_set(self._stop):
                    self._replacement = source
                    self._status = "connecting"
                    self._message = "Switching the market feed to the selected contract."
                    self._publish_change()
            return self._snapshot(now)

    def pause(self) -> dict:
        with self._lock:
            now = self._sync_source()
            if self._source is not None:
                self._shadow_paused = True
                self._chart_requested = False
                self._shadow_gap("The market feed was paused.")
                self._replacement = None
                if self._stop is not None:
                    self._stop.set()
                self._status = "paused"
                self._trade_status = "paused"
                self._exit_trade = None
                self._message = "Market feed paused. Select Start feed when you want to resume."
                self._publish_change()
            return self._snapshot(now)

    def _sync_source(self) -> float:
        now = monotonic()
        source = None if self._closed else self._read_source()
        if source != self._source:
            self._change_source(source)
        if source is not None:
            self._last_view = now
        return now

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._shadow_gap("The dashboard shut down.")
            self._change_source(None)

    def _change_source(self, source: MarketSource | None) -> None:
        self._shadow_gap("The TopstepX connection or contract changed.")
        self._shadow_paused = False
        if self._stop is not None:
            self._stop.set()
        self._chart_requested = False
        self._source = source
        self._replacement = None
        self._latest = None
        self._books.clear()
        self._last = None
        self._chart_close = None
        self._points.clear()
        self._history.reset()
        self._clear_trades()
        self._status = "disconnected" if source is None else "paused"
        self._trade_status = self._status
        self._message = ("Connect TopstepX to view live futures quotes." if source is None
                         else "Market feed paused. Start it when you’re ready to use the TopstepX quote session.")
        self._publish_change()

    def _remember_chart_close(self, timeframe: Interval, backfill: Backfill) -> None:
        # History establishes a display value before the first live trade.
        # The candle does not provide an exact trade timestamp.
        bar = backfill.bars[-1]
        if backfill.requested_at is None or not _positive_price(bar.close):
            return
        as_of = min(timeframe.end(bar.at), backfill.requested_at)
        previous = self._chart_close
        if previous is not None and as_of < previous[0]:
            return
        self._chart_close = (as_of, bar.close)
        if previous is None or bar.close != previous[1]:
            self._publish_change()

    def _expired(self, source: MarketSource) -> bool:
        with self._lock:
            current = self._source == source
            idle = monotonic() - self._last_view >= IDLE_SECONDS
            chart = self._chart_requested
            lease = self._shadow
            if lease is not None and lease.keep_alive is not None and not lease.keep_alive():
                self._shadow = lease = None
            shadow = lease is not None and lease.source == source
        idle = idle and not (chart or shadow)
        keep_exits = idle and self._keep_exit_feed is not None and self._keep_exit_feed(source)
        return not current or (idle and not keep_exits) or self._read_source() != source

    def _launch(self, source: MarketSource) -> None:
        stop = _Lease(lambda: self._expired(source))
        worker = Thread(target=self._run, args=(source, stop), name="topstepx-market", daemon=True)
        self._stop = stop
        self._worker = worker
        self._worker_source = source
        if self._shadow is not None and self._shadow.source == source:
            self._shadow.stop = stop
        self._replacement = None
        self._status = "connecting"
        self._clear_trades()
        self._books.clear()
        self._trade_status = "waiting"
        self._message = "Connecting to the TopstepX market feed."
        self._publish_change()
        worker.start()

    def _mark(self, source: MarketSource, stop: Event, segment: int, status: str, message: str) -> None:
        with self._lock:
            if (self._source == source and self._stop is stop and self._segment == segment
                    and not Event.is_set(stop)):
                self._status, self._message = status, message
                self._publish_change()

    def _remember_last(self, value: float, at: datetime, received: datetime,
                       clock: float, segment: int, *, from_trade: bool = False) -> None:
        previous = self._last
        # A partial quote must not erase a price, and a delayed print must
        # not replace a newer observation. At equal times the print wins.
        if (at - received).total_seconds() > 2 or (previous is not None and (
            at < previous.at or (previous.from_trade and not from_trade
                                 and (at == previous.at or value == previous.value))
        )):
            return
        self._last = LastPrice(value, at, clock, segment, from_trade)

    def _record(self, source: MarketSource, stop: Event, quote: MarketQuote, segment: int) -> None:
        if stop.is_set() or quote.contract_id != source.contract:
            return
        present = [value for value in (quote.last, quote.bid, quote.ask) if value is not None]
        if not present or not all(_positive_price(value) for value in present):
            return
        if quote.timestamp is not None and quote.timestamp.utcoffset() is None:
            return
        received, clock = _now(), monotonic()
        with self._lock:
            if (self._source != source or self._stop is not stop or self._segment != segment
                    or Event.is_set(stop)):
                return
            if (self._latest is not None and self._latest.segment == segment
                    and self._latest.quote.timestamp is not None and quote.timestamp is not None
                    and quote.timestamp < self._latest.quote.timestamp):
                return
            observed = Observed(quote, received, clock, segment)
            self._latest = observed
            if quote.bid is not None and quote.ask is not None and quote.bid <= quote.ask:
                self._books.append(observed)
            self._status, self._message = "live", "Receiving TopstepX market quotes."
            if quote.last is not None:
                self._remember_last(quote.last, quote.timestamp or received, received, clock, segment)
            if quote.last is not None and (quote.timestamp is None
                    or (received - quote.timestamp).total_seconds() < STALE_SECONDS):
                if (self._points and self._points[-1].segment == segment
                        and int(self._points[-1].clock) == int(clock)):
                    self._points[-1] = observed
                else:
                    self._points.append(observed)
            self._publish_change()

    def _clear_trades(self) -> None:
        self._trades.clear()
        self._trade_floor = None
        self._exit_trade = None

    def _record_trade(self, source: MarketSource, stop: Event, trade: MarketTrade, segment: int) -> None:
        if (trade.contract_id != source.contract or not _positive_price(trade.price)
                or type(trade.volume) is not int or trade.volume <= 0 or trade.timestamp.utcoffset() is None):
            return
        observed = None
        with self._lock:
            if (self._source != source or self._stop is not stop or self._segment != segment
                    or Event.is_set(stop)):
                return
            evicted = self._trades.append(trade)
            if self._trade_floor is None:
                self._trade_floor = trade.timestamp
            elif evicted is not None:
                self._trade_floor = max(self._trade_floor, evicted.timestamp)
            self._trade_status = "live"
            clock = monotonic()
            received = _now()
            self._remember_last(trade.price, trade.timestamp, received, clock, segment, from_trade=True)
            self._trade_cursor += 1
            self._publish_change()
            shadow = self._shadow
            if self._exit_observer is not None:
                previous = self._exit_trade
                self._exit_sequence += 1
                continuous = previous is not None and previous.fresh()
                continuity = previous.continuity if continuous else self._exit_sequence
                candidate = ExitTrade(trade, source.revision, self._exit_sequence, continuity, clock)
                if candidate.fresh() and (previous is None or trade.timestamp >= previous.trade.timestamp):
                    self._exit_trade = observed = candidate
        if observed is not None:
            self._exit_observer(observed)
        if shadow is not None:
            with self._lock:
                if self._shadow is shadow and not Event.is_set(stop):
                    self._shadow_trade(source, stop, trade, segment, received, clock)

    def _stream_segment(self, source: MarketSource, stop: Event, segment: int) -> None:
        def receive(quote: MarketQuote) -> None:
            self._record(source, stop, quote, segment)

        def ready() -> None:
            self._mark(source, stop, segment, "waiting", "Subscribed. Waiting for the first quote.")

        def trade_unavailable() -> None:
            with self._lock:
                if (self._source == source and self._stop is stop and self._segment == segment
                        and not Event.is_set(stop)):
                    if self._shadow is not None and self._shadow.stop is stop:
                        self._shadow_gap("TopstepX trade observations are unavailable.")
                    self._trade_status = "unavailable"
                    self._exit_trade = None
                    self._publish_change()

        token = source.token()
        if not stop.is_set():
            self._stream(token, source.contract, receive, stop, on_ready=ready,
                         on_trade=lambda trade: self._record_trade(source, stop, trade, segment),
                         on_trade_unavailable=trade_unavailable)

    def _run(self, source: MarketSource, stop: Event) -> None:
        status = "paused"
        message = "The market feed closed. Select Start feed when you’re ready to resume."
        delay = RECONNECT_MIN_SECONDS
        with self._lock:
            self._segment += 1
            segment = self._segment

        try:
            while not stop.is_set():
                try:
                    self._stream_segment(source, stop, segment)
                except (MarketConnectionError, ConnectionError, TimeoutError):
                    message = "TopstepX market quotes disconnected. Start the feed to try again."
                if stop.is_set():
                    break
                with self._lock:
                    if (self._source != source or self._stop is not stop or Event.is_set(stop)
                            or not self._chart_requested):
                        break
                    if self._status == "live" or self._trade_status == "live":
                        delay = RECONNECT_MIN_SECONDS
                    # A chart can resume, but the old quote, observations and
                    # protective-exit continuity end with this segment.
                    if self._shadow is not None and self._shadow.stop is stop:
                        self._shadow_gap("The live TopstepX market connection ended.")
                    self._clear_trades()
                    self._latest = None
                    self._books.clear()
                    self._segment += 1
                    segment = self._segment
                    self._status = self._trade_status = "reconnecting"
                    self._message = "TopstepX market data was interrupted. Retrying the feed."
                    self._publish_change()
                if stop.wait(delay):
                    break
                delay = min(RECONNECT_MAX_SECONDS, delay * 2)
        except MarketUnavailable as exc:
            status, message = "unavailable", str(exc)
        except MarketAuthenticationError:
            message = "TopstepX declined market access. Check the active session and refresh your TopstepX connection before starting again."
        except PlatformError:
            message = "TopstepX could not continue this market subscription. Check the active session before starting again."
        except Exception:
            message = "The market feed stopped. Select Start feed to try again."
        finally:
            with self._lock:
                if self._stop is stop:
                    self._exit_trade = None
                    if self._shadow is not None and self._shadow.stop is stop:
                        self._shadow_gap("The live TopstepX market connection ended.")
                    if self._source == source and self._status != "paused":
                        if Event.is_set(stop):
                            message = "Market feed paused. Select Start feed to resume."
                        self._status, self._message = status, message
                        self._trade_status = status
                    self._stop = None
                    self._worker = None
                    self._worker_source = None
                    self._publish_change()
                    if self._replacement is not None and self._replacement == self._source:
                        self._launch(self._replacement)
                    else:
                        self._chart_requested = False

    def _snapshot(self, now: float, *, compact: bool = False) -> dict:
        current_time = _now()
        while self._points and now - self._points[0].clock >= HISTORY_SECONDS:
            self._points.popleft()
        latest = self._latest
        last = self._last
        status, message = self._status, self._message
        quote = None
        if latest is not None:
            data = latest.quote
            provider_age = ((current_time - data.timestamp).total_seconds()
                            if data.timestamp is not None else 0)
            if status == "live" and max(now - latest.clock, provider_age) >= STALE_SECONDS:
                status, message = "stale", "No recent quote. The market may be closed or the feed delayed."
            quote = {"bid": data.bid, "ask": data.ask,
                     "at": _iso(data.timestamp), "received_at": _iso(latest.received)}
        if last is not None or quote is not None or self._chart_close is not None:
            quote = quote if quote is not None else {"bid": None, "ask": None, "at": None, "received_at": None}
            last_fresh = last is not None and last.segment == self._segment and self._status in {"live", "waiting"} and (
                -2 <= (current_time - last.at).total_seconds() < STALE_SECONDS and now - last.clock < STALE_SECONDS
            )
            quote.update(last=last.value if last is not None else None,
                         last_at=_iso(last.at) if last is not None else None, last_fresh=last_fresh)
            if last is None and self._chart_close is not None:
                quote.update(last=self._chart_close[1], last_source="bar_close")
        source = self._source
        busy = self._worker is not None
        result = {
            "status": status,
            "stream_status": self._trade_status,
            "source": "TopstepX" if source is not None else None,
            **_instrument_details(source),
            "message": message,
            "can_start": source is not None and not busy,
            "can_pause": source is not None and busy and self._status != "paused",
            "quote": quote,
            "updated_at": _iso(current_time),
            "cursor": self._cursor, "trade_cursor": self._trade_cursor, "stream_segment": self._segment,
        }
        if source is not None and self._account_update is not None and source.revision == self._account_update[0]:
            result["account_update"] = self._account_update[1]
        if not compact:
            result["points"] = [{"at": _iso(point.received), "last": point.quote.last,
                                 "segment": point.segment} for point in self._points]
        return result
