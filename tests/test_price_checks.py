"""Seam: what a Company's prices show to be wrong. Every price is made up."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from stock_agent.db import DailyPrice
from stock_agent.price_checks import (
    Doubts,
    by_day,
    closes_of,
    doubts_of,
    find_doubts,
    find_large_moves,
    find_swings,
    lost_days,
)

FIRST = date(2026, 6, 1)


def day(number: int) -> date:
    return FIRST + timedelta(days=number)


def history(*prices: float | tuple[float, float]) -> list[DailyPrice]:
    """A price a day: one for both closes, or the close and the adjusted close."""
    pairs = [price if isinstance(price, tuple) else (price, price) for price in prices]
    return [
        DailyPrice(day(number), Decimal(str(close)), Decimal(str(adjusted)))
        for number, (close, adjusted) in enumerate(pairs)
    ]


@pytest.mark.parametrize(
    "prices",
    [
        pytest.param(history(100, 60, 58, 61), id="a crash"),
        pytest.param(history((100, 99), (60, 59), (61, 60)), id="a crash before a small dividend"),
        pytest.param(history(100, 60, 75, 78), id="a crash with a partial recovery"),
        pytest.param(history(100, 125, 101), id="a panic smaller than by half"),
        pytest.param(history((100, 10), (10, 10), (10.5, 10.5)), id="a split of 10 for 1"),
        pytest.param(history((100, 10), (7, 7), (7, 7)), id="a crash on the day of a split"),
        pytest.param(history((10, 100), (100, 100), (99, 99)), id="a reverse split"),
        pytest.param(history((100, 85), (85, 85), (86, 86)), id="a large dividend"),
        pytest.param(history((100, 99), (92, 98.5), (92, 98.5)), id="a very large dividend"),
        pytest.param(history(100, 0, 101), id="a price of zero, which counts as none"),
    ],
)
def test_real_moves_are_not_doubted(prices):
    assert find_doubts(prices) == Doubts()


@pytest.mark.parametrize(
    ("prices", "doubts"),
    [
        pytest.param(
            history(100, 1000, 102), Doubts(days=frozenset({day(1)})), id="both closes, one day"
        ),
        pytest.param(
            history(100, (101, 1010), 102), Doubts(days=frozenset({day(1)})), id="adjusted, one day"
        ),
        pytest.param(
            history(100, (101, 125), 100), Doubts(days=frozenset({day(1)})), id="a smaller one"
        ),
        pytest.param(
            history(100, (100, 119), 101), Doubts(days=frozenset({day(1)})), id="19%, one day"
        ),
        pytest.param(
            history(100, (100, 115), (101, 116)),
            Doubts(breaks=frozenset({day(1)})),
            id="15% for good",
        ),
        pytest.param(
            history(100, (100, 84), (101, 85)),
            Doubts(breaks=frozenset({day(1)})),
            id="16% down for good",
        ),
        pytest.param(
            history(100, (97, 108), (97, 108)),
            Doubts(breaks=frozenset({day(1)})),
            id="hidden by a real move the other way",
        ),
        pytest.param(
            history(100, (101, 1010)), Doubts(breaks=frozenset({day(1)})), id="on the newest day"
        ),
        pytest.param(
            history((100, 1000), 101, 102), Doubts(breaks=frozenset({day(1)})), id="the oldest day"
        ),
        pytest.param(
            history(100, (100, 50), (101, 50.5)),
            Doubts(breaks=frozenset({day(1)})),
            id="for good",
        ),
    ],
)
def test_a_jump_no_real_move_explains_is_doubted(prices, doubts):
    assert find_doubts(prices) == doubts


@pytest.mark.parametrize(
    ("prices", "swings"),
    [
        pytest.param(history(100, 145, 101, 102), {day(1)}, id="up and back"),
        pytest.param(history(100, 70, 99, 98), {day(1)}, id="down and back"),
        pytest.param(history(100, 124, 100), set(), id="less than a quarter"),
        pytest.param(history(100, 145, 140), set(), id="not taken back"),
        pytest.param(history(100, 145), set(), id="on the newest day"),
    ],
)
def test_a_swing_is_found_and_not_doubted(prices, swings):
    assert find_swings(prices) == swings
    assert find_doubts(prices) == Doubts()


def split(factor: str, *prices: tuple[float, float]) -> list[DailyPrice]:
    """A history whose source names a split on the second day."""
    days = history(*prices)
    days[1] = replace(days[1], split_factor=Decimal(factor))
    return days


@pytest.mark.parametrize(
    ("prices", "is_doubted"),
    [
        pytest.param(split("10", (100, 100), (10.2, 10.2)), True, id="not restated"),
        pytest.param(split("0.1", (10, 10), (97, 97)), True, id="a reverse split, not restated"),
        pytest.param(split("1.05", (100, 100), (95, 95)), True, id="a small one, not restated"),
        pytest.param(split("10", (100, 10), (10.2, 10.2)), False, id="restated"),
        pytest.param(split("1.5", (100, 66.7), (45, 45)), False, id="restated, with a crash"),
        pytest.param(split("10", (100, 100), (101, 101)), False, id="neither close moved by it"),
    ],
)
def test_a_named_split_is_doubted_when_the_closes_before_were_not_restated(prices, is_doubted):
    assert find_doubts(prices) == Doubts(breaks=frozenset({day(1)} if is_doubted else ()))


@pytest.mark.parametrize(
    ("prices", "large"),
    [
        pytest.param(history(100, 10, 11), {day(1)}, id="down"),
        pytest.param(history(100, 210, 205), {day(1)}, id="up"),
        pytest.param(history(100, 55, 50), set(), id="within a factor of 2"),
        pytest.param(history((100, 10), (10, 10)), set(), id="a restated split"),
    ],
)
def test_a_large_move_is_found_and_not_doubted(prices, large):
    assert find_large_moves(prices) == large
    assert find_doubts(prices) == Doubts()


def test_a_doubted_day_and_the_way_back_are_no_large_moves():
    assert find_large_moves(history(100, 1000, 101, 102)) == set()


def test_a_wrong_day_only_spoils_changes_that_start_or_end_on_it():
    doubts = Doubts(days=frozenset({day(2)}))

    assert [doubts.of_change(day(1), day(2)), doubts.of_change(day(2), day(4))] == [day(2)] * 2
    assert doubts.of_change(day(1), day(3)) is None


def test_a_break_spoils_every_change_across_it():
    doubts = Doubts(breaks=frozenset({day(2)}))

    assert [doubts.of_change(day(0), day(2)), doubts.of_change(day(1), day(5))] == [day(2)] * 2
    assert (doubts.of_change(day(0), day(1)), doubts.of_change(day(2), day(5))) == (None, None)


def test_a_window_of_daily_changes_is_spoilt_by_any_day_in_it():
    wrong, broken = Doubts(days=frozenset({day(2)})), Doubts(breaks=frozenset({day(2)}))

    assert [d.of_window(day(1), day(4)) for d in (wrong, broken)] == [day(2)] * 2
    assert [d.of_window(day(3), day(4)) for d in (wrong, broken)] == [None] * 2
    # The change into the first day is not in the window.
    assert [d.of_window(day(2), day(4)) for d in (wrong, broken)] == [day(2), None]


def test_the_doubts_stay_with_the_closes():
    closes = closes_of(by_day(history(100, 1000, 102)))

    assert closes == {day(0): 100, day(1): 1000, day(2): 102}
    assert doubts_of(closes).days == {day(1)}
    assert doubts_of(dict(closes)) == Doubts()


def test_a_history_that_only_grows_loses_nothing():
    assert lost_days([day(1), day(2)], [day(0), day(1), day(2), day(3)]) is None
    assert lost_days([], [day(0)]) is None


def test_lost_days_are_counted_and_dated():
    stored = [day(n) for n in range(4)]

    assert lost_days(stored, [day(0), day(1), day(3), day(4)]) == (
        "1 of the 4 stored Trading Days, 2026-06-03"
    )
    assert lost_days(stored, [day(3)]) == (
        "3 of the 4 stored Trading Days, 2026-06-01 to 2026-06-03"
    )


def test_closes_that_part_ways_are_doubted_and_no_large_move():
    apart = history(100, (40, 250), (40, 250))

    assert find_large_moves(apart) == set()
    assert find_doubts(apart).breaks == {day(1)}
