"""The Trading Cost: a rule of thumb for what buying and later selling one position costs. The
formula was fixed on 2026-12-24, before it was computed on any call (ADR 0008)."""

from collections.abc import Mapping, Sequence
from datetime import date
from math import sqrt
from statistics import median, stdev

from stock_agent.db import DailyPrice

POSITION_USD = 1_000_000
WINDOW_DAYS = 20
# Commission and bid-ask spread, in percent, whatever the share.
FIXED_PERCENT = 0.05


def trading_cost(
    trading_days: Sequence[date], prices: Mapping[date, DailyPrice], last_close: date
) -> float | None:
    """The cost in percent, from the 20 Trading Days that end with `last_close`; None when a
    price or a volume is missing on any of them."""
    end = trading_days.index(last_close) + 1
    # One close more than days: the first day's return needs the close before it.
    window = [prices.get(day) for day in trading_days[max(0, end - WINDOW_DAYS - 1) : end]]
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
    return FIXED_PERCENT + 2 * stdev(returns) * sqrt(POSITION_USD / daily_volume)
