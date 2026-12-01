"""TopstepX OHLCV history and displayed trade-stream bars."""

from calendar import monthrange
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from itertools import pairwise
from math import isfinite
import re
from statistics import median
from threading import Lock
from time import monotonic

from .platforms.base import PlatformError, TransportError
from .platforms.topstepx import contract_symbol
from .platforms.topstepx_http import BASE_URL, request_json
from .platforms.topstepx_market import MarketTrade


PAGE_SIZE = 480
HISTORY_TTL = 15
PAGE_TTL = 900
MAX_CACHED_PAGES = 20
MAX_LIVE_TRADES = 40_000
RATE_WINDOW = 30
RATE_BUDGET = 40
RATE_COOLDOWN = 30
MAX_UNITS = {"s": 3600, "m": 1440, "h": 168, "d": 31, "w": 52, "mo": 12}
UNITS = {"s": (1, 1), "m": (2, 60), "h": (3, 3600), "d": (4, 86400),
         "w": (5, 604800), "mo": (6, 2678400)}
_CUTOFF = datetime(2000, 1, 1, tzinfo=timezone.utc)
_TRADES_PER_BLOCK = 256
RANGE_LOOKBACK = 12
RANGE_EFFICIENCY_MAX = 0.35
RECENT_TREND_BARS = 6
MIN_CLOSE_MEDIAN_STEP = 0.5
MIN_RECENT_TREND_MOVE = 1.75
MIN_RECENT_TREND_FIT = 0.65
MAX_CALENDAR_BREAK = timedelta(days=3)


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="milliseconds")


def _parse_utc(value: object) -> datetime:
    if not isinstance(value, str) or len(value) > 40 or "T" not in value:
        raise ValueError("Timestamp must be an ISO date and time with a UTC offset.")
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is not None:
            return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    raise ValueError("Timestamp must be an ISO date and time with a UTC offset.")


def parse_before(value: str | None, now: datetime) -> datetime | None:
    if value is None:
        return None
    parsed = _parse_utc(value)
    if not _CUTOFF <= parsed <= now:
        raise ValueError("The market history timestamp is outside the available date range.")
    return parsed


@dataclass(frozen=True, slots=True)
class Interval:
    unit: str
    size: int

    @classmethod
    def parse(cls, value: str) -> "Interval":
        match = re.fullmatch(r"([1-9][0-9]{0,3})(s|m|h|d|w|mo)", value) if isinstance(value, str) else None
        if match is None:
            raise ValueError("Use a timeframe such as 15s, 5m, 2h, 1d, 1w, or 1mo.")
        size, unit = int(match[1]), match[2]
        if size > MAX_UNITS[unit]:
            raise ValueError(f"Choose a timeframe no larger than {MAX_UNITS[unit]}{unit}.")
        return cls(unit, size)

    @property
    def label(self) -> str:
        return f"{self.size}{self.unit}"

    @property
    def seconds(self) -> int:
        return UNITS[self.unit][1] * self.size

    def end(self, start: datetime) -> datetime:
        if self.unit != "mo":
            return start + timedelta(seconds=self.seconds)
        year, offset = divmod(start.year * 12 + start.month - 1 + self.size, 12)
        month = offset + 1
        return start.replace(year=year, month=month, day=min(start.day, monthrange(year, month)[1]))

    def bucket(self, anchor: datetime, timestamp: datetime) -> datetime | None:
        if self.unit in ("d", "w", "mo"):
            # Keep the broker's trading calendar as the source of session boundaries.
            return anchor if timestamp < self.end(anchor) else None
        step = (timestamp - anchor) // timedelta(seconds=self.seconds)
        return anchor + timedelta(seconds=step * self.seconds)


@dataclass(frozen=True, slots=True)
class PriceBar:
    at: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int | None
    partial: bool = False
    source: str = "history"

    def payload(self) -> dict:
        return {"at": _iso(self.at), "open": self.open, "high": self.high,
                "low": self.low, "close": self.close, "volume": self.volume,
                "partial": self.partial, "source": self.source}


@dataclass(frozen=True, slots=True)
class Backfill:
    bars: tuple[PriceBar, ...] = ()
    requested_at: datetime | None = None
    status: str = "empty"
    message: str = "No bars are available for this timeframe."


