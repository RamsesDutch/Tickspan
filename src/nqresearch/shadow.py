"""A read-only, event-driven futures simulator with a separate local ledger."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from io import StringIO
from pathlib import Path
from queue import Empty, Full, Queue
from threading import RLock, Thread
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import csv
import json
import math
import os
import sqlite3

from .market import SHADOW_BOOK_AGE
from .platforms.topstepx import contract_symbol
from .shadow_calendar import nq_closure_at, nq_scheduled_gap
from .shadow_journal import ShadowJournal
from .shadow_rules import compile_rules


REPLAY_MAX_BYTES = 8 * 1024 * 1024
REPLAY_MAX_TICKS = 100_000
CANDLE = timedelta(minutes=5)
TRADE_AGE = timedelta(seconds=15)
LIVENESS = timedelta(seconds=45)
RULE_VERSION = "previous-5m-breakout-v1"
CUSTOM_RULE_VERSION = "custom-shadow-v1"
DEFAULT_CONFIG = {
    "contracts": 1,
    "fast_sma": 8,
    "slow_sma": 200,
    "session_start": "09:30",
    "session_end": "11:00",
    "stop_ticks": 100,
    "target_ticks": 300,
    "max_losses": 2,
    "commission": 2.50,
    "slippage_ticks": 1,
    "break_even_ticks": 100,
    "lock_trigger_ticks": 200,
    "lock_ticks": 100,
    "higher_timeframes": [],
}
CUSTOM_DEFAULT_CONFIG = {
    **DEFAULT_CONFIG, "session_start": "00:00", "session_end": "23:59", "stop_ticks": 0,
    "target_ticks": 0, "break_even_ticks": 0, "lock_trigger_ticks": 0, "lock_ticks": 0,
}
RULE_DESCRIPTION = (
    "Evaluate the first strict break of each side of the prior completed five-minute candle. "
    "The breakout trade must be beyond both completed-bar SMAs in the breakout direction. "
    "Optional higher-timeframe checks use the most recent full UTC-aligned candle's body direction. "
    "Entries use one net position, the New York session and the realized daily loss count."
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _new_york() -> ZoneInfo:
    try:
        return ZoneInfo("America/New_York")
    except ZoneInfoNotFoundError:
        raise ValueError("Install time zone data to use Shadow's New York session.") from None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _instant(value: str | datetime) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Timestamp must contain a UTC offset.")
    return value.astimezone(timezone.utc)


def _bucket(at: datetime, minutes: int = 5) -> datetime:
    origin = at.replace(hour=0, minute=0, second=0, microsecond=0)
    return origin + timedelta(minutes=(at.hour * 60 + at.minute) // minutes * minutes)


def _price_on_tick(value: float, tick_size: float) -> bool:
    if not _positive(value):
        return False
    ticks = value / tick_size
    return math.isfinite(ticks) and abs(ticks - round(ticks)) <= 1e-6


def _positive(value) -> bool:
    return type(value) in (int, float) and 0 < value < math.inf


def _parse_config(config: Mapping | None, *, custom: bool = False) -> dict:
    if config is not None and (not isinstance(config, Mapping) or config.keys() - DEFAULT_CONFIG.keys()):
        raise ValueError("Unrecognized Shadow rule settings.")
    result = {**(CUSTOM_DEFAULT_CONFIG if custom else DEFAULT_CONFIG), **(config or {})}
    minimum_exit = 0 if custom else 1
    for key, low, high in (
        ("contracts", 1, 100), ("fast_sma", 2, 499), ("slow_sma", 3, 500),
        ("stop_ticks", minimum_exit, 10000), ("target_ticks", minimum_exit, 10000), ("max_losses", 1, 100),
        ("slippage_ticks", 0, 1000), ("break_even_ticks", 0, 10000),
        ("lock_trigger_ticks", 0, 10000), ("lock_ticks", 0, 10000),
    ):
        if type(result[key]) is not int or not low <= result[key] <= high:
            raise ValueError(f"{key.replace('_', ' ')} must be a whole number between {low} and {high}.")
    if result["fast_sma"] >= result["slow_sma"]:
        raise ValueError("Fast SMA must be shorter than slow SMA.")
    if result["lock_trigger_ticks"] and result["lock_ticks"] >= result["lock_trigger_ticks"]:
        raise ValueError("Locked gain must be smaller than the trigger distance.")
    if type(result["commission"]) not in (float, int) or not 0 <= result["commission"] <= 1000:
        raise ValueError("Commission must be between 0 and 1,000 USD per side.")
    for field in ("session_start", "session_end"):
        try:
            value = time.fromisoformat(result[field])
        except (ValueError, TypeError):
            raise ValueError("Session times must be HH:MM in New York.") from None
        if value.strftime("%H:%M") != result[field]:
            raise ValueError("Session times must be HH:MM in New York.")
    if result["session_start"] >= result["session_end"]:
        raise ValueError("New York session end must follow its start on the same day.")
    frames = result["higher_timeframes"]
    if not isinstance(frames, (tuple, list)) or any(type(n) is not int or n not in (15, 30, 60, 240) for n in frames):
        raise ValueError("Higher timeframes can include 15, 30, 60 or 240 minutes.")
    result["higher_timeframes"] = sorted(set(frames))
    return result


@dataclass(slots=True)
class _Bar:
    at: datetime
    open: float
    high: float
    low: float
    close: float
    range_complete: bool = True

    def add(self, price: float) -> None:
        self.high = max(price, self.high)
        self.low = min(price, self.low)
        self.close = price


@dataclass(slots=True)
class _Position:
    entry_at: str
    side: str
    contracts: int
    entry_price: float
    stop_price: float | None
    target_price: float | None


@dataclass(frozen=True, slots=True)
class _Tick:
    at: datetime
    price: float
    bid: float | None = None
    ask: float | None = None


def _bar_seed(rows: Iterable[Mapping], minutes: int = 5, limit: int = 500) -> list[_Bar]:
    result = []
    previous = None
    for row in rows:
        if row.get("partial") is True:
            continue
        try:
            at = _instant(row["at"])
            open_, high, low, close = (row[key] for key in ("open", "high", "low", "close"))
        except (KeyError, TypeError, ValueError):
            raise ValueError("Warmup needs valid, ordered OHLC bars.") from None
        if (at != _bucket(at, minutes) or (previous is not None and previous >= at)
                or not all(map(_positive, (open_, high, low, close)))
                or not low <= min(open_, close) <= max(open_, close) <= high):
            raise ValueError("Warmup needs valid, aligned OHLC bars in time order.")
        result.append(_Bar(at, open_, high, low, close))
        previous = at
    return result[-limit:]


def _metrics() -> dict:
    return dict(entries=0, closed_trades=0, net_pnl=0.0, fees=0.0, wins=0, losses=0, breakeven=0, skipped=0)


class _Session:
    def __init__(self, mode, contract, revision, tick_size, tick_value, config, bars=(), strategy=None,
                 *, scheduled_gap=None) -> None:
        self.id = uuid4().hex
        self.observation_id = None
        self.mode = mode
        self.contract = contract
        self.instrument_symbol = self.instrument_name = None
        self.revision = revision
        self.tick_size = tick_size
        self.tick_value = tick_value
        self.config = config
        self.strategy = strategy
        self.strategy_definition = strategy.definition if strategy is not None else None
        self.strategy_fingerprint = strategy.fingerprint if strategy is not None else None
        self.rule_summary = strategy.summary if strategy is not None else RULE_DESCRIPTION
        self.scheduled_gap = scheduled_gap
        self.evaluator = strategy.new_evaluator(scheduled_gap=scheduled_gap) if strategy is not None else None
        self.base_minutes = strategy.timeframe_minutes if strategy is not None else 5
        self.candle = timedelta(minutes=self.base_minutes)
        self.status = "live" if mode == "live" else "running"
        self.status_message = f"Waiting for an observed {self.base_minutes}-minute candle."
        self.started_at = _now()
        self.ended_at = None
        self.first_at = self.last_at = self.scoring_start_at = None
        self.last_received = self.started_at
        self.market_reopens_at = None
        self.sequence = self.segment = None
        self.bars: deque[_Bar] = deque(maxlen=max(500, strategy.warmup_bars) if strategy else 500)
        self.seed = tuple(bars)
        self.bar: _Bar | None = None
        self.complete_bar = False
        self.previous_price = self.fast_sma = self.slow_sma = None
        self.frames: dict[int, int] = {}
        self.seen: set[str] = set()
        self.filtered: set[str] = set()
        self.session_start = time.fromisoformat(config["session_start"])
        self.session_end = time.fromisoformat(config["session_end"])
        self.session_zone = _new_york()
        self.day = None
        self.daily_losses = 0
        self.position: _Position | None = None
        self.entry_detail: str | None = None
        self.book_missing_since: datetime | None = None
        self.pending_exit: str | None = None
        self.decisions: list[dict] = []
        self.trades: list[dict] = []
        self.metrics = _metrics()
        self.dirty = True

    def decision(self, at, action, side, reason, price=None, checks=None) -> None:
        if action == "skip":
            self.metrics["skipped"] += 1
        self.decisions.append(dict(
            decision_id=f"D{len(self.decisions) + 1}", at=_iso(at), action=action,
            side=side, reason=reason, price=price, checks=checks or {},
        ))
        self.dirty = True

    def pause(self, reason: str, message: str) -> None:
        self.status = "paused"
        self.status_message = message
        self.ended_at = self.last_at if self.mode != "live" and self.last_at is not None else _now()
        self.decision(self.last_at or self.ended_at, "pause", self.position.side if self.position else None, reason)

    def expire_book_wait(self, received: datetime) -> bool:
        if self.book_missing_since is None or received - self.book_missing_since <= SHADOW_BOOK_AGE:
            return False
        self.pause("quote_unavailable", "No fresh bid and ask returned within five seconds. "
                   "The open simulated position is unresolved.")
        return True

    def wait_for_reopen(self, now: datetime) -> bool:
        if self.scheduled_gap is None:
            return False
        # Only excuse the silence if we started during the closure or heard a
        # verified trade close enough to its start to rule out an earlier outage.
        closure = nq_closure_at(self.last_at + LIVENESS if self.last_at is not None else self.started_at)
        if closure is None:
            return False
        close, reopen = closure
        if not close <= now <= reopen + LIVENESS or (self.last_at is not None and self.last_at >= close):
            return False
        if self.market_reopens_at != reopen:
            self.market_reopens_at = reopen
            self.dirty = True
        return True

    def _indicators(self, at: datetime) -> None:
        self.fast_sma = self.slow_sma = None
        if len(self.bars) >= self.config["slow_sma"]:
            current = list(self.bars)
            self.fast_sma = sum(bar.close for bar in current[-self.config["fast_sma"]:]) / self.config["fast_sma"]
            self.slow_sma = sum(bar.close for bar in current[-self.config["slow_sma"]:]) / self.config["slow_sma"]
        self.frames.clear()
        for frame in self.config["higher_timeframes"]:
            end = _bucket(at, frame)
            start = end - timedelta(minutes=frame)
            selected = [bar for bar in self.bars if start <= bar.at < end]
            if len(selected) == frame // 5 and all(bar.range_complete for bar in selected):
                move = selected[-1].close - selected[0].open
                self.frames[frame] = int(move > 0) - int(move < 0)

    def _follows_bar(self, previous_end, at) -> bool:
        return previous_end == at or bool(self.scheduled_gap and self.scheduled_gap(previous_end, at))

    def _next_bar(self, at, price) -> bool:
        if self.bar is None:
            # Only full historical bars preceding this observed candle may seed
            # indicators. Keep them across verified closures, and rebuild after
            # any gap during which trades could have occurred.
            for bar in self.seed:
                if bar.at >= at:
                    break
                if self.bars and not self._follows_bar(self.bars[-1].at + self.candle, bar.at):
                    self.bars.clear()
                self.bars.append(bar)
            if self.bars and not self._follows_bar(self.bars[-1].at + self.candle, at):
                self.bars.clear()
            self.seed = ()
            self.complete_bar = self.last_at == at
        elif self._follows_bar(self.bar.at + self.candle, at):
            # The observed closing trade is usable for SMA warmup even if we
            # joined this candle after its opening. Its range is not a valid
            # reference until an entirely observed candle has closed.
            self.bar.range_complete = self.complete_bar
            self.bars.append(self.bar)
            self.complete_bar = True
        else:
            if self.position:
                self.pause("feed_gap", "A strategy candle is missing. The open shadow position is unresolved.")
                return False
            self.bars.clear()
            self.previous_price = None
            self.complete_bar = self.last_at == at
        self.bar = _Bar(at, price, price, price, price)
        self.seen.clear()
        self.filtered.clear()
        if self.evaluator is None:
            self._indicators(at)
        self.dirty = True
        return True

    def _fill(self, side, tick):
        return (tick.ask if side == "long" else tick.bid) + (
            self.config["slippage_ticks"] * self.tick_size * (1 if side == "long" else -1))

    def _exit_or_trail(self, tick, in_session, new_day, rule_exit=False):
        position = self.position
        if position is None:
            return None
        scheduled = "session_end" if not in_session or new_day else "strategy_exit" if rule_exit else None
        if tick.bid is None:
            self.pending_exit = self.pending_exit or scheduled
            return None
        sign = 1 if position.side == "long" else -1
        book = tick.bid if sign == 1 else tick.ask
        favorable = (book - position.entry_price) * sign
        reason = self.pending_exit
        if reason is None:
            if position.stop_price is not None and (book - position.stop_price) * sign <= 0:
                reason = "stop_loss"
            elif position.target_price is not None and (book - position.target_price) * sign >= 0:
                reason = "take_profit"
            else:
                reason = scheduled
        if reason:
            price = self._fill("short" if sign == 1 else "long", tick)
            if price <= 0:
                return None
            gross = round((price - position.entry_price) * sign / self.tick_size * self.tick_value * position.contracts, 2)
            fees = round(self.config["commission"] * 2 * position.contracts, 2)
            net = round(gross - fees, 2)
            self.trades.append(dict(
                trade_id=f"T{len(self.trades) + 1}", entry_at=position.entry_at, exit_at=_iso(tick.at),
                side=position.side, contracts=position.contracts, entry_price=position.entry_price,
                exit_price=price, reason=reason, gross_pnl=gross, fees=fees, net_pnl=net,
            ))
            self.position = None
            self.pending_exit = None
            self.daily_losses += int(net < 0)
            self.metrics["closed_trades"] += 1
            self.metrics["net_pnl"] = round(self.metrics["net_pnl"] + net, 2)
            self.metrics["fees"] = round(self.metrics["fees"] + fees, 2)
            self.metrics["wins" if net > 0 else "losses" if net < 0 else "breakeven"] += 1
            self.decision(tick.at, "exit", position.side, reason, price)
            return reason
        gain = None
        if self.config["break_even_ticks"] and favorable >= self.config["break_even_ticks"] * self.tick_size:
            gain = 0
        lock_trigger = self.config["lock_trigger_ticks"]
        if lock_trigger and favorable >= lock_trigger * self.tick_size:
            gain = self.config["lock_ticks"]
        if gain is not None:
            stop = position.entry_price + gain * self.tick_size * sign
            if position.stop_price is None or (stop - position.stop_price) * sign > 0:
                position.stop_price = stop
                self.dirty = True
        return None

    def _consider(self, tick, side, in_session, exited) -> None:
        sign = 1 if side == "long" else -1
        warm = self.fast_sma is not None and self.complete_bar
        checks = {
            "session": in_session,
            "warmup": warm,
            "moving_averages": warm and (tick.price - self.fast_sma) * sign > 0 and (tick.price - self.slow_sma) * sign > 0,
            "higher_timeframes": all(self.frames.get(frame) == sign for frame in self.config["higher_timeframes"]),
            "flat": self.position is None and not exited,
            "daily_risk": self.daily_losses < self.config["max_losses"],
            "quote": tick.bid is not None,
        }
        for check, reason in (
            ("session", "outside_session"), ("warmup", "warming_up"), ("moving_averages", "moving_average"),
            ("higher_timeframes", "higher_timeframe"), ("flat", "position_open"), ("daily_risk", "daily_loss_limit"),
            ("quote", "quote_unavailable"),
        ):
            if not checks[check]:
                self.decision(tick.at, "skip", side, reason, tick.price, checks)
                return
        self._enter(tick, side, checks, "breakout")

    def _enter(self, tick, side, checks, reason):
        sign = 1 if side == "long" else -1
        price = self._fill(side, tick)
        stop_ticks, target_ticks = self.config["stop_ticks"], self.config["target_ticks"]
        stop = price - sign * stop_ticks * self.tick_size if stop_ticks else None
        target = price + sign * target_ticks * self.tick_size if target_ticks else None
        if any(value is not None and value <= 0 for value in (price, stop, target)):
            checks["quote"] = False
            self.decision(tick.at, "skip", side, "quote_unavailable", tick.price, checks)
            return
        self.position = _Position(_iso(tick.at), side, self.config["contracts"], price, stop, target)
        self.entry_detail = self.evaluator.entry_detail(side) if self.evaluator is not None else None
        self.metrics["entries"] += 1
        self.decision(tick.at, "enter", side, reason, price, checks)

    def _custom_step(self, tick, in_session, new_day, *, closed, reset):
        matches = self.evaluator.step(tick.price, self.bars, closed=closed, reset=reset)
        if self.evaluator.ready and self.scoring_start_at is None:
            self.scoring_start_at = tick.at
        exit_signal = self.position is not None and matches.get(("exit", self.position.side)) is True
        exited = self._exit_or_trail(tick, in_session, new_day, rule_exit=exit_signal)
        for side, (reason, checks) in self.evaluator.blocked_entries.items():
            if side not in self.seen and side not in self.filtered:
                self.filtered.add(side)
                self.decision(tick.at, "skip", side, reason, tick.price, checks)
        sides = [side for side in ("long", "short") if matches.get(("entry", side)) is True]
        conflict = len(sides) > 1
        for side in sides:
            if side in self.seen:
                continue
            self.seen.add(side)
            checks = {
                "strategy_condition": True, "single_direction": not conflict, "session": in_session,
                "flat": self.position is None and not exited,
                "daily_risk": self.daily_losses < self.config["max_losses"], "quote": tick.bid is not None,
            }
            for check, reason in (
                ("single_direction", "conflicting_signals"), ("session", "outside_session"),
                ("flat", "position_open"), ("daily_risk", "daily_loss_limit"), ("quote", "quote_unavailable"),
            ):
                if not checks[check]:
                    self.decision(tick.at, "skip", side, reason, tick.price, checks)
                    break
            else:
                self._enter(tick, side, checks, "strategy_entry")
        if self.evaluator.ready:
            self.status_message = "Watching the selected strategy on verified observations."
        else:
            self.status_message = (f"Waiting for required rule data. Stored history: {len(self.bars)} closed "
                                   f"{self.base_minutes}-minute candles.")

    def process(self, tick: _Tick, *, received: datetime | None = None) -> None:
        if self.last_at is not None and tick.at < self.last_at:
            self.pause("timestamp_disorder", "Exchange timestamps moved backwards. Start a fresh shadow session.")
            return
        if self.first_at is None:
            self.first_at = tick.at
            if self.mode != "live":
                self.started_at = tick.at
        self.last_at = tick.at
        if received is not None:
            if self.expire_book_wait(received):
                return
            if tick.bid is not None:
                self.book_missing_since = None
            elif self.position is not None and self.book_missing_since is None:
                self.book_missing_since = received
        at = _bucket(tick.at, self.base_minutes)
        reopen = self.market_reopens_at
        resuming = reopen is not None and tick.at >= reopen
        if reopen is not None:
            self.market_reopens_at = None
            self.dirty = True
        new_bar = self.bar is None or self.bar.at != at
        consecutive = self.bar is not None and at == self.bar.at + self.candle
        known_gap = (self.bar is not None and new_bar and not consecutive and self.scheduled_gap is not None
                     and self.scheduled_gap(self.bar.at + self.candle, at))
        closed = consecutive and self.complete_bar and not resuming
        if new_bar:
            if not self._next_bar(at, tick.price):
                return
            if resuming and at == reopen:
                self.complete_bar = True
        else:
            self.bar.add(tick.price)
        if resuming or known_gap:
            self.previous_price = None
            if self.evaluator is not None:
                self.evaluator.reset_tick_anchor()
        local = tick.at.astimezone(self.session_zone)
        session_day = local.weekday() < 5 or (self.scheduled_gap is not None and local.weekday() == 6
                                             and local.time() >= time(18))
        in_session = session_day and self.session_start <= local.time() < self.session_end
        new_day = local.date() != self.day
        if new_day:
            self.day = local.date()
            self.daily_losses = 0
        if self.evaluator is not None:
            self._custom_step(tick, in_session, new_day, closed=closed,
                              reset=new_bar and not consecutive and not known_gap)
            return
        has_reference = bool(self.bars and self.bars[-1].range_complete
                             and self._follows_bar(self.bars[-1].at + self.candle, at))
        if self.fast_sma is not None and self.complete_bar and has_reference and self.scoring_start_at is None:
            self.scoring_start_at = tick.at
        exited = self._exit_or_trail(tick, in_session, new_day)
        if has_reference and self.previous_price is not None:
            reference = self.bars[-1]
            for side, crossed in (
                ("long", self.previous_price <= reference.high < tick.price),
                ("short", self.previous_price >= reference.low > tick.price),
            ):
                if crossed and side not in self.seen:
                    self.seen.add(side)
                    self._consider(tick, side, in_session, exited)
        self.previous_price = tick.price
        if self.fast_sma is None:
            self.status_message = f"Warming up completed five-minute bars ({len(self.bars)}/{self.config['slow_sma']})."
        elif not self.complete_bar or not has_reference:
            self.status_message = "Waiting for a fully observed reference candle."
        else:
            self.status_message = "Watching the rule set on verified ticks."

    def finish(self, message=None) -> None:
        self.status = {"demo": "demo", "replay": "replay"}.get(self.mode, "stopped")
        self.ended_at = self.last_at if self.mode != "live" else _now()
        self.status_message = message or (
            "Session ended with an unresolved shadow position." if self.position
            else "Session ended. Recorded fills are simulations."
        )
        self.dirty = True

    def payload(self) -> dict:
        book_waiting = self.status == "live" and self.book_missing_since is not None
        return dict(
            session_id=self.id, observation_id=self.observation_id, contract=self.contract, mode=self.mode, status=self.status,
            instrument_symbol=self.instrument_symbol, instrument_name=self.instrument_name,
            status_message=("Waiting for a fresh bid and ask to evaluate the open simulated position."
                            if book_waiting else self.status_message), book_waiting=book_waiting, config=self.config,
            market_reopens_at=_iso(self.market_reopens_at) if self.status == "live" else None,
            rule_version=CUSTOM_RULE_VERSION if self.strategy else RULE_VERSION,
            rules=self.rule_summary,
            strategy=self.strategy_definition,
            strategy_name=self.strategy.name if self.strategy else "Five-minute breakout sample",
            strategy_fingerprint=self.strategy_fingerprint,
            timeframe_minutes=self.base_minutes, tick_size=self.tick_size, tick_value=self.tick_value,
            started_at=_iso(self.started_at), ended_at=_iso(self.ended_at), first_at=_iso(self.first_at),
            last_at=_iso(self.last_at), scoring_start_at=_iso(self.scoring_start_at), bars_ready=len(self.bars),
            risk_day=self.day.isoformat() if self.day is not None else None, daily_losses=self.daily_losses,
            open_position=asdict(self.position) if self.position else None,
            recommendation=self.decisions[-1] if self.decisions else None, trades=self.trades,
            decisions=self.decisions, metrics=self.metrics,
        )


class ShadowEngine:
    """The only live input is a bounded mailbox of read-only market observations."""

    def __init__(self, path: Path | None = None) -> None:
        if path is not None:
            path = Path(path).resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
        self._ownership_path = path.with_suffix(path.suffix + ".observation.lock") if path is not None else None
        self._ownership = None
        self._db = sqlite3.connect(str(path) if path is not None else ":memory:", check_same_thread=False)
        self._lock = RLock()
        self._db.execute("CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, created TEXT, snapshot TEXT, summary TEXT)")
        self._db.execute("CREATE INDEX IF NOT EXISTS sessions_created ON sessions(created DESC)")
        self._db.execute("CREATE TABLE IF NOT EXISTS observation_intent (id INTEGER PRIMARY KEY CHECK (id = 1), info TEXT NOT NULL)")
        self._db.commit()
        self._intent = self._read_intent()
        self._journal = ShadowJournal(self._db, self._lock)
        self._session: _Session | None = None
        self._active_id: str | None = None
        self._overflow_id: str | None = None
        self._queue: Queue = Queue(maxsize=8192)
        self._worker: Thread | None = None
        self._closed = False

    def _read_intent(self):
        row = self._db.execute("SELECT info FROM observation_intent WHERE id = 1").fetchone()
        return json.loads(row[0]) if row else None

    @contextmanager
    def _own_observation(self):
        if self._ownership is not None or self._ownership_path is None:
            yield
            return
        ownership = self._ownership_path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                ownership.seek(0)
                msvcrt.locking(ownership.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(ownership.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            ownership.close()
            raise ValueError("Another Tickspan process is using this Shadow observation ledger.") from None
        self._ownership = ownership
        try:
            self._intent = self._read_intent()
            yield
        except BaseException:
            self._release_observation()
            raise

    def _release_observation(self):
        if self._ownership is not None:
            self._ownership.close()
            self._ownership = None

    def _save_payload(self, payload, *, continuous=None):
        summary = {key: payload[key] for key in (
            "session_id", "contract", "mode", "status", "started_at", "ended_at", "metrics", "strategy_name",
            "last_at", "strategy_fingerprint",
        )}
        summary["review_ready"] = bool(payload["decisions"] or payload["trades"])
        with self._db:
            self._db.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                "snapshot=excluded.snapshot, summary=excluded.summary",
                (payload["session_id"], _iso(_now()), json.dumps(payload, allow_nan=False),
                 json.dumps(summary, allow_nan=False)),
            )
            self._journal.save(payload)
            intent = self._intent
            if continuous is True:
                intent = {key: payload[key] for key in (
                    "observation_id", "session_id", "contract", "tick_size", "tick_value", "timeframe_minutes",
                    "strategy", "config",
                )}
                self._db.execute("INSERT OR REPLACE INTO observation_intent VALUES (1, ?)",
                                 (json.dumps(intent, allow_nan=False),))
            elif continuous is False and intent is not None:
                self._db.execute("DELETE FROM observation_intent WHERE id = 1")
                intent = None
        self._journal.committed(payload)
        self._intent = intent

    def _save(self, session, *, continuous=None):
        self._save_payload(session.payload(), continuous=continuous)
        session.dirty = False

    def journal_overview(self, **scope):
        return self._journal.overview(**scope)

    def _read(self, session_id):
        if session_id is not None:
            row = self._db.execute("SELECT snapshot FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if row is None:
                raise ValueError("Shadow session not found.")
        else:
            row = self._db.execute("SELECT snapshot FROM sessions ORDER BY created DESC LIMIT 1").fetchone()
        if row is None:
            return dict(status="idle", status_message="Start a shadow session or run the local demo.", mode=None,
                        session_id=None, config=_parse_config(None), rules=RULE_DESCRIPTION, rule_version=RULE_VERSION,
                        strategy=None, strategy_name=None, strategy_fingerprint=None, timeframe_minutes=None,
                        bars_ready=0, metrics=_metrics(), decisions=[], trades=[], recommendation=None, open_position=None)
        payload = json.loads(row[0])
        if payload["status"] == "live":
            payload.update(status="stopped", status_message="Dashboard restarted. This session did not resume.",
                           market_reopens_at=None)
        return payload

    def snapshot(self, session_id=None) -> dict:
        with self._lock:
            if self._session and session_id in (None, self._session.id):
                result = self._session.payload()
            else:
                result = self._read(session_id)
            summaries = []
            for payload, in self._db.execute("SELECT summary FROM sessions ORDER BY created DESC LIMIT 20"):
                session = json.loads(payload)
                if session["status"] == "live" and session["session_id"] != self._active_id:
                    session["status"] = "stopped"
                summaries.append(session)
            result = {**result, "history": summaries, "decisions": result["decisions"][-300:],
                      "trades": result["trades"][-1000:]}
            recommendation = result.get("recommendation")
            result["recommendation_fresh"] = bool(
                result["status"] == "live" and not result.get("book_waiting") and not result.get("market_reopens_at")
                and recommendation
                and timedelta(seconds=-2) <= _now() - _instant(recommendation["at"]) <= TRADE_AGE
            )
            # Return detached snapshots so an ongoing event cannot change a
            # report between serialization and acknowledgement.
            return json.loads(json.dumps(result, allow_nan=False))

    @staticmethod
    def _instrument(contract, tick_size, tick_value):
        if (not isinstance(contract, str) or not contract.strip() or len(contract) > 100
                or not all(isinstance(value, (int, float)) and _positive(value) for value in (tick_size, tick_value))
                or not 1e-7 <= tick_size <= 1000 or tick_value > 10000):
            raise ValueError("Shadow mode requires a contract with verified tick size and USD tick value.")

    @classmethod
    def accepts_source(cls, source) -> bool:
        if source is None or contract_symbol(source.contract) is None:
            return False
        try:
            cls._instrument(source.contract, source.tick_size, source.tick_value)
        except ValueError:
            return False
        return True

    def _available(self):
        if self._closed:
            raise ValueError("Shadow engine is closed.")
        if self._active_id is not None:
            raise ValueError("Stop the live shadow session first.")

    def market_setup(self, contract, revision):
        with self._lock:
            session = self._session
            if (session is None or session.id != self._active_id or session.strategy is None
                    or (session.contract, session.revision) != (contract, revision)
                    or session.position is None or session.book_missing_since is not None
                    or session.market_reopens_at is not None):
                return None
            position = session.position
            if not timedelta(seconds=-2) <= _now() - _instant(position.entry_at) <= TRADE_AGE:
                return None
            entry = next(rule for rule in session.strategy.rules if rule.action == "entry" and rule.side == position.side)
            return {"strategy": session.strategy.name, "side": position.side, "at": position.entry_at,
                    "trigger": entry.when, "detail": session.entry_detail, "entry": position.entry_price,
                    "stop": position.stop_price, "target": position.target_price}

    def market_review_candidate(self, contract):
        """Find today's newest live observation with evidence for this contract."""
        zone = _new_york()
        today = _now().astimezone(zone).date()

        def is_today(value):
            return value is not None and _instant(value).astimezone(zone).date() == today

        with self._lock:
            session = self._session
            matching = session is not None and session.mode == "live" and session.contract == contract
            if matching and is_today(session.last_at) and (session.decisions or session.trades):
                return session.id
            strategy = session.strategy_fingerprint if matching else None
            for raw, in self._db.execute("SELECT summary FROM sessions ORDER BY created DESC LIMIT 20"):
                row = json.loads(raw)
                if (row["mode"] != "live" or row["contract"] != contract or
                        (session is not None and row["session_id"] == session.id)):
                    continue
                if "review_ready" not in row:
                    at = row.get("ended_at") or row["started_at"]
                    if not is_today(at):
                        continue
                    row = self._read(row["session_id"])
                    row["review_ready"] = bool(row["decisions"] or row["trades"])
                if row["review_ready"] and is_today(row.get("last_at")) and (
                        strategy is None or row.get("strategy_fingerprint") == strategy):
                    return row["session_id"]
        return None

    def observation_intent(self) -> dict | None:
        with self._lock:
            return json.loads(json.dumps(self._intent)) if self._intent is not None else None

    def observation_status(self) -> dict:
        with self._lock:
            session = self._session
            if session is None or session.mode != "live":
                return {"active": False, "received": False}
            active = session.id == self._active_id
            return {"active": active, "received": session.first_at is not None,
                    "session_id": session.id, "revision": session.revision, "contract": session.contract,
                    "pause_reason": session.decisions[-1]["reason"] if session.status == "paused" else None,
                    "message": session.status_message, "market_reopens_at": _iso(session.market_reopens_at),
                    "book_waiting": active and session.book_missing_since is not None}

    def start_live(self, source, config=None, *, bars=(), strategy=None, continuous=False) -> dict:
        with self._lock, self._own_observation() if continuous else nullcontext():
            self._available()
            if self._intent is not None:
                raise ValueError("Stop continuous Shadow observation before starting another session.")
            return self._start_live(source, config, bars, strategy, continuous=continuous)

    def _start_live(self, source, config, bars, strategy, *, continuous, prior=None, observation_id=None) -> dict:
        if not self.accepts_source(source):
            raise ValueError("Connect to a verified TopstepX futures contract first.")
        strategy = compile_rules(strategy) if strategy is not None else None
        settings = _parse_config(config, custom=strategy is not None)
        seed = (_bar_seed(bars, strategy.timeframe_minutes, max(500, strategy.warmup_bars))
                if strategy is not None else _bar_seed(bars))
        scheduled_gap = nq_scheduled_gap if contract_symbol(source.contract) == "F.US.ENQ" else None
        session = _Session("live", source.contract, source.revision, source.tick_size, source.tick_value, settings,
                           seed, strategy, scheduled_gap=scheduled_gap)
        session.instrument_symbol = source.symbol
        session.instrument_name = source.instrument_name
        if continuous:
            session.observation_id = observation_id or session.id
        if prior is not None and prior.get("risk_day"):
            session.day = date.fromisoformat(prior["risk_day"])
            session.daily_losses = prior["daily_losses"]
        self._save(session, continuous=True if continuous else None)
        self._session = session
        self._active_id = session.id
        if self._worker is None:
            self._worker = Thread(target=self._work, name="shadow-ledger", daemon=True)
            self._worker.start()
        return self.snapshot()

    def resume_live(self, source, *, bars=()) -> dict:
        """Start a fresh session on the selected instrument with the approved rules."""
        with self._lock, self._own_observation():
            self._available()
            intent = self._intent
            if intent is None:
                raise ValueError("Continuous Shadow observation is off.")
            prior = self._read(intent["session_id"])
            return self._start_live(source, intent["config"], bars, intent["strategy"], continuous=True, prior=prior,
                                    observation_id=intent["observation_id"])

    def pause_live(self, reason: str, message: str) -> None:
        with self._lock:
            session = self._session
            if session is not None and session.id == self._active_id:
                session.pause(reason, message)
                self._active_id = None
                self._save(session)

    def observe(self, event) -> None:
        session_id = self._active_id
        if session_id is None:
            return
        try:
            self._queue.put_nowait((session_id, event))
        except Full:
            self._overflow_id = session_id

    def observing(self) -> bool:
        """A nonblocking liveness check for the market subscription lease."""
        return self._active_id is not None

    def _receive(self, session, event):
        if (event.contract, event.revision) != (session.contract, session.revision):
            session.pause("route_changed", "The verified TopstepX route changed.")
            return
        if event.gap or (
            session.sequence is not None and (event.sequence != session.sequence + 1 or event.segment != session.segment)
        ):
            session.pause("feed_gap", "The live trade stream was interrupted.")
            return
        session.sequence, session.segment = event.sequence, event.segment
        trade = event.trade
        received = _instant(event.received)
        session.last_received = received
        if trade is None or trade.contract_id != session.contract:
            session.pause("invalid_tick", "The feed did not provide a verified trade.")
            return
        at = _instant(trade.timestamp)
        if not timedelta(seconds=-2) <= received - at <= TRADE_AGE:
            session.pause("stale_trade", "A trade arrived outside the verified live window.")
            return
        if not _price_on_tick(trade.price, session.tick_size) or trade.price > 1e9:
            session.pause("invalid_tick", "A trade price was invalid for the selected contract.")
            return
        bid = ask = None
        quote = event.quote
        if quote and quote.contract_id == session.contract and event.quote_received is not None:
            quote_received = _instant(event.quote_received)
            provider_at = at if quote.timestamp is None else _instant(quote.timestamp)
            if (timedelta(0) <= received - quote_received <= SHADOW_BOOK_AGE
                    and timedelta(0) <= at - provider_at <= SHADOW_BOOK_AGE
                    and _price_on_tick(quote.bid, session.tick_size) and _price_on_tick(quote.ask, session.tick_size)
                    and quote.bid <= quote.ask <= 1e9):
                bid, ask = quote.bid, quote.ask
        session.process(_Tick(at, trade.price, bid, ask), received=received)

    def _work(self) -> None:
        while True:
            try:
                received = self._queue.get(timeout=.5)
            except Empty:
                received = None
            with self._lock:
                if self._closed:
                    return
                session = self._session
                if session is None or session.id != self._active_id:
                    continue
                if self._overflow_id == session.id:
                    session.pause("queue_overflow", "The observation queue fell behind. This session has been paused.")
                elif received is None:
                    now = _now()
                    if (not session.expire_book_wait(now) and now - session.last_received > LIVENESS
                            and not session.wait_for_reopen(now)):
                        session.pause("feed_gap", "No trade arrived within the live observation window.")
                elif received is not None and received[0] == session.id:
                    try:
                        self._receive(session, received[1])
                    except (ValueError, TypeError, OverflowError):
                        session.pause("invalid_tick", "The live feed contained an invalid observation.")
                if session.status != "live":
                    self._active_id = None
                try:
                    if session.dirty:
                        self._save(session)
                except sqlite3.Error:
                    session.pause("persist_failed", "Could not persist the shadow ledger. Live evaluation has stopped.")
                    self._active_id = None

    def stop(self, session_id=None, *, observation_id=None) -> dict:
        with self._lock:
            ownership = self._own_observation() if self._intent is not None or observation_id is not None else nullcontext()
            with ownership:
                return self._stop(session_id, observation_id)

    def _stop(self, session_id, observation_id):
        session = self._session
        target = self._intent["session_id"] if self._intent is not None else None
        if target is not None and (session is None or session.id != target):
            session = None
        current = session.payload() if session is not None else self._read(target)
        matches = observation_id == current.get("observation_id") if observation_id is not None else (
            session_id is None or session_id == current["session_id"])
        if not matches:
            raise ValueError("The current Shadow session changed. Refresh Shadow and try again.")
        if current["mode"] == "live" and current["status"] in {"live", "paused"}:
            ended_at = _instant(current["ended_at"]) if current["ended_at"] else _now()
            message = ("Session ended with an unresolved shadow position." if current["open_position"]
                       else "Session ended. Recorded fills are simulations.")
            stopped = {**current, "status": "stopped", "ended_at": _iso(ended_at),
                       "status_message": message, "book_waiting": False, "market_reopens_at": None}
            self._save_payload(stopped, continuous=False)
            if session is not None:
                session.status = "stopped"
                session.ended_at = ended_at
                session.status_message = message
                session.dirty = False
            self._active_id = None
        elif self._intent is not None:
            with self._db:
                self._db.execute("DELETE FROM observation_intent WHERE id = 1")
            self._intent = None
        self._release_observation()
        return self.snapshot()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                if self._active_id and self._session:
                    self._session.finish()
                    self._active_id = None
                    self._save(self._session)
            finally:
                try:
                    self._db.close()
                finally:
                    self._release_observation()
        if self._worker is not None:
            self._worker.join(timeout=1.0)

    def _simulate(self, mode, config, contract, tick_size, tick_value, ticks, seed=(), *, strategy=None):
        self._instrument(contract, tick_size, tick_value)
        strategy = compile_rules(strategy) if strategy is not None else None
        settings = _parse_config(config, custom=strategy is not None)
        with self._lock:
            self._available()
            if self._intent is not None:
                raise ValueError("Stop continuous Shadow observation before starting a sample or replay.")
            session = _Session(mode, contract, None, tick_size, tick_value, settings, seed, strategy)
            for tick in ticks:
                session.process(tick)
                if session.status == "paused":
                    break
            if session.status == "running":
                session.finish()
            self._save(session)
            self._session = session
            return self.snapshot()

    def run_demo(self, config=None) -> dict:
        # A synthetic, auditable series with a known first-crossing path. The
        # seed gives the usual 200-period rule enough completed candles.
        settings = _parse_config(config)
        start = datetime(2026, 11, 24, tzinfo=_new_york(), hour=9, minute=30).astimezone(timezone.utc)
        count = settings["slow_sma"]
        seed = tuple(_Bar(start - (count - i) * CANDLE,
                          19_900 + i * .25, 19_901 + i * .25, 19_899 + i * .25, 19_900 + i * .25)
                     for i in range(count))
        last = seed[-1].close
        ticks = [
            _Tick(start + timedelta(seconds=offset), price, price - .25, price + .25)
            for offset, price in (
                (0, last), (1, last + 1.50),
                (2, last + 2.25 + settings["target_ticks"] * .25), (300, last + 1.5),
                (301, last + 3 + settings["target_ticks"] * .25), (302, last + 3),
                (303, last + 1 - settings["stop_ticks"] * .25),
            )
        ]
        return self._simulate("demo", settings, "NQ synthetic demo", .25, 5., ticks, seed)

    def run_replay(self, content: str, config=None, *, contract="NQ replay", tick_size=.25, tick_value=5.,
                   strategy=None) -> dict:
        self._instrument(contract, tick_size, tick_value)
        if not isinstance(content, str) or not content.strip() or len(content.encode("utf-8")) > REPLAY_MAX_BYTES:
            raise ValueError("Choose a nonempty replay file no larger than 8 MiB.")
        clean = content.lstrip("\ufeff")
        if clean.lstrip().startswith("{"):
            def json_rows():
                for line in StringIO(clean):
                    if line.strip():
                        yield json.loads(line)
            rows = json_rows()
        else:
            rows = csv.DictReader(StringIO(clean, newline=""))
        def ticks():
            count = 0
            try:
                for count, row in enumerate(rows, 1):
                    if count > REPLAY_MAX_TICKS:
                        raise ValueError(f"Replay supports at most {REPLAY_MAX_TICKS:,} ticks.")
                    try:
                        at = _instant(row["timestamp"])
                        if any(isinstance(row[key], bool) for key in ("price", "bid", "ask")):
                            raise ValueError
                        price, bid, ask = (float(row[key]) for key in ("price", "bid", "ask"))
                        if bid > ask or not all(_price_on_tick(value, tick_size) and value <= 1e9 for value in (price, bid, ask)):
                            raise ValueError
                    except (KeyError, TypeError, ValueError, OverflowError):
                        raise ValueError(f"Replay row {count} needs timestamp, price, bid and ask at valid ticks.") from None
                    yield _Tick(at, price, bid, ask)
            except (csv.Error, json.JSONDecodeError):
                raise ValueError(f"Could not parse replay row {count + 1}.") from None
            if count == 0:
                raise ValueError("The replay file contains no ticks.")
        return self._simulate("replay", config, contract, tick_size, tick_value, ticks(), strategy=strategy)
