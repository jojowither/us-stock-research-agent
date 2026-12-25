"""Whether a Company split its shares, told from its stored prices: a split restates the Adjusted
Close of every day before it and leaves the Share Price as it was traded."""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from itertools import pairwise

from stock_agent.db import DailyPrice

# A dividend moves the two apart as well, by its share of the price: at most 1.2% on one day for
# the Companies of both groups since December 2025. The smallest usual split, 5 for 4, moves them
# by 25%.
SPLIT_FROM = Decimal("1.1")


def was_split(prices: Sequence[DailyPrice], after: date, until: date) -> bool | None:
    """Whether a split or a reverse split took effect after `after` and up to `until`, both days of
    announcements. `prices` are oldest first. None when they do not tell: they do not
    reach both days, or hold a price that is not above zero."""
    start = max((p.trading_day for p in prices if p.trading_day <= after), default=None)
    end = min((p.trading_day for p in prices if p.trading_day >= until), default=None)
    if start is None or end is None:
        return None
    covered = [p for p in prices if start <= p.trading_day <= end]
    if any(p.share_price <= 0 or p.adjusted_close <= 0 for p in covered):
        return None
    splits = [day.trading_day for before, day in pairwise(covered) if _is_split(before, day)]
    if any(day <= until for day in splits):
        return True
    # One on `end` took effect after `until`, or on a day whose price is missing.
    return None if splits else False


def _is_split(before: DailyPrice, day: DailyPrice) -> bool:
    change = (before.share_price * day.adjusted_close) / (before.adjusted_close * day.share_price)
    return not 1 / SPLIT_FROM < change < SPLIT_FROM