def _close_efficiency(closes: list[float]) -> float:
    distance = sum(abs(right - left) for left, right in pairwise(closes))
    return abs(closes[-1] - closes[0]) / distance if distance else 0.0


def _recent_close_direction(closes: list[float], typical_range: float) -> int:
    center = (len(closes) - 1) / 2
    mean = sum(closes) / len(closes)
    offsets = [index - center for index in range(len(closes))]
    time_variance = sum(offset * offset for offset in offsets)
    price_variance = sum((price - mean) ** 2 for price in closes)
    covariance = sum(offset * (price - mean) for offset, price in zip(offsets, closes))
    fitted_move = covariance * (len(closes) - 1) / time_variance
    if (price_variance == 0 or abs(fitted_move) < MIN_RECENT_TREND_MOVE * typical_range
            or covariance ** 2 < MIN_RECENT_TREND_FIT * time_variance * price_variance):
        return 0
    return 1 if fitted_move > 0 else -1


def detect_range(interval: Interval, bars: tuple[PriceBar, ...], now: datetime) -> dict:
    """Classify close rotation and direction across a continuous run of completed bars."""
    intraday = interval.unit in ("s", "m", "h")
    closed = []
    for bar in reversed(bars):
        end = interval.end(bar.at)
        if bar.partial or end > now:
            if closed:
                break
            continue
        if closed:
            gap = closed[-1].at - end
            # Intraday intervals have fixed spacing. Calendar intervals can
            # skip a weekend or holiday without crossing a data outage.
            if (intraday and gap != timedelta(0)) or (not intraday and gap > MAX_CALENDAR_BREAK):
                break
        closed.append(bar)
        if len(closed) == RANGE_LOOKBACK:
            break
    base = {"interval": interval.label, "bars": len(closed)}
    if len(closed) < RANGE_LOOKBACK:
        return {**base, "status": "warming_up"}
    end = interval.end(closed[0].at)
    if now - end > timedelta(seconds=max(interval.seconds * 2, HISTORY_TTL * 2)):
        return {**base, "status": "stale"}
    closed.reverse()
    closes = [bar.close for bar in closed]
    true_ranges = [max(right.high - right.low, abs(right.high - left.close), abs(right.low - left.close))
                   for left, right in pairwise(closed)]
    typical_range = median(true_ranges) or sum(true_ranges) / len(true_ranges)
    group = RANGE_LOOKBACK // 3
    early, middle, late = (median(closes[index:index + group]) for index in range(0, RANGE_LOOKBACK, group))
    shifts = middle - early, late - middle
    minimum_step = MIN_CLOSE_MEDIAN_STEP * typical_range
    if min(shifts) > minimum_step:
        broad = 1
    elif max(shifts) < -minimum_step:
        broad = -1
    else:
        broad = 0
    recent = closes[-RECENT_TREND_BARS:]
    recent_direction = _recent_close_direction(recent, typical_range)
    efficiency = _close_efficiency(closes)
    if broad and recent_direction and broad != recent_direction:
        status, reason = "mixed", "Recent closes oppose the broader move."
    elif broad or recent_direction:
        status = "trend_up" if (broad or recent_direction) > 0 else "trend_down"
        direction = "higher" if status == "trend_up" else "lower"
        reason = f"Closing levels are stepping {direction}." if broad else f"The last six closes trend {direction}."
    elif (max(efficiency, _close_efficiency(recent)) <= RANGE_EFFICIENCY_MAX
          and max(map(abs, shifts)) <= typical_range):
        status, reason = "range", "Closes are rotating within overlapping levels."
    else:
        status, reason = "mixed", "Closed bars show mixed direction."
    return {**base, "status": status, "low": min(bar.low for bar in closed),
            "high": max(bar.high for bar in closed), "efficiency": round(efficiency, 3), "at": _iso(end),
            "reason": reason}


@dataclass(slots=True)
class CachedPage:
    result: Backfill = Backfill()
    retry_at: float = 0.0
    pending: bool = False


