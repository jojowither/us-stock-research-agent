"""What a Company's stored prices themselves show to be wrong. A source can send a bad figure like
any other, and a return over it would look real.

The rules were set on 2026-12-26 on the stored histories, from prices alone and before any effect on
a measured call was looked at (ADR 0008)."""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from itertools import pairwise
from math import exp, log

from stock_agent.db import DailyPrice

# An Adjusted Close that moves otherwise than the Share Price by a tenth. A split moves the Share
# Price alone and a crash both, so neither is an error by this rule. The largest difference a
# dividend made in the stored histories is 1.2%.
UNSHARED_DIFFERENCE = log(1.1)
# A move by half that is nearly taken back the next day. Smaller ones happen in a real panic.
REVERSED_MOVE = log(1.5)
# How much of the move can be left after the day that takes it back.
REVERSED_LEFT = 0.25
# From here on a move that is taken back is worth a look, though a real share can make it.
SWING = 0.25
# Beyond this in one day a split nobody restated is as likely as a real move. Size alone leaves
# nothing out: without the real crashes the calls that were left would look too good.
LARGE_MOVE = log(2)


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
    moves = _moves(prices)
    days, breaks = set(), set()
    index = 0
    while index < len(moves):
        day, adjusted, share, split = moves[index]
        # In a split it is the Share Price that moves more.
        unshared = abs(adjusted - share) >= UNSHARED_DIFFERENCE and abs(adjusted) > abs(share)
        if _is_taken_back(moves, index) and (unshared or abs(adjusted) >= REVERSED_MOVE):
            days.add(day)
            index += 1  # The way back is the same error.
        elif unshared or _lacks_split(adjusted, share, split):
            breaks.add(day)
        index += 1
    return Doubts(frozenset(days), frozenset(breaks))


def find_swings(prices: Iterable[DailyPrice]) -> frozenset[date]:
    """The days whose Adjusted Close moves by SWING and is back the next day, the doubted ones
    included. Nothing is left out for a swing alone."""
    moves = _moves(prices)
    found = set()
    index = 0
    while index < len(moves):
        day, adjusted, *_ = moves[index]
        if abs(exp(adjusted) - 1) >= SWING and _is_taken_back(moves, index):
            found.add(day)
            index += 1
        index += 1
    return frozenset(found)


def find_large_moves(prices: Iterable[DailyPrice]) -> frozenset[date]:
    """The days on which both closes moved the same way beyond LARGE_MOVE, without a move the
    next day took back: that one is doubted already."""
    moves = _moves(prices)
    found = set()
    index = 0
    while index < len(moves):
        day, adjusted, share, _ = moves[index]
        if min(abs(adjusted), abs(share)) > LARGE_MOVE and adjusted * share > 0:
            if _is_taken_back(moves, index):
                index += 1
            else:
                found.add(day)
        index += 1
    return frozenset(found)


def _lacks_split(adjusted: float, share: float, split: float) -> bool:
    """Whether the source names a split and gives an Adjusted Close that moves by it like the Share
    Price, instead of restating the closes before."""
    moves_together = abs(adjusted - share) < abs(split) / 2
    return moves_together and abs(adjusted + split) < abs(adjusted)


type Move = tuple[date, float, float, float]


def _moves(prices: Iterable[DailyPrice]) -> list[Move]:
    """Each day's change of the Adjusted Close and of the Share Price, and its split factor, all as
    logarithms."""
    # A price of zero counts as no price wherever returns are computed.
    known = [price for price in prices if price.share_price > 0 and price.adjusted_close > 0]
    return [
        (
            day.trading_day,
            log(day.adjusted_close / before.adjusted_close),
            log(day.share_price / before.share_price),
            log(day.split_factor or 1),
        )
        for before, day in pairwise(known)
    ]


def _is_taken_back(moves: list[Move], index: int) -> bool:
    """Whether the next day nearly undoes the move."""
    if index + 1 == len(moves):
        return False
    move = moves[index][1]
    return abs(move + moves[index + 1][1]) <= REVERSED_LEFT * abs(move)


def lost_days(stored: Collection[date], new: Collection[date]) -> str | None:
    """What a new history lacks of the stored one, in words; None when it has every day."""
    if not (lost := sorted(set(stored) - set(new))):
        return None
    span = f"{lost[0]}" if len(lost) == 1 else f"{lost[0]} to {lost[-1]}"
    return f"{len(lost)} of the {len(set(stored))} stored Trading Days, {span}"
