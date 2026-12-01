"""Research inputs with NQ as the default contract specification."""

from dataclasses import dataclass, field
from datetime import date, datetime
from math import isclose, isfinite

POINT_VALUE = 20.0
TICK_SIZE = 0.25
SESSIONS_PER_YEAR = 252
Session = date | datetime


def _on_tick_grid(price: float, tick_size: float) -> bool:
    if tick_size == TICK_SIZE:
        return price % TICK_SIZE == 0
    ticks = price / tick_size
    return isfinite(ticks) and isclose(ticks, round(ticks), rel_tol=0, abs_tol=1e-7)


@dataclass(frozen=True, slots=True)
class Bar:
    session: Session
    contract: str
    open: float
    close: float
    roll_exit_open: float | None = None
    high: float | None = None
    low: float | None = None
    tick_size: float | None = field(default=TICK_SIZE, repr=False, compare=False)
    volume: float | None = None

    def __post_init__(self) -> None:
        if self.volume is not None and (
            type(self.volume) not in (int, float) or not isfinite(self.volume) or self.volume < 0
        ):
            raise ValueError("volume must be finite and nonnegative")
        if self.high is None and self.low is None:
            return
        if self.high is None or self.low is None:
            raise ValueError("high and low must be provided together")
        prices = (self.high, self.low)
        if any(type(value) not in (int, float) or not isfinite(value) or value <= 0 for value in prices):
            raise ValueError("high and low must be positive prices")
        if self.tick_size is not None:
            if not isfinite(self.tick_size) or self.tick_size <= 0:
                raise ValueError("tick size must be finite and positive")
            if any(not _on_tick_grid(value, self.tick_size) for value in prices):
                raise ValueError(f"high and low must be on the {self.tick_size} tick grid")
        if not (self.low <= self.open <= self.high and self.low <= self.close <= self.high):
            raise ValueError("high and low must bound both open and close")


@dataclass(frozen=True, slots=True)
class Settings:
    initial_equity: float = 1_000_000.0
    commission: float = 2.50
    slippage_ticks: int = 1
    target_vol: float = 0.15
    vol_window: int = 20
    min_vol: float = 0.05
    max_leverage: float = 2.0
    max_contracts: int = 10
    tick_size: float = TICK_SIZE
    point_value: float = POINT_VALUE
    periods_per_year: float = SESSIONS_PER_YEAR

    def __post_init__(self) -> None:
        for name in ("initial_equity", "target_vol", "min_vol", "max_leverage",
                     "tick_size", "point_value", "periods_per_year"):
            value = getattr(self, name)
            if not isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if not isfinite(self.commission) or self.commission < 0:
            raise ValueError("commission must be finite and nonnegative")
        for name, minimum in (("slippage_ticks", 0), ("vol_window", 2), ("max_contracts", 1)):
            value = getattr(self, name)
            if type(value) is not int or value < minimum:
                raise ValueError(f"{name} must be an integer of at least {minimum}")

    @property
    def tick_value(self) -> float:
        return self.tick_size * self.point_value