@dataclass(slots=True)
class _TradeBucket:
    first: MarketTrade
    last: MarketTrade
    high: float
    low: float
    volume: int

    def add(self, trade: MarketTrade) -> None:
        if trade.timestamp < self.first.timestamp:
            self.first = trade
        if trade.timestamp >= self.last.timestamp:
            self.last = trade
        if trade.price > self.high:
            self.high = trade.price
        if trade.price < self.low:
            self.low = trade.price
        self.volume += trade.volume

    def merge(self, block: "_TradeBucket") -> None:
        if block.first.timestamp < self.first.timestamp:
            self.first = block.first
        if block.last.timestamp >= self.last.timestamp:
            self.last = block.last
        self.high = max(self.high, block.high)
        self.low = min(self.low, block.low)
        self.volume += block.volume


@dataclass(frozen=True, slots=True)
class _TradeBlock:
    trades: tuple[MarketTrade, ...]
    summary: _TradeBucket

    @property
    def earliest(self) -> datetime:
        return self.summary.first.timestamp

    @property
    def latest(self) -> datetime:
        return self.summary.last.timestamp

    @classmethod
    def from_trades(cls, trades: tuple[MarketTrade, ...]) -> "_TradeBlock":
        iterator = iter(trades)
        first = next(iterator)
        summary = _TradeBucket(first, first, first.price, first.price, first.volume)
        for trade in iterator:
            summary.add(trade)
        return cls(trades, summary)


@dataclass(frozen=True, slots=True)
class TradeSnapshot:
    blocks: tuple[_TradeBlock, ...]
    count: int

    def __len__(self) -> int:
        return self.count

    def __reversed__(self) -> Iterator[MarketTrade]:
        for block in reversed(self.blocks):
            yield from reversed(block.trades)

    def candidates(self, earliest: datetime, latest: datetime) -> Iterator[MarketTrade]:
        """Visit only blocks that can contain relevant trades, in arrival order."""
        for block in self.blocks:
            if block.earliest <= latest and block.latest >= earliest:
                yield from block.trades

    def newest(self, earliest: datetime, latest: datetime) -> datetime | None:
        result = None
        for block in reversed(self.blocks):
            if block.earliest > latest or block.latest < earliest or (result is not None and block.latest <= result):
                continue
            if block.latest <= latest:
                result = block.latest
            else:
                result = max((trade.timestamp for trade in block.trades
                              if (result or earliest) <= trade.timestamp <= latest), default=result)
        return result


class TradeBuffer:
    """Keep a bounded arrival-order buffer with cheap ranged read snapshots."""

    def __init__(self) -> None:
        self._blocks: deque[_TradeBlock] = deque()
        self._tail: list[MarketTrade] = []
        self._skip = 0
        self._count = 0
        self._snapshot: TradeSnapshot | None = None

    def clear(self) -> None:
        self._blocks.clear()
        self._tail.clear()
        self._skip = self._count = 0
        self._snapshot = None

    def append(self, trade: MarketTrade) -> MarketTrade | None:
        evicted = None
        if self._count == MAX_LIVE_TRADES:
            evicted = self._blocks[0].trades[self._skip]
            self._skip += 1
            if self._skip == _TRADES_PER_BLOCK:
                self._blocks.popleft()
                self._skip = 0
        else:
            self._count += 1
        self._tail.append(trade)
        if len(self._tail) == _TRADES_PER_BLOCK:
            self._blocks.append(_TradeBlock.from_trades(tuple(self._tail)))
            self._tail.clear()
        self._snapshot = None
        return evicted

    def snapshot(self) -> TradeSnapshot:
        if self._snapshot is None:
            blocks = list(self._blocks)
            if self._skip:
                blocks[0] = _TradeBlock.from_trades(blocks[0].trades[self._skip:])
            if self._tail:
                blocks.append(_TradeBlock.from_trades(tuple(self._tail)))
            self._snapshot = TradeSnapshot(tuple(blocks), self._count)
        return self._snapshot


def _parse_bar(raw: object) -> PriceBar:
    if not isinstance(raw, dict):
        raise ValueError("Invalid market bar.")
    at = _parse_utc(raw.get("t"))
    prices = [raw.get(field) for field in ("o", "h", "l", "c")]
    if not all(type(price) in (int, float) and 0 < price < 1e9 and isfinite(price) for price in prices):
        raise ValueError("Invalid market bar prices.")
    opened, high, low, closed = prices
    volume = raw.get("v")
    if (not low <= min(opened, closed) <= max(opened, closed) <= high
            or type(volume) not in (int, float) or not 0 <= volume < 2 ** 53 or volume != int(volume)):
        raise ValueError("Invalid market bar range or volume.")
    return PriceBar(at, float(opened), float(high), float(low), float(closed), int(volume))


