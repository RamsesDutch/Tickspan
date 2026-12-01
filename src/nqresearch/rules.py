"""Compile bounded JSON rule documents to causal daily strategy signals."""

from collections.abc import Callable, Sequence
from math import fsum, isfinite
from operator import eq, ge, gt, le, lt
import re

from .models import Bar, Settings
from .strategy import CloseSignal, Strategy, linked_features, rolling_extreme


_ID = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", re.ASCII)
_INCLUSIVE = frozenset(("highest_inclusive", "lowest_inclusive"))
_CURRENT_WINDOWS = _INCLUSIVE | {"sma", "ema"}
_INDICATORS = _CURRENT_WINDOWS | {"ema_pine", "roc", "roc_percent", "highest", "lowest"}
_COMPARISONS = {"gt": gt, "gte": ge, "lt": lt, "lte": le, "eq": eq}
_CROSSES = {"cross_above": (le, gt), "cross_below": (ge, lt)}
_MAX_DEPTH, _MAX_NODES, _MAX_INDICATORS = 12, 128, 32

Indicator = tuple[str, int]
Series = dict[Indicator, list[float]]
Operand = Callable[[Series, int], float]
Rule = Callable[[Series, int], bool]


def _sma(closes: list[float], window: int) -> list[float]:
    total = 0.0
    result = [0.0] * min(len(closes), window - 1)
    for index in range(window - 1, len(closes)):
        # Rebase each window to keep rounding drift from accumulating over the series.
        if (index + 1) % window == 0:
            total = fsum(closes[index - window + 1 : index + 1])
        else:
            total += closes[index] - closes[index - window]
        result.append(total / window)
    return result


def _ema(closes: list[float], window: int) -> list[float]:
    result = [0.0] * min(len(closes), window - 1)
    if len(closes) < window:
        return result
    value = fsum(closes[:window]) / window
    result.append(value)
    smoothing = 2 / (window + 1)
    for close in closes[window:]:
        value += smoothing * (close - value)
        result.append(value)
    return result


def _pine_ema(closes: list[float], window: int) -> list[float]:
    if not closes:
        return []
    result = [closes[0]]
    smoothing = 2 / (window + 1)
    for close in closes[1:]:
        result.append(smoothing * close + (1 - smoothing) * result[-1])
    return result


def _series(indicator: Indicator, closes: list[float]) -> list[float]:
    name, window = indicator
    if name == "close" or (window == 1 and name in {"sma", "ema", "ema_pine"}):
        return closes
    if name == "sma":
        return _sma(closes, window)
    if name == "ema":
        return _ema(closes, window)
    if name == "ema_pine":
        return _pine_ema(closes, window)
    if name == "roc":
        return [0.0] * min(len(closes), window) + [
            closes[index] / closes[index - window] - 1 for index in range(window, len(closes))
        ]
    if name == "roc_percent":
        return [0.0] * min(len(closes), window) + [
            100 * (closes[index] - closes[index - window]) / closes[index - window]
            for index in range(window, len(closes))
        ]
    return rolling_extreme(closes, window, highest=name.startswith("highest"), inclusive=name in _INCLUSIVE)


class _Compiler:
    def __init__(self) -> None:
        self.nodes = 0
        self.indicators: set[Indicator] = set()

    def _node(self, path: str) -> None:
        self.nodes += 1
        if self.nodes > _MAX_NODES:
            raise ValueError(f"{path}: use no more than {_MAX_NODES} rule nodes and operands")

    def _operand(self, value: object, path: str) -> tuple[Operand, int]:
        self._node(path)
        if type(value) in {int, float}:
            try:
                constant = float(value)
            except OverflowError:
                constant = float("inf")
            if not isfinite(constant):
                raise ValueError(f"{path}: a comparison constant must be finite")
            return (lambda _series, _index: constant), 0

        if not isinstance(value, dict):
            raise ValueError(f"{path}: use a finite number or an indicator object")
        name = value.get("indicator")
        if not isinstance(name, str) or (name != "close" and name not in _INDICATORS):
            accepted = ", ".join(sorted(_INDICATORS | {"close"}))
            raise ValueError(f"{path}: supported indicators are {accepted}")
        if name == "close":
            if set(value) != {"indicator"}:
                raise ValueError(f"{path}: close accepts no window or extra fields")
            window, ready = 0, 0
        else:
            window = value.get("window")
            if set(value) != {"indicator", "window"} or type(window) is not int or not 1 <= window <= 1000:
                raise ValueError(f"{path}: {name} needs only an integer window between 1 and 1000")
            if name == "ema_pine":
                ready = 0
            else:
                ready = window - 1 if name in _CURRENT_WINDOWS else window
        indicator = name, window
        self.indicators.add(indicator)
        if len(self.indicators) > _MAX_INDICATORS:
            raise ValueError(f"{path}: use no more than {_MAX_INDICATORS} distinct indicators")
        return (lambda values, index: values[indicator][index]), ready

    def condition(self, value: object, path: str, depth: int = 1) -> tuple[Rule, int]:
        self._node(path)
        if depth > _MAX_DEPTH:
            raise ValueError(f"{path}: nested conditions are limited to {_MAX_DEPTH} levels")
        if type(value) is bool:
            return (lambda _values, _index: value), 0
        if not isinstance(value, dict):
            raise ValueError(f"{path}: a condition must be a JSON object or boolean")
        keys = set(value)
        if keys in ({"all"}, {"any"}):
            operation = next(iter(keys))
            children = value[operation]
            if not isinstance(children, list) or not children:
                raise ValueError(f"{path}.{operation}: use a nonempty array of conditions")
            conditions = [self.condition(item, f"{path}.{operation}[{index}]", depth + 1)
                          for index, item in enumerate(children)]
            rules, warmups = zip(*conditions)
            combine = all if operation == "all" else any
            return (lambda values, index: combine(rule(values, index) for rule in rules)), max(warmups)
        if keys == {"not"}:
            rule, ready = self.condition(value["not"], f"{path}.not", depth + 1)
            return (lambda values, index: not rule(values, index)), ready
        if keys != {"op", "left", "right"}:
            raise ValueError(f"{path}: use all, any, not, or a comparison with op, left, and right")

        operation = value["op"]
        if not isinstance(operation, str) or (operation not in _COMPARISONS and operation not in _CROSSES):
            raise ValueError(f"{path}.op: use gt, gte, lt, lte, eq, cross_above, or cross_below")
        left, left_ready = self._operand(value["left"], f"{path}.left")
        right, right_ready = self._operand(value["right"], f"{path}.right")
        ready = max(left_ready, right_ready)
        if operation in _CROSSES:
            previous, current = _CROSSES[operation]
            return (lambda values, index: previous(left(values, index - 1), right(values, index - 1))
                    and current(left(values, index), right(values, index))), ready + 1
        compare = _COMPARISONS[operation]
        return (lambda values, index: compare(left(values, index), right(values, index))), ready


