"""Available trading platform connections."""

from collections.abc import Callable, Mapping

from .base import MarketOrder, Platform, Receipt, Snapshot


class Paper:
    key = "paper"

    def __init__(self) -> None:
        self.position = 0

    def snapshot(self) -> Snapshot:
        return Snapshot(
            account="Local simulator", mode="simulation", instrument="NQ",
            position=self.position, gross_position=abs(self.position), pending_orders=0,
            can_trade=True, note="Tests the order workflow locally without sending orders or modeling fill prices.",
        )

    def submit(self, order: MarketOrder, authorize: Callable[[], None]) -> Receipt:
        authorize()
        self.position += order.quantity if order.side == "buy" else -order.quantity
        return Receipt(order.request_id, "simulated", "Position updated in the local simulator.")


PLATFORMS = {
    "paper": "Local paper simulator",
    "topstepx": "TopstepX",
    "metatrader": "MetaTrader 5",
    "ctrader": "cTrader",
    "ibkr": "Interactive Brokers",
    "tradovate": "Tradovate",
}


def make_platform(key: str, env: Mapping[str, str]) -> Platform:
    if key == "paper":
        return Paper()
    if key == "topstepx":
        from .topstepx import TopstepX
        return TopstepX(env)
    if key == "metatrader":
        from .metatrader import MetaTrader5
        return MetaTrader5(env)
    if key == "ctrader":
        from .ctrader import CTrader
        return CTrader(env)
    if key == "ibkr":
        from .ibkr import IBKR
        return IBKR(env)
    if key == "tradovate":
        from .tradovate import Tradovate
        return Tradovate(env)
    raise ValueError("Unknown platform.")
