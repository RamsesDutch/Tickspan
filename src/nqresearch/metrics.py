"""Performance measures derived from marked-to-market account equity."""

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import chain
from math import fsum, sqrt
from typing import TYPE_CHECKING

from .models import Session

if TYPE_CHECKING:
    from .engine import BacktestResult


CALENDAR_DAYS_PER_YEAR = 365.2425


@dataclass(frozen=True)
class Metrics:
    first_session: Session | None
    last_session: Session | None
    observations: int
    ending_equity: float
    total_return: float
    cagr: float | None
    annual_volatility: float | None
    sharpe: float | None
    max_drawdown: float
    executions: int
    total_costs: float
    exposed_share: float | None


def drawdowns(values: Sequence[float], initial_equity: float) -> list[float]:
    """Return positive peak-to-trough losses, anchored at beginning capital."""
    peak = initial_equity
    losses = []
    for value in values:
        peak = max(peak, value)
        losses.append((peak - value) / peak)
    return losses


def summarize(result: "BacktestResult") -> Metrics:
    """Measure the reported slice using its pre-trade capital and date."""
    initial = result.settings.initial_equity
    equities = [row.equity for row in result.rows]
    end = equities[-1] if equities else initial
    first_session = result.rows[0].session if result.rows else None
    last_session = result.rows[-1].session if result.rows else None
    elapsed_days = (last_session - result.baseline_session).total_seconds() / 86_400 if last_session else 0
    growth = end / initial

    cagr = None
    if elapsed_days > 0 and growth >= 0:
        try:
            cagr = growth ** (CALENDAR_DAYS_PER_YEAR / elapsed_days) - 1
        except OverflowError:
            # Short windows can produce an annualized value beyond float range.
            pass

    annual_volatility = sharpe = None
    if len(equities) >= 2 and min(equities) > 0 and not result.insolvent:
        returns = [current / previous - 1 for current, previous in zip(equities, chain((initial,), equities))]
        average = fsum(returns) / len(returns)
        bar_volatility = sqrt(fsum((value - average) ** 2 for value in returns) / (len(returns) - 1))
        annualization = sqrt(result.settings.periods_per_year)
        annual_volatility = bar_volatility * annualization
        if bar_volatility > 0:
            sharpe = average / bar_volatility * annualization

    return Metrics(
        first_session=first_session,
        last_session=last_session,
        observations=len(equities),
        ending_equity=end,
        total_return=growth - 1,
        cagr=cagr,
        annual_volatility=annual_volatility,
        sharpe=sharpe,
        max_drawdown=max(drawdowns(equities, initial), default=0.0),
        executions=len(result.fills),
        total_costs=fsum(row.costs for row in result.rows),
        exposed_share=(sum(row.position != 0 for row in result.rows) / len(equities)
                       if equities else None),
    )