def retrieve_bars(
    contract: str, token: str, interval: Interval, now: datetime, before: datetime | None,
) -> tuple[PriceBar, ...]:
    """Return normalized bars for the verified simulated account's contract."""
    if contract_symbol(contract) is None:
        raise PlatformError("Select a verified TopstepX futures contract to load market history.")
    if (not isinstance(token, str) or not token or len(token) > 8192
            or any(not 33 <= ord(char) <= 126 for char in token)):
        raise PlatformError("TopstepX market history requires an active API session.")
    end = before - timedelta(milliseconds=1) if before is not None else now
    window = timedelta(seconds=min(max(604800, PAGE_SIZE * interval.seconds * 2), 126230400))
    start = max(_CUTOFF, end - window)
    if end <= start:
        return ()
    raw = request_json(
        BASE_URL + "/api/History/retrieveBars", method="POST",
        headers={"Authorization": f"Bearer {token}"},
        payload={"contractId": contract, "live": False, "startTime": _iso(start),
                 "endTime": _iso(end), "unit": UNITS[interval.unit][0], "unitNumber": interval.size,
                 "limit": PAGE_SIZE + 1, "includePartialBar": before is None},
    )
    if (not isinstance(raw, dict) or raw.get("success") is not True
            or type(raw.get("errorCode")) is not int or raw["errorCode"] != 0
            or not isinstance(raw.get("bars"), list) or len(raw["bars"]) > PAGE_SIZE + 1):
        raise PlatformError("TopstepX returned an invalid market history response.")

    rows = {}
    try:
        for item in raw["bars"]:
            bar = _parse_bar(item)
            if not start <= bar.at <= end:
                continue
            if bar.at in rows and rows[bar.at] != bar:
                raise ValueError("Conflicting bars at the same timestamp.")
            rows[bar.at] = bar
        bars = tuple(sorted(rows.values(), key=lambda bar: bar.at)[-PAGE_SIZE:])
        if before is None and bars and interval.end(bars[-1].at) > now:
            bars = (*bars[:-1], replace(bars[-1], partial=True))
    except (ValueError, OverflowError):
        raise PlatformError("TopstepX returned invalid OHLCV data.") from None
    return bars


class MarketHistory:
    """Cache and coalesce bounded reads without starting a market session."""

    def __init__(self, retrieve: Callable = retrieve_bars) -> None:
        self._retrieve = retrieve
        self._lock = Lock()
        self._pages: OrderedDict[tuple[int, str, Interval, datetime | None], CachedPage] = OrderedDict()
        self._request_times: deque[float] = deque()
        self._cooldown_until = 0.0

    def reset(self) -> None:
        with self._lock:
            self._pages.clear()

    def latest_cached(self, revision: int, contract: str, interval: Interval) -> tuple[PriceBar, ...]:
        with self._lock:
            page = self._pages.get((revision, contract, interval, None))
            return page.result.bars if page is not None else ()

    def read(
        self, revision: int, contract: str, token: Callable[[], str], interval: Interval,
        now: datetime, before: datetime | None, live_only: bool,
    ) -> Backfill:
        key = (revision, contract, interval, before)
        clock = monotonic()
        with self._lock:
            page = self._pages.get(key)
            if page is not None:
                self._pages.move_to_end(key)
            if live_only:
                return page.result if page is not None else Backfill()
            if page is not None:
                if page.pending and page.result.requested_at is None:
                    return Backfill(status="loading", message="Loading TopstepX history.")
                if page.pending or clock < page.retry_at:
                    return page.result
            while self._request_times and self._request_times[0] <= clock - RATE_WINDOW:
                self._request_times.popleft()
            if len(self._request_times) >= RATE_BUDGET or clock < self._cooldown_until:
                result = page.result if page is not None else Backfill()
                return replace(result, status="unavailable", message="TopstepX history is rate-limited. Try again shortly.")
            if page is None:
                if len(self._pages) >= MAX_CACHED_PAGES:
                    oldest = next((key for key, item in self._pages.items() if not item.pending), None)
                    if oldest is None:
                        return Backfill(status="loading", message="Loading TopstepX history.")
                    del self._pages[oldest]
                page = CachedPage()
                self._pages[key] = page
            self._request_times.append(clock)
            page.pending = True

        cooldown = 0.0
        retry = PAGE_TTL if before is not None else HISTORY_TTL
        result = page.result
        try:
            bars = self._retrieve(contract, token(), interval, now, before)
            result = Backfill(bars, now, "ready", "") if bars else Backfill(requested_at=now)
        except PlatformError as exc:
            if isinstance(exc, TransportError) and exc.status_code == 429:
                cooldown = RATE_COOLDOWN
                message = "TopstepX history is rate-limited. Try again shortly."
            elif isinstance(exc, TransportError) and exc.status_code in (401, 403):
                message = "TopstepX declined history access. Refresh the active connection."
            else:
                message = "TopstepX market history is unavailable. Check the active connection or try again."
            result = replace(page.result, status="unavailable", message=message)
            retry = HISTORY_TTL
        finally:
            with self._lock:
                page.result = result
                page.pending = False
                # Retry deadlines start when the broker response arrived.
                clock = monotonic()
                page.retry_at = clock + retry
                if cooldown:
                    self._cooldown_until = max(self._cooldown_until, clock + cooldown)
        return result


