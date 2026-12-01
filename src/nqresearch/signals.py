"""Built-in causal strategies and their original named APIs."""

from collections.abc import Sequence

from .models import Bar, Settings
from .strategy import CloseSignal, Strategy, linked_features, rolling_extreme, size_position


MOMENTUM_LOOKBACKS = (63, 126, 252)
DONCHIAN_ENTRY = 100
DONCHIAN_EXIT = 50


def _momentum(closes: list[float], index: int) -> float:
    if index < MOMENTUM_LOOKBACKS[-1]:
        return 0.0
    close = closes[index]
    past_closes = (closes[index - lookback] for lookback in MOMENTUM_LOOKBACKS)
    # Each horizon contributes one long, short, or flat vote.
    votes = sum((close > past) - (close < past) for past in past_closes)
    return votes / len(MOMENTUM_LOOKBACKS)


def _momentum_signals(bars: Sequence[Bar], settings: Settings) -> list[CloseSignal]:
    closes, volatilities = linked_features(bars, settings)
    return [CloseSignal(_momentum(closes, index), volatility)
            for index, volatility in enumerate(volatilities)]


def _channel_signals(bars: Sequence[Bar], settings: Settings) -> list[CloseSignal]:
    closes, volatilities = linked_features(bars, settings)
    entry_high = rolling_extreme(closes, DONCHIAN_ENTRY, highest=True, inclusive=False)
    entry_low = rolling_extreme(closes, DONCHIAN_ENTRY, highest=False, inclusive=False)
    exit_high = rolling_extreme(closes, DONCHIAN_EXIT, highest=True, inclusive=False)
    exit_low = rolling_extreme(closes, DONCHIAN_EXIT, highest=False, inclusive=False)
    state = 0.0
    signals = []
    for index, volatility in enumerate(volatilities):
        if index >= DONCHIAN_ENTRY:
            close = closes[index]
            if close > entry_high[index]:
                state = 1.0
            elif close < entry_low[index]:
                state = -1.0
            elif (state > 0.0 and close < exit_low[index]) or (state < 0.0 and close > exit_high[index]):
                state = 0.0
        signals.append(CloseSignal(state, volatility))
    return signals


def _long_signals(bars: Sequence[Bar], settings: Settings) -> list[CloseSignal]:
    _, volatilities = linked_features(bars, settings)
    return [CloseSignal(1.0, volatility) for volatility in volatilities]


BUILTIN_STRATEGIES = (
    Strategy("tsmom", "Multi-horizon time-series momentum",
             MOMENTUM_LOOKBACKS[-1], _momentum_signals, cost_independent_signals=True),
    Strategy("donchian", "Close-based Donchian breakout", DONCHIAN_ENTRY, _channel_signals,
             cost_independent_signals=True),
    Strategy("vol-long", "Volatility-targeted long", 0, _long_signals, cost_independent_signals=True),
    Strategy("long-one", "One-contract long", 0, _long_signals, fixed_contracts=1, cost_independent_signals=True),
)
STRATEGIES = tuple(strategy.id for strategy in BUILTIN_STRATEGIES)
STRATEGY_LABELS = {strategy.id: strategy.label for strategy in BUILTIN_STRATEGIES}
_BY_ID = {strategy.id: strategy for strategy in BUILTIN_STRATEGIES}


def get_strategy(strategy: str) -> Strategy:
    try:
        return _BY_ID[strategy]
    except KeyError:
        raise ValueError(f"Unknown strategy: {strategy}") from None


def build_signals(
    bars: Sequence[Bar], strategy: str, settings: Settings,
) -> list[CloseSignal]:
    """Build one signal per close from a named built-in strategy."""
    return list(get_strategy(strategy).signals(bars, settings))


def target_contracts(
    signal: CloseSignal, strategy: str, equity: float, price: float, settings: Settings,
) -> int:
    """Size a close target for the named legacy strategy API."""
    preset = get_strategy(strategy)
    if preset.fixed_contracts is not None:
        # This named benchmark was always long regardless of the passed signal.
        signal = CloseSignal(1.0, signal.volatility)
    return size_position(signal, preset, equity, price, settings)
