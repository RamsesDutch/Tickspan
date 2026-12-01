"""Validate and evaluate data-only Shadow strategies against known observations."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from itertools import pairwise
import json
from math import fsum


TIMEFRAMES = (1, 2, 3, 5, 10, 15, 30, 60, 120, 240)
OPERATORS = ("gt", "gte", "lt", "lte", "eq", "cross_above", "cross_below")
FIELDS = ("open", "high", "low", "close")
INDICATORS = ("sma", "ema", "rsi", "highest", "lowest")
MAX_WARMUP_BARS = 2_000
ScheduledGap = Callable[[datetime, datetime], bool]

RULE_GUIDANCE = (
    "Describe market-entry and optional exit rules using a base timeframe and AND/OR conditions. "
    "A tick rule's price is the current trade. A close rule's price is the close of the newest completed bar, "
    "evaluated at the next observed trade. A bar or indicator with offset 0 uses the newest completed bar "
    "on its own timeframe; offset 1 excludes that newest bar. For a close breaking an earlier bar's high, "
    "use the close or price at offset 0 against the high at offset 1. "
    "Indicator timeframes may be a multiple of the base timeframe and use full UTC-aligned bars. "
    "Entries are evaluated once per side per base bar when their conditions first match. "
    "Each side can have one entry rule and one condition-based exit rule. Every comparison in a group "
    "must match, and any matching group can qualify. Tick cross operators compare two observed trades "
    "against the same completed-bar reference. Close cross operators compare successive completed-bar values. "
    "Use close rules for crosses between two bar-derived values. EMA uses an SMA seed; RSI uses Wilder smoothing. "
    "All fills are simulated market fills at the observed bid or ask, adjusted for configured slippage. "
    "Stop, target, session, position size and daily risk belong to the separate simulator settings. "
    "Ask for clarification on any necessary mechanics outside this rule format."
)

_TEXT = {
    "gt": "is above", "gte": "is at or above", "lt": "is below", "lte": "is at or below",
    "eq": "equals", "cross_above": "crosses above", "cross_below": "crosses below",
}


def _object_schema(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def strategy_json_schema() -> dict:
    """Return the strict schema for either a manually authored or an AI-authored strategy."""
    frame = {"type": ["integer", "null"]}
    series = {"field": {"type": "string", "enum": list(FIELDS)}, "offset": {"type": "integer"},
              "timeframe_minutes": frame}
    operand = {"anyOf": [
        {"type": "number"},
        _object_schema({"kind": {"type": "string", "enum": ["price"]}}),
        _object_schema({"kind": {"type": "string", "enum": ["bar"]}, **series}),
        _object_schema({"kind": {"type": "string", "enum": list(INDICATORS)}, **series,
                        "period": {"type": "integer"}}),
    ]}
    comparison = _object_schema({"left": operand, "op": {"type": "string", "enum": list(OPERATORS)}, "right": operand})
    condition = _object_schema({"groups": {"type": "array", "items": {"type": "array", "items": comparison}}})
    rule = _object_schema({"side": {"type": "string", "enum": ["long", "short"]},
                           "when": {"type": "string", "enum": ["tick", "close"]}, "condition": condition})
    return _object_schema({"version": {"type": "integer", "enum": [1]}, "name": {"type": "string"},
                           "timeframe_minutes": {"type": "integer", "enum": list(TIMEFRAMES)},
                           "entries": {"type": "array", "items": rule}, "exits": {"type": "array", "items": rule}})


def _keys(value, required, optional=()):
    return isinstance(value, dict) and all(key in value for key in required) and value.keys() <= set(required) | set(optional)


def _bounded(value, low, high):
    return type(value) is int and low <= value <= high


@dataclass(frozen=True, slots=True)
class _Operand:
    kind: str
    field: str = "close"
    period: int = 1
    offset: int = 0
    frame: int = 0
    value: float = 0

    def json_value(self):
        if self.kind == "constant":
            return self.value
        if self.kind == "price":
            return {"kind": "price"}
        result = {"kind": self.kind, "field": self.field, "offset": self.offset, "timeframe_minutes": self.frame}
        if self.kind != "bar":
            result["period"] = self.period
        return result

    def describe(self, when):
        if self.kind == "constant":
            return str(int(self.value)) if self.value.is_integer() else str(self.value)
        if self.kind == "price":
            return "trade price" if when == "tick" else "completed close"
        offset = f", {self.offset} bars back" if self.offset else ""
        scope = f"{self.frame}m{offset}"
        if self.kind == "bar":
            return f"completed {self.field} ({scope})"
        return f"{self.kind.upper()}({self.field}, {self.period}, {scope})"

    def warmup(self, base, close_cross):
        if not self.frame:
            return 0
        ratio = self.frame // base
        amount = self.offset + self.period + int(self.kind == "rsi") + int(close_cross)
        return ratio * amount + ratio - 1


def _operand(value, base):
    if type(value) in (int, float) and -1e9 <= value <= 1e9:
        return _Operand("constant", value=float(value))
    if value == {"kind": "price"}:
        return _Operand("price")
    core = ("kind", "field", "offset")
    if not isinstance(value, dict) or value.get("kind") not in ("bar", *INDICATORS):
        raise ValueError("A rule needs a price, finite number, completed bar or supported indicator.")
    kind = value["kind"]
    required = core if kind == "bar" else (*core, "period")
    if not _keys(value, required, ("timeframe_minutes",)):
        raise ValueError("Choose a supported kind, price field, period and offset for each rule operand.")
    field, offset, frame = value["field"], value["offset"], value.get("timeframe_minutes")
    frame = base if frame is None else frame
    if field not in FIELDS or not _bounded(offset, 0, 100):
        raise ValueError("Use open, high, low or close with a completed-bar offset from 0 to 100.")
    if type(frame) is not int or frame not in TIMEFRAMES or frame % base:
        raise ValueError("An operand timeframe must be a supported multiple of the strategy timeframe.")
    period = value.get("period", 1)
    if kind != "bar" and not _bounded(period, 2 if kind == "rsi" else 1, 200):
        raise ValueError("Indicator periods must be between 1 and 200, or at least 2 for RSI.")
    return _Operand(kind, field, period, offset, frame)


@dataclass(frozen=True, slots=True)
class _Comparison:
    left: _Operand
    op: str
    right: _Operand

    def json_value(self):
        return {"left": self.left.json_value(), "op": self.op, "right": self.right.json_value()}

    def describe(self, when):
        return f"{self.left.describe(when)} {_TEXT[self.op]} {self.right.describe(when)}"


@dataclass(frozen=True, slots=True)
class _Rule:
    action: str
    side: str
    when: str
    groups: tuple[tuple[_Comparison, ...], ...]

    def json_value(self):
        return {"side": self.side, "when": self.when, "condition": {
            "groups": [[comparison.json_value() for comparison in group] for group in self.groups],
        }}

    def describe(self):
        groups = [" and ".join(comparison.describe(self.when) for comparison in group) for group in self.groups]
        criteria = groups[0] if len(groups) == 1 else " or ".join(f"({group})" for group in groups)
        clock = "on a trade" if self.when == "tick" else "after a completed bar"
        return f"{'Enter' if self.action == 'entry' else 'Exit'} {self.side} {clock} when {criteria}."


def _rules(data, action, base):
    if not isinstance(data, list) or len(data) > 2:
        raise ValueError("Choose at most one long rule and one short rule for each action.")
    parsed = []
    for item in data:
        if not _keys(item, ("side", "when", "condition")) or item["side"] not in ("long", "short") or item["when"] not in ("tick", "close"):
            raise ValueError("Each rule needs a long or short side, tick or close timing and a condition.")
        side, when, condition = item["side"], item["when"], item["condition"]
        if side in {rule.side for rule in parsed}:
            raise ValueError("Combine alternatives for the same side into one rule with multiple groups.")
        if not _keys(condition, ("groups",)) or not isinstance(condition["groups"], list) or not 1 <= len(condition["groups"]) <= 4:
            raise ValueError("Each rule needs one to four alternative condition groups.")
        groups = []
        for group in condition["groups"]:
            if not isinstance(group, list) or not 1 <= len(group) <= 6:
                raise ValueError("Each group needs one to six comparisons.")
            comparisons = []
            for part in group:
                if not _keys(part, ("left", "op", "right")) or part["op"] not in OPERATORS:
                    raise ValueError("Choose a left operand, a supported comparison and a right operand.")
                left, right = _operand(part["left"], base), _operand(part["right"], base)
                if when == "tick" and part["op"].startswith("cross_") and "price" not in (left.kind, right.kind):
                    raise ValueError("Crosses between bar-derived values must be evaluated on close.")
                comparisons.append(_Comparison(left, part["op"], right))
            groups.append(tuple(comparisons))
        parsed.append(_Rule(action, side, when, tuple(groups)))
    return tuple(parsed)


@dataclass(frozen=True, slots=True)
class CompiledStrategy:
    name: str
    timeframe_minutes: int
    rules: tuple[_Rule, ...]
    warmup_bars: int

    @property
    def definition(self) -> dict:
        return {"version": 1, "name": self.name, "timeframe_minutes": self.timeframe_minutes,
                "entries": [rule.json_value() for rule in self.rules if rule.action == "entry"],
                "exits": [rule.json_value() for rule in self.rules if rule.action == "exit"]}

    @property
    def fingerprint(self) -> str:
        return sha256(json.dumps(self.definition, separators=(",", ":"), sort_keys=True).encode()).hexdigest()[:16]

    @property
    def summary(self) -> str:
        return " ".join(rule.describe() for rule in self.rules)

    def new_evaluator(self, *, scheduled_gap: ScheduledGap | None = None) -> StrategyEvaluator:
        return StrategyEvaluator(self, scheduled_gap=scheduled_gap)


def compile_rules(raw) -> CompiledStrategy:
    """Reject unrecognized data and compile a bounded, local rule plan."""
    if not _keys(raw, ("version", "name", "timeframe_minutes", "entries"), ("exits",)):
        raise ValueError("Choose a rule definition with a name, timeframe and at least one entry rule.")
    if type(raw["version"]) is not int or raw["version"] != 1:
        raise ValueError("Use Shadow rule format version 1.")
    name, base = raw["name"], raw["timeframe_minutes"]
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or not name.isprintable():
        raise ValueError("Give the strategy a printable name of up to 80 characters.")
    if type(base) is not int or base not in TIMEFRAMES:
        raise ValueError(f"Choose a base timeframe in minutes: {', '.join(map(str, TIMEFRAMES))}.")
    entries = _rules(raw["entries"], "entry", base)
    if not entries:
        raise ValueError("Add at least one long or short entry rule.")
    exits = _rules(raw.get("exits", []), "exit", base)
    if {rule.side for rule in exits} - {rule.side for rule in entries}:
        raise ValueError("An exit rule needs an entry rule on the same side.")
    rules = (*entries, *exits)
    warmup = max((operand.warmup(base, rule.when == "close" and comparison.op.startswith("cross_"))
                  for rule in rules for group in rule.groups for comparison in group
                  for operand in (comparison.left, comparison.right)), default=0)
    # Close signals always require an observed completed bar, even if both
    # operands are numeric constants.
    warmup = max(warmup, int(any(rule.when == "close" for rule in rules)))
    if warmup > MAX_WARMUP_BARS:
        raise ValueError(f"Use shorter lookbacks or a larger base timeframe. Shadow can keep {MAX_WARMUP_BARS:,} warmup bars.")
    return CompiledStrategy(name.strip(), base, rules, warmup)


@dataclass(frozen=True, slots=True)
class _Candle:
    at: datetime
    open: float | None
    high: float | None
    low: float | None
    close: float


def _floor(at, minutes):
    return at.replace(minute=0, second=0, microsecond=0, hour=0) + timedelta(
        minutes=(at.hour * 60 + at.minute) // minutes * minutes,
    )


def _verified_history(bars, base, scheduled_gap):
    """Keep the history after the last unverified gap and identify known closures."""
    base_delta = timedelta(minutes=base)
    start = 0
    closures = []
    for index, (previous, following) in enumerate(pairwise(bars), 1):
        end = previous.at + base_delta
        if end == following.at:
            continue
        if scheduled_gap(end, following.at):
            closures.append((end, following.at))
        else:
            start = index
            closures.clear()
    return tuple(bars)[start:] if start else bars, closures


def _completed(bars, base, frame, *, close_only, closures=()):
    """Aggregate full timeframe buckets, accepting a known close from a partial range."""
    if not bars:
        return ()
    base_delta = timedelta(minutes=base)
    frame_delta = timedelta(minutes=frame)
    boundary = _floor(bars[-1].at + base_delta, frame)
    groups = {}
    for bar in bars:
        at = _floor(bar.at, frame)
        if at < boundary:
            groups.setdefault(at, []).append(bar)
    completed = []
    for at in reversed(groups):
        group = groups[at]
        end = at + frame_delta
        if end != boundary and not closures:
            break
        if len(group) != frame // base or any(bar.at != at + i * base_delta for i, bar in enumerate(group)):
            # The base history has already been checked for unverified gaps.
            # Keep earlier full buckets without turning closed minutes into candles.
            if any(close < end and reopen > at for close, reopen in closures):
                continue
            break
        if close_only:
            completed.append(_Candle(at, None, None, None, group[-1].close))
        else:
            if not all(bar.range_complete for bar in group):
                break
            completed.append(_Candle(at, group[0].open, max(bar.high for bar in group),
                                     min(bar.low for bar in group), group[-1].close))
        boundary = at
    return tuple(reversed(completed))


def _indicator(kind, values, period):
    window = values[-period:]
    if kind == "sma":
        return fsum(window) / period
    if kind == "highest":
        return max(window)
    return min(window)


class _Smoother:
    """Keep recursive indicator state when earlier completed bars rotate out."""

    def __init__(self, kind, field, period, frame):
        self.kind, self.field, self.period, self.frame = kind, field, period, frame
        self._reset()

    def _reset(self):
        self.at = self.previous = self.average = self.loss = None
        self.seed = []
        self.values = {}
        self.order = deque()

    def _next(self, price):
        if self.kind == "ema":
            if self.average is None:
                self.seed.append(price)
                if len(self.seed) == self.period:
                    self.average = fsum(self.seed) / self.period
                    self.seed.clear()
            else:
                self.average += 2 / (self.period + 1) * (price - self.average)
            return self.average

        previous, self.previous = self.previous, price
        if previous is None:
            return None
        change = price - previous
        if self.average is None:
            self.seed.append(change)
            if len(self.seed) < self.period:
                return None
            self.average = fsum(max(delta, 0) for delta in self.seed) / self.period
            self.loss = fsum(max(-delta, 0) for delta in self.seed) / self.period
            self.seed.clear()
        else:
            self.average = (self.average * (self.period - 1) + max(change, 0)) / self.period
            self.loss = (self.loss * (self.period - 1) + max(-change, 0)) / self.period
        if not self.loss:
            return 100.0 if self.average else 50.0
        return 100 - 100 / (1 + self.average / self.loss)

    def advance(self, bars):
        if self.at is None:
            start = 0
        elif self.at == bars[-1].at:
            return
        else:
            start = next((index + 1 for index in range(len(bars) - 1, -1, -1) if bars[index].at == self.at), 0)
            if not start and self.at + timedelta(minutes=self.frame) != bars[0].at:
                self._reset()
        for bar in bars[start:]:
            self.at = bar.at
            result = self._next(getattr(bar, self.field))
            if result is not None:
                self.values[bar.at] = result
                self.order.append(bar.at)
                if len(self.order) > 102:
                    del self.values[self.order.popleft()]


def _all(values):
    if False in values:
        return False
    return None if None in values else True


def _any(values):
    if True in values:
        return True
    return None if None in values else False


class StrategyEvaluator:
    """Evaluate known data at each tick with cached completed-bar values."""

    def __init__(self, strategy: CompiledStrategy, *, scheduled_gap: ScheduledGap | None = None) -> None:
        self._strategy = strategy
        self._scheduled_gap = scheduled_gap
        self._bar_key = None
        self._previous_price = None
        self._bars = {}
        self._previous_offsets = {}
        self._values = {}
        self._smoothers = {}
        self._entry_readiness = {}
        self._matched_entries = {}
        self.blocked_entries = {}
        self.ready = False
        self._bar_sources = {(operand.frame, operand.field == "close") for rule in strategy.rules
                             for group in rule.groups for item in group
                             for operand in (item.left, item.right) if operand.frame}
        self._close_source = (strategy.timeframe_minutes, True)
        if any(rule.when == "close" for rule in strategy.rules):
            self._bar_sources.add(self._close_source)

    def _refresh(self, bars):
        key = (len(bars), bars[0].at, bars[-1].at) if bars else ()
        if key == self._bar_key:
            return
        self._bar_key = key
        base = self._strategy.timeframe_minutes
        closures = ()
        if self._scheduled_gap is not None:
            bars, closures = _verified_history(bars, base, self._scheduled_gap)
        self._bars = {(frame, close_only): _completed(bars, base, frame, close_only=close_only, closures=closures)
                      for frame, close_only in self._bar_sources}
        base_end = bars[-1].at + timedelta(minutes=base) if bars else None
        self._previous_offsets = dict.fromkeys((frame for frame, _ in self._bar_sources), 0)
        for (frame, _), completed in self._bars.items():
            if completed and completed[-1].at + timedelta(minutes=frame) == base_end:
                self._previous_offsets[frame] = 1
        self._values.clear()

    def reset_tick_anchor(self) -> None:
        """Require a fresh observed price before evaluating trade-tick crossings."""
        self._previous_price = None

    def _value(self, operand, price, close, back):
        if operand.kind == "constant":
            return operand.value
        if operand.kind == "price" and not close:
            return price
        frame = self._strategy.timeframe_minutes if operand.kind == "price" else operand.frame
        shift = operand.offset + back * self._previous_offsets[frame]
        key = operand, shift
        if key not in self._values:
            bars = self._bars[frame, operand.field == "close"]
            end = len(bars) - shift
            required = operand.period + int(operand.kind == "rsi")
            value = None
            if end >= required:
                if operand.kind in ("bar", "price"):
                    value = getattr(bars[end - 1], operand.field)
                elif operand.kind in ("ema", "rsi"):
                    identity = operand.kind, operand.field, operand.period, frame
                    smoother = self._smoothers.get(identity)
                    if smoother is None:
                        smoother = self._smoothers[identity] = _Smoother(*identity)
                    smoother.advance(bars)
                    value = smoother.values.get(bars[end - 1].at)
                else:
                    value = _indicator(operand.kind, [getattr(bar, operand.field) for bar in bars[end - required:end]],
                                       operand.period)
            self._values[key] = value
        return self._values[key]

    def _compare(self, item, price, close):
        left, right = (self._value(operand, price, close, 0) for operand in (item.left, item.right))
        if left is None or right is None:
            return None
        op = item.op
        if op == "gt":
            return left > right
        if op == "gte":
            return left >= right
        if op == "lt":
            return left < right
        if op == "lte":
            return left <= right
        if op == "eq":
            return left == right
        before = self._previous_price
        old_left, old_right = (self._value(operand, before, close, int(close)) for operand in (item.left, item.right))
        if old_left is None or old_right is None:
            return None
        if op == "cross_above":
            return old_left <= old_right and left > right
        return old_left >= old_right and left < right

    def step(self, price, bars, *, closed: bool = False, reset: bool = False) -> dict:
        """Accept an observed trade and all preceding completed base bars.

        None marks missing evidence or a close-only rule that did not run on
        this tick. A caller applies session/risk and simulated fill policies.
        """
        if reset:
            self._bar_key = self._previous_price = None
            self._smoothers.clear()
            self._entry_readiness.clear()
            self.ready = False
        self._refresh(bars)
        self.blocked_entries.clear()
        self._matched_entries.clear()
        result = dict.fromkeys((("entry", "long"), ("entry", "short"), ("exit", "long"), ("exit", "short")), False)
        for rule in self._strategy.rules:
            close = rule.when == "close"
            key = rule.action, rule.side
            if close and (not closed or not self._bars[self._close_source]):
                result[key] = None
                continue
            values = [[self._compare(item, price, close) for item in group] for group in rule.groups]
            outcomes = [_all(group) for group in values]
            result[key] = _any(outcomes)
            if rule.action == "entry":
                self._entry_readiness[key] = any(None not in group for group in values)
                if result[key] is True:
                    self._matched_entries[rule.side] = rule.when, rule.groups[outcomes.index(True)]
                else:
                    for group, readings in zip(rule.groups, values):
                        crosses = [value for item, value in zip(group, readings) if item.op.startswith("cross_")]
                        if not crosses or not all(crosses):
                            continue
                        reason = "strategy_filter" if False in readings else "strategy_data_unavailable"
                        checks = {item.describe(rule.when): "Unavailable" if value is None else value
                                  for item, value in zip(group, readings)}
                        self.blocked_entries[rule.side] = reason, checks
                        break
        self.ready = any(self._entry_readiness.values())
        self._previous_price = price
        return result

    def entry_detail(self, side):
        when, group = self._matched_entries[side]
        signal = next((item for item in group if item.op.startswith("cross_")), group[0])
        return signal.describe(when)