def _stream_blocks(trades: TradeSnapshot, interval: Interval, latest: PriceBar, cutoff: datetime,
                   earliest: datetime, now: datetime):
    for block in trades.blocks:
        first, last = block.earliest, block.latest
        if last < earliest or first > now:
            continue
        if earliest <= first and last <= now:
            at = interval.bucket(latest.at, first)
            if at is None:
                continue
            if last < interval.end(at):
                if at != latest.at or (latest.partial and first > cutoff):
                    yield at, block.summary
                    continue
                if not latest.partial or last <= cutoff:
                    continue
        # Blocks crossing a candle boundary, the history cutoff or the query
        # bounds need their individual trades to preserve exact OHLCV.
        yield None, block.trades


def stream_bars(
    interval: Interval, history: Backfill, trades: Iterable[MarketTrade] | TradeSnapshot,
    coverage_floor: datetime | None, now: datetime, *, since: datetime | None = None,
) -> tuple[PriceBar, ...]:
    """Use broker anchors and actual trades. Never add uncertain overlapping volume."""
    if not history.bars or history.requested_at is None:
        return ()
    latest = history.bars[-1]
    earliest = max(latest.at, since) if since is not None else latest.at
    chunks = (_stream_blocks(trades, interval, latest, history.requested_at, earliest, now)
              if isinstance(trades, TradeSnapshot) else ((None, trades),))
    groups: dict[datetime, _TradeBucket] = {}
    current_at = None
    current_end = None
    group = None
    for at, chunk in chunks:
        if at is not None:
            target = groups.get(at)
            if target is None:
                target = groups[at] = replace(chunk)
            else:
                target.merge(chunk)
            if at == current_at:
                group = target
            continue
        for trade in chunk:
            if not earliest <= trade.timestamp <= now:
                continue
            if current_at is None or not current_at <= trade.timestamp < current_end:
                current_at = interval.bucket(latest.at, trade.timestamp)
                if current_at is None:
                    continue
                current_end = interval.end(current_at)
                group = groups.get(current_at)
            if current_at == latest.at and (not latest.partial or trade.timestamp <= history.requested_at):
                continue
            if group is None:
                group = groups[current_at] = _TradeBucket(trade, trade, trade.price, trade.price, trade.volume)
            else:
                group.add(trade)

    overlay = []
    for at, group in sorted(groups.items())[-PAGE_SIZE:]:
        if at == latest.at:
            overlay.append(replace(latest, high=max(latest.high, group.high), low=min(latest.low, group.low),
                                   close=group.last.price, volume=None,
                                   partial=interval.end(at) > now, source="mixed"))
        else:
            volume = group.volume if coverage_floor is not None and coverage_floor < at else None
            overlay.append(PriceBar(at, group.first.price, group.high, group.low, group.last.price,
                                    volume, interval.end(at) > now, "stream"))
    return tuple(overlay)
