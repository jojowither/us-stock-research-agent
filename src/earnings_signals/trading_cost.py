"""The Trading Cost: a rule of thumb for what buying and later selling one position costs. The
formula was fixed on 2026-12-24, before it was computed on any call (ADR 0008)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from math import sqrt
from statistics import median, stdev

from stock_agent.db import DailyPrice
from stock_agent.price_checks import doubts_of

POSITION_USD = 1_000_000
WINDOW_DAYS = 20
# Commission and bid-ask spread, in percent, whatever the share.
FIXED_PERCENT = 0.05


@dataclass(frozen=True)
class TradingCost:
    """What one position costs, and how large it is for the share."""

    percent: float
    # The position in percent of the median daily volume in dollars: the formula means little
    # when this is large.
    share_of_volume: float


def trading_cost(
    trading_days: Sequence[date], prices: Mapping[date, DailyPrice], last_close: date
) -> float | None:
    """The cost of the Validation Report's position, in percent; None as in `cost_of`."""
    cost = cost_of(POSITION_USD, trading_days, prices, last_close)
    return None if cost is None else cost.percent


def cost_of(
    position_usd: int,
    trading_days: Sequence[date],
    prices: Mapping[date, DailyPrice],
    last_close: date,
) -> TradingCost | None:
    """The cost from the 20 Trading Days that end with `last_close`; None when a price or a
    volume is missing on any of them, or a price looks wrong."""
    end = trading_days.index(last_close) + 1
    # One close more than days: the first day's return needs the close before it.
    days = trading_days[max(0, end - WINDOW_DAYS - 1) : end]
    if doubts_of(prices).of_window(days[0], last_close):
        return None
    window = [prices.get(day) for day in days]
    known = [price for price in window if price is not None and price.adjusted_close]
    if len(known) <= WINDOW_DAYS:
        return None
    # A split moves the share price and the volume as traded together, so their product is
    # comparable across it; returns are only comparable between adjusted closes.
    traded = [
        float(price.share_price * price.volume) for price in known[1:] if price.volume is not None
    ]
    if len(traded) < WINDOW_DAYS or not (daily_volume := median(traded)):
        return None
    returns = [
        float((day.adjusted_close / before.adjusted_close - 1) * 100)
        for before, day in zip(known, known[1:], strict=False)
    ]
    share = position_usd / daily_volume
    return TradingCost(
        percent=FIXED_PERCENT + 2 * stdev(returns) * sqrt(share), share_of_volume=share * 100
    )
