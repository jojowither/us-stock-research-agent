"""Whether a Company split its shares, told from its stored prices: a split restates the Adjusted
Close of every day before it and leaves the Share Price as it was traded."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from itertools import pairwise
from math import log

from stock_agent.db import DailyPrice
from stock_agent.price_checks import find_doubts, find_large_moves

# A dividend moves the two apart as well, by its share of the price: at most 1.2% on one day for
# the Companies of both groups since December 2025. The smallest usual split, 5 for 4, moves them
# by 25%.
SPLIT_FROM = log(1.1)
# In a split the Share Price makes the jump. The Adjusted Close moves only by what the share did
# that day, at most this part of the jump. In a wrong Adjusted Close it is the other way round.
ADJUSTED_PART = 0.25
# Two jumps that cancel each other up to this part of the first are an error and its end.
TAKEN_BACK_LEFT = 0.25


def was_split(prices: Sequence[DailyPrice], after: date, until: date) -> bool | None:
    """Whether a split or a reverse split took effect after `after` and up to `until`, both days of
    announcements. `prices` are oldest first; those outside the two days help to tell a split from
    a wrong price. None when they do not tell: they do not reach both days, one between them is
    doubtful or not above zero, both closes moved so far on one that it may be a split nobody
    restated, or a jump does not look like a split."""
    start = max((p.trading_day for p in prices if p.trading_day <= after), default=None)
    end = min((p.trading_day for p in prices if p.trading_day >= until), default=None)
    if start is None or end is None:
        return None
    covered = [p for p in prices if start <= p.trading_day <= end]
    if any(p.share_price <= 0 or p.adjusted_close <= 0 for p in covered):
        return None
    if find_doubts(prices).of_window(start, end) is not None:
        return None
    if any(start < day <= end for day in find_large_moves(prices)):
        return None
    jumps = _jumps(prices)
    between = [jump for jump in jumps if start < jump.day <= end]
    if not between:
        return False
    # One on `end` took effect after `until`, or on a day whose price is missing.
    are_splits = all(
        jump.day <= until and jump.is_of_share_price and not _is_taken_back(jump, jumps)
        for jump in between
    )
    return True if are_splits else None


@dataclass(frozen=True)
class _Jump:
    """A day on which the Share Price and the Adjusted Close moved apart; moves are logarithms."""

    day: date
    share: float
    adjusted: float

    @property
    def apart(self) -> float:
        return self.share - self.adjusted

    @property
    def is_of_share_price(self) -> bool:
        return abs(self.adjusted) <= ADJUSTED_PART * abs(self.apart)


def _jumps(prices: Sequence[DailyPrice]) -> list[_Jump]:
    known = [p for p in prices if p.share_price > 0 and p.adjusted_close > 0]
    moves = (
        _Jump(
            day.trading_day,
            log(day.share_price / before.share_price),
            log(day.adjusted_close / before.adjusted_close),
        )
        for before, day in pairwise(known)
    )
    return [move for move in moves if abs(move.apart) >= SPLIT_FROM]


def _is_taken_back(jump: _Jump, jumps: Sequence[_Jump]) -> bool:
    """Whether another jump cancels this one, at any time: a wrong price can stay for long, and
    this one can be the end of it."""
    return any(
        abs(jump.apart + other.apart) <= TAKEN_BACK_LEFT * abs(jump.apart) for other in jumps
    )
