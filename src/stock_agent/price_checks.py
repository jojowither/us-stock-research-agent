"""What a Company's stored prices themselves show to be wrong. A source can send a bad figure like
any other, and a return over it would look real.

The rules were set on 2026-12-26 on the stored histories, from prices alone and before any effect on
a measured call was looked at (ADR 0008)."""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from itertools import pairwise
from math import log

from stock_agent.db import DailyPrice

# An Adjusted Close that moves by a fifth, and by a tenth more or less than the Share Price does. A
# split moves the Share Price alone and a crash both, so neither is an error by this rule.
UNSHARED_MOVE = log(1.2)
UNSHARED_DIFFERENCE = log(1.1)
# A move by half that is nearly taken back the next day. Smaller ones happen in a real panic.
REVERSED_MOVE = log(1.5)
# How much of the move can be left after the day that takes it back.
REVERSED_LEFT = 0.25


@dataclass(frozen=True)
class Doubts:
    """Where a Company's prices look wrong."""

    # Days whose own Adjusted Close looks wrong.
    days: frozenset[date] = frozenset()
    # Days from which the Adjusted Closes no longer compare with those before; nobody can tell
    # which side is wrong.
    breaks: frozenset[date] = frozenset()

    def of_change(self, start: date, end: date) -> date | None:
        """The first day that makes the change from `start` to `end` doubtful, or None."""
        found = self.days & {start, end} | {day for day in self.breaks if start < day <= end}
        return min(found, default=None)

    def of_window(self, first: date, last: date) -> date | None:
        """The same for the daily changes of all days from `first` to `last`."""
        found = {day for day in self.days if first <= day <= last}
        return min(found | {day for day in self.breaks if first < day <= last}, default=None)


class ByDay[V](dict[date, V]):
    """One Company's prices by Trading Day, with the doubts about them."""

    def __init__(self, values: Mapping[date, V], doubts: Doubts) -> None:
        super().__init__(values)
        self.doubts = doubts


def by_day(prices: Iterable[DailyPrice]) -> ByDay[DailyPrice]:
    """`prices` are oldest first. The first and the last of them are checked less well, as a day
    needs its neighbours."""
    known = {price.trading_day: price for price in prices}
    return ByDay(known, find_doubts(known.values()))


def closes_of(prices: ByDay[DailyPrice]) -> ByDay:
    """The Adjusted Closes alone."""
    return ByDay({day: price.adjusted_close for day, price in prices.items()}, prices.doubts)


def doubts_of(prices: Mapping[date, object]) -> Doubts:
    """None are known about prices that were never checked."""
    return prices.doubts if isinstance(prices, ByDay) else Doubts()


def find_doubts(prices: Iterable[DailyPrice]) -> Doubts:
    # A price of zero counts as no price wherever returns are computed.
    known = [price for price in prices if price.share_price > 0 and price.adjusted_close > 0]
    moves = [
        (
            day.trading_day,
            log(day.adjusted_close / before.adjusted_close),
            log(day.share_price / before.share_price),
        )
        for before, day in pairwise(known)
    ]
    days, breaks = set(), set()
    index = 0
    while index < len(moves):
        day, adjusted, share = moves[index]
        # In a split it is the Share Price that moves more.
        unshared = (
            abs(adjusted) >= UNSHARED_MOVE
            and abs(adjusted - share) >= UNSHARED_DIFFERENCE
            and abs(adjusted) > abs(share)
        )
        reversed_next = index + 1 < len(moves) and abs(
            adjusted + moves[index + 1][1]
        ) <= REVERSED_LEFT * abs(adjusted)
        if reversed_next and (unshared or abs(adjusted) >= REVERSED_MOVE):
            days.add(day)
            index += 1  # The way back is the same error.
        elif unshared:
            breaks.add(day)
        index += 1
    return Doubts(frozenset(days), frozenset(breaks))


def lost_days(stored: Collection[date], new: Collection[date]) -> str | None:
    """What a new history lacks of the stored one, in words; None when it has every day."""
    if not (lost := sorted(set(stored) - set(new))):
        return None
    span = f"{lost[0]}" if len(lost) == 1 else f"{lost[0]} to {lost[-1]}"
    return f"{len(lost)} of the {len(set(stored))} stored Trading Days, {span}"
