"""Seam: whether the stored prices show a split between two days. Every price is invented."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from earnings_signals.share_split import was_split
from stock_agent.db import DailyPrice

FIRST = date(2027, 3, 1)


def day(number: int) -> date:
    return FIRST + timedelta(days=number)


def prices(*pairs: tuple[str, str]) -> list[DailyPrice]:
    """The share price and the Adjusted Close of each day from FIRST on."""
    return [DailyPrice(day(n), Decimal(a), Decimal(b)) for n, (a, b) in enumerate(pairs)]


# 10 for 1, in effect on the fourth day.
SPLIT = prices(("100", "10"), ("110", "11"), ("120", "12"), ("12.5", "12.5"), ("13", "13"))


@pytest.mark.parametrize(
    ("after", "until", "found"),
    [
        (0, 4, True),
        # In effect on the day of the later announcement, and the day after the earlier one.
        (2, 3, True),
        # In effect on the day of the earlier announcement already.
        (3, 4, False),
        (0, 2, False),
    ],
)
def test_a_split_counts_after_the_first_day_and_up_to_the_last(after, until, found):
    assert was_split(SPLIT, day(after), day(until)) is found


@pytest.mark.parametrize(
    ("before", "found"),
    [
        (("100", "80"), True),  # 5 for 4, the smallest usual one
        (("10", "100"), True),  # 1 for 10, a reverse split
        (("100", "95"), False),  # a large dividend
        (("100", "100"), False),
    ],
)
def test_a_dividend_is_not_a_split(before, found):
    assert was_split(prices(before, ("100", "100")), day(0), day(1)) is found


def test_many_dividends_do_not_add_up_to_a_split():
    # 4% on each of five days.
    stored = prices(("100", "80"), ("100", "84"), ("100", "88"), ("100", "92"), ("100", "96"))

    assert was_split(stored, day(0), day(4)) is False


@pytest.mark.parametrize(("after", "until"), [(-1, 2), (0, 5), (5, 6)])
def test_prices_that_do_not_cover_both_days_tell_nothing(after, until):
    assert was_split(SPLIT, day(after), day(until)) is None
    assert was_split([], day(after), day(until)) is None


def test_days_without_trading_are_covered_by_the_prices_around_them():
    # Nothing on the second and the fourth day.
    stored = [p for n, p in enumerate(SPLIT) if n not in (1, 3)]

    assert was_split(stored, day(1), day(2)) is False
    # In effect on the later day or after it: the next price cannot tell.
    assert was_split(stored, day(1), day(3)) is None


def test_a_price_of_zero_tells_nothing():
    assert was_split(prices(("100", "0"), ("10", "10")), day(0), day(1)) is None