def _ready_rule(compiler: _Compiler, document: dict, name: str) -> tuple[Rule, int]:
    if name not in document:
        return (lambda _values, _index: False), 0
    rule, ready = compiler.condition(document[name], name)
    return (lambda values, index: index >= ready and rule(values, index)), ready


def load_strategy(document: object) -> Strategy:
    """Compile a version-1 rule document into a causal daily strategy.

    Target mode derives exposure directly from the current conditions. Hold
    mode carries it between entries and matching exits. A fresh simulation
    reconstructs the held state from its available history.
    """
    required = {"version", "id", "label", "long"}
    exits = {"exit_long", "exit_short"}
    optional = {"short", "fixed_contracts", "position_mode"} | exits
    if not isinstance(document, dict) or not required <= set(document) <= required | optional:
        raise ValueError("Strategy object requires version, id, label, and long. Check extra fields against the rule schema.")
    if type(document["version"]) is not int or document["version"] != 1:
        raise ValueError("Strategy version must be the integer 1")
    strategy_id = document["id"]
    if not isinstance(strategy_id, str) or len(strategy_id) > 48 or not _ID.fullmatch(strategy_id):
        raise ValueError("Strategy id must be 1 to 48 lowercase kebab-case characters, starting with a letter")
    label = document["label"]
    if not isinstance(label, str) or not 1 <= len(label.strip()) <= 80 or not label.isprintable():
        raise ValueError("Strategy label must contain 1 to 80 printable characters")
    fixed_contracts = document.get("fixed_contracts")
    if "fixed_contracts" in document and (type(fixed_contracts) is not int or not 1 <= fixed_contracts <= 100):
        raise ValueError("fixed_contracts must be an integer between 1 and 100")

    mode = document.get("position_mode", "target")
    if mode not in ("target", "hold"):
        raise ValueError("position_mode must be target or hold")
    if mode == "target" and exits.intersection(document):
        raise ValueError("exit_long and exit_short require position_mode hold")

    compiler = _Compiler()
    long, long_ready = _ready_rule(compiler, document, "long")
    short, short_ready = _ready_rule(compiler, document, "short")
    exit_long, exit_long_ready = _ready_rule(compiler, document, "exit_long")
    exit_short, exit_short_ready = _ready_rule(compiler, document, "exit_short")
    warmup = max(long_ready, short_ready, exit_long_ready, exit_short_ready)
    indicators = tuple(sorted(compiler.indicators))

    def signals(bars: Sequence[Bar], settings: Settings) -> list[CloseSignal]:
        closes, volatility = linked_features(bars, settings)
        values = {indicator: _series(indicator, closes) for indicator in indicators}
        results = []
        direction = 0.0
        for index, estimate in enumerate(volatility):
            # Hold mode establishes its initial state from ready rules in the
            # warmup prefix before the study can execute any of its signals.
            if mode == "hold" or index >= warmup:
                is_long = long(values, index)
                is_short = short(values, index)
                if mode == "target" or is_long or is_short:
                    direction = float(is_long - is_short)
                elif (direction > 0.0 and exit_long(values, index)
                      or direction < 0.0 and exit_short(values, index)):
                    direction = 0.0
            results.append(CloseSignal(direction if index >= warmup else 0.0, estimate))
        return results

    return Strategy(strategy_id, label.strip(), warmup, signals, fixed_contracts, cost_independent_signals=True)
