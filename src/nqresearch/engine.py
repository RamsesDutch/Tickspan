"""Bar-open execution and close-to-close accounting for research instruments."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .models import Bar, Session, Settings
from .strategy import CloseSignal, Strategy, size_position, valid_signal


@dataclass(frozen=True, slots=True)
class EquityRow:
    session: Session
    contract: str
    signal_direction: float
    signal_volatility: float | None
    target_position: int
    position: int
    equity: float
    gross_pnl: float
    costs: float
    net_pnl: float


@dataclass(frozen=True, slots=True)
class Fill:
    session: Session
    contract: str
    quantity: int
    reference_price: float
    fill_price: float
    commission: float
    slippage: float
    reason: str


@dataclass(frozen=True, slots=True)
class BacktestResult:
    strategy: str
    settings: Settings
    baseline_session: Session
    rows: tuple[EquityRow, ...]
    fills: tuple[Fill, ...]
    insolvent: bool = False


def _fill(
    session: Session,
    contract: str,
    quantity: int,
    price: float,
    settings: Settings,
    reason: str,
) -> Fill:
    slippage_points = settings.slippage_ticks * settings.tick_size
    slippage_cost = settings.slippage_ticks * settings.tick_value
    execution_price = price + slippage_points if quantity > 0 else price - slippage_points
    return Fill(
        session=session,
        contract=contract,
        quantity=quantity,
        reference_price=price,
        fill_price=execution_price,
        commission=abs(quantity) * settings.commission,
        slippage=abs(quantity) * slippage_cost,
        reason=reason,
    )


def _cap_at_open(
    desired: int,
    position: int,
    equity: float,
    price: float,
    settings: Settings,
) -> int:
    """Reduce the close-sized order when the opening hard limit requires it."""
    if desired == 0 or equity <= 0:
        return 0

    direction = 1 if desired > 0 else -1
    position_in_direction = direction * position
    equity_per_contract = price * settings.point_value / settings.max_leverage
    cost_per_contract = settings.commission + settings.slippage_ticks * settings.tick_value

    # Required equity is convex in the contract count. Search from its
    # minimum, which can favor keeping exposure when closing is expensive.
    low, high = 0, min(abs(desired), settings.max_contracts)
    if high * equity_per_contract <= equity - abs(high - position_in_direction) * cost_per_contract:
        return direction * high
    if cost_per_contract > equity_per_contract and position_in_direction > 0:
        low = min(position_in_direction, high)
    minimum_cost = abs(low - position_in_direction) * cost_per_contract
    if low * equity_per_contract > equity - minimum_cost:
        return 0
    while low < high:
        contracts = (low + high + 1) // 2
        order_cost = abs(contracts - position_in_direction) * cost_per_contract
        if contracts * equity_per_contract <= equity - order_cost:
            low = contracts
        else:
            high = contracts - 1
    return direction * low


def simulate(
    bars: Sequence[Bar],
    strategy: Strategy,
    settings: Settings,
    *,
    start: int,
    stop: int | None = None,
) -> BacktestResult:
    """Start flat at the close before `start`; mark through `stop - 1`.

    Prices before the evaluation window warm up signals. Each order is sized
    from the previous close, with hard limits checked again at execution.
    A roll marks the outgoing contract at its own open, pays to close it,
    and opens any new exposure in the incoming contract at its own open.
    An insolvent account liquidates at the next available open and stays flat.
    """
    if not isinstance(strategy, Strategy):
        raise TypeError("simulate requires a Strategy")
    stop = len(bars) if stop is None else stop
    if not 1 <= start < stop <= len(bars):
        raise ValueError("Backtest indices must satisfy 1 <= start < stop <= number of bars")
    return _execute(bars, strategy, settings, start, stop, _prepare_signals(bars, strategy, settings, stop))


def _prepare_signals(
    bars: Sequence[Bar], strategy: Strategy, settings: Settings, stop: int,
) -> tuple[CloseSignal, ...]:
    history = tuple(bars[: stop - 1])
    signals = tuple(strategy.signals(history, settings))
    if len(signals) != len(history):
        raise ValueError(f"Strategy {strategy.id} must provide one signal per completed close")
    for bar, signal in zip(history, signals):
        if not valid_signal(signal):
            raise ValueError(f"Invalid close signal from strategy {strategy.id} on {bar.session}")
    return signals


def _execute(
    bars: Sequence[Bar], strategy: Strategy, settings: Settings, start: int, stop: int,
    signals: Sequence[CloseSignal],
) -> BacktestResult:
    rows: list[EquityRow] = []
    fills: list[Fill] = []
    equity = settings.initial_equity
    position = 0
    insolvent = False

    for index in range(start, stop):
        previous = bars[index - 1]
        current = bars[index]
        signal = signals[index - 1]
        if index - 1 < strategy.warmup:
            signal = CloseSignal(0.0, signal.volatility)
        desired = 0
        if not insolvent:
            desired = size_position(signal, strategy, equity, previous.close, settings)

        rolled = current.contract != previous.contract
        overnight_open = current.roll_exit_open if rolled else current.open
        if overnight_open is None:
            raise ValueError(f"Missing outgoing-contract opening price on {current.session}")

        overnight_pnl = position * (overnight_open - previous.close) * settings.point_value
        opening_equity = equity + overnight_pnl
        insolvent = insolvent or opening_equity <= 0
        costs = 0.0

        if rolled and position:
            fill = _fill(
                current.session,
                previous.contract,
                -position,
                overnight_open,
                settings,
                "insolvency" if insolvent else "roll_close",
            )
            fills.append(fill)
            costs += fill.commission + fill.slippage
            position = 0
            insolvent = insolvent or opening_equity - costs <= 0

        next_position = 0 if insolvent else _cap_at_open(
            desired, position, opening_equity - costs, current.open, settings
        )
        order = next_position - position
        if order:
            reason = "rebalance"
            if insolvent:
                reason = "insolvency"
            elif rolled:
                reason = "roll_open"
            fill = _fill(current.session, current.contract, order, current.open, settings, reason)
            fills.append(fill)
            costs += fill.commission + fill.slippage

        position = next_position
        insolvent = insolvent or opening_equity - costs <= 0
        intraday_pnl = position * (current.close - current.open) * settings.point_value
        gross_pnl = overnight_pnl + intraday_pnl
        net_pnl = gross_pnl - costs
        equity += net_pnl
        insolvent = insolvent or equity <= 0
        rows.append(
            EquityRow(
                session=current.session,
                contract=current.contract,
                signal_direction=signal.direction,
                signal_volatility=signal.volatility,
                target_position=desired,
                position=position,
                equity=equity,
                gross_pnl=gross_pnl,
                costs=costs,
                net_pnl=net_pnl,
            )
        )

    return BacktestResult(
        strategy=strategy.id,
        settings=settings,
        baseline_session=bars[start - 1].session,
        rows=tuple(rows),
        fills=tuple(fills),
        insolvent=insolvent,
    )


def run_backtest(
    bars: Sequence[Bar],
    strategy: str | Strategy,
    settings: Settings,
    *,
    start: int,
    stop: int | None = None,
) -> BacktestResult:
    """Simulate a strategy supplied as a built-in name or a Strategy object."""
    if isinstance(strategy, str):
        from .signals import get_strategy

        strategy = get_strategy(strategy)
    return simulate(bars, strategy, settings, start=start, stop=stop)
