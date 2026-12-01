"""Realized results for FIFO matches of simulated fills."""

from collections import defaultdict, deque
from dataclasses import dataclass

from .engine import BacktestResult, Fill


@dataclass(slots=True)
class _Lot:
    fill: Fill
    quantity: int


@dataclass(frozen=True, slots=True)
class _Match:
    entry: Fill
    exit: Fill
    quantity: int
    commission: float
    net_pnl: float

    def summary(self, point_value: float) -> dict:
        direction = 1 if self.entry.quantity > 0 else -1
        gross = self.quantity * direction * (self.exit.reference_price - self.entry.reference_price) * point_value
        slippage = self.quantity * (
            self.entry.slippage / abs(self.entry.quantity) + self.exit.slippage / abs(self.exit.quantity)
        )
        return {
            "contract": self.entry.contract, "side": "long" if direction > 0 else "short",
            "quantity": self.quantity, "entry_at": self.entry.session.isoformat(), "exit_at": self.exit.session.isoformat(),
            "entry_price": self.entry.fill_price, "exit_price": self.exit.fill_price,
            "entry_reason": self.entry.reason, "exit_reason": self.exit.reason,
            "commission": self.commission, "slippage": slippage, "gross_pnl": gross, "net_pnl": self.net_pnl,
        }


def analyze_trades(result: BacktestResult, *, sample_limit: int = 100) -> dict:
    """Score realized FIFO matches and retain only the latest sample.

    A partial exit counts once for each opening lot it consumes. Reversals
    allocate each closing order's costs across the exit and new opening lot.
    Inventory is independent per contract, so a roll realizes the outgoing
    contract before opening the incoming contract.
    """
    positions: dict[str, deque[_Lot]] = defaultdict(deque)
    recent: deque[_Match] = deque(maxlen=sample_limit)
    point_value = result.settings.point_value
    closed_trades = closed_contracts = wins = losses = 0
    gain = loss = 0.0
    for fill in result.fills:
        quantity = abs(fill.quantity)
        commission_per_contract = fill.commission / quantity
        lots = positions[fill.contract]
        while quantity and lots and lots[0].fill.quantity * fill.quantity < 0:
            lot = lots[0]
            matched = min(lot.quantity, quantity)
            direction = 1 if lot.fill.quantity > 0 else -1
            commission = matched * (commission_per_contract + lot.fill.commission / abs(lot.fill.quantity))
            # Execution prices already include adverse slippage on both sides.
            net = matched * direction * (fill.fill_price - lot.fill.fill_price) * point_value - commission
            recent.append(_Match(lot.fill, fill, matched, commission, net))
            closed_trades += 1
            closed_contracts += matched
            if net > 0:
                wins += 1
                gain += net
            elif net < 0:
                losses += 1
                loss += net
            lot.quantity -= matched
            quantity -= matched
            if not lot.quantity:
                lots.popleft()
        if quantity:
            lots.append(_Lot(fill, quantity))

    realized = gain + loss
    open_quantity = sum(lot.quantity for lots in positions.values() for lot in lots)
    mark_pnl = result.rows[-1].equity - result.settings.initial_equity if result.rows else None
    return {
        "closed_trades": closed_trades, "closed_contracts": closed_contracts, "wins": wins, "losses": losses,
        "breakeven": closed_trades - wins - losses,
        "win_rate": wins / closed_trades if closed_trades else None,
        "profit_factor": gain / -loss if losses else None,
        "avg_win": gain / wins if wins else None, "avg_loss": loss / losses if losses else None,
        "expectancy": realized / closed_trades if closed_trades else None,
        "realized_pnl": realized, "open_quantity": open_quantity,
        "open_mark_pnl": mark_pnl - realized if mark_pnl is not None else None,
        "sample": [match.summary(point_value) for match in reversed(recent)],
    }
