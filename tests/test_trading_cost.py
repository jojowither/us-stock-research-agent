"""Every expected cost is worked out by hand from made-up prices."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from earnings_signals.trading_cost import cost_of, trading_cost
from stock_agent.db import DailyPrice

# The 20 days of the window, the close before them, and one more day on each side.
DAYS = [date(2026, 3, 2) + timedelta(days=n) for n in range(23)]
LAST_CLOSE = DAYS[21]


def share() -> dict[date, DailyPrice]:
    """USD 100 million traded a day, and a close that rises and falls by 1% in turn."""
    prices, close = {}, Decimal(100)
    for n, day in enumerate(DAYS):
        if n:
            close *= Decimal("1.01") if n % 2 else Decimal("0.99")
        prices[day] = DailyPrice(day, Decimal(50), close, close, 2_000_000)
    return prices


def replaced(prices: dict[date, DailyPrice], day: date, **fields: object) -> None:
    price = prices[day]
    prices[day] = DailyPrice(**{**vars(price), **fields})  # pyright: ignore[reportArgumentType]


# Ten returns of +1 and ten of -1: a sample deviation of sqrt(20 / 19) = 1.0259784 percent.
# The position is a hundredth of the daily volume, root 0.1: 0.05 + 2 * 1.0259784 * 0.1.
COST = 0.2551957


def test_the_cost_grows_with_volatility_and_the_share_of_the_volume():
    assert trading_cost(DAYS, share(), LAST_CLOSE) == pytest.approx(COST)


def test_a_position_costs_by_its_share_of_the_volume():
    # Four hundredths of the daily volume, root 0.2: 0.05 + 2 * 1.0259784 * 0.2.
    cost = cost_of(4_000_000, DAYS, share(), LAST_CLOSE)

    assert cost is not None
    assert cost.percent == pytest.approx(0.4603914)
    assert cost.share_of_volume == pytest.approx(4)


def test_only_the_twenty_days_up_to_the_last_close_count():
    prices = share()
    # The return into DAYS[1] and everything after the last close lie outside.
    replaced(prices, DAYS[0], adjusted_close=Decimal(1), volume=1)
    replaced(prices, DAYS[1], volume=None)
    replaced(prices, DAYS[22], adjusted_close=Decimal(1), volume=1)

    assert trading_cost(DAYS, prices, LAST_CLOSE) == pytest.approx(COST)


def test_the_volume_is_the_median_day():
    prices = share()
    for day in DAYS[2:10]:
        replaced(prices, day, volume=200_000_000)

    assert trading_cost(DAYS, prices, LAST_CLOSE) == pytest.approx(COST)


def test_a_split_changes_neither_the_volume_in_dollars_nor_the_volatility():
    """Ten for one, halfway: 200,000 shares at 500 before it, 2,000,000 at 50 after it."""
    prices = share()
    for day in DAYS[:12]:
        replaced(prices, day, share_price=Decimal(500), volume=200_000)

    assert trading_cost(DAYS, prices, LAST_CLOSE) == pytest.approx(COST)


@pytest.mark.parametrize("fields", [{"volume": None}, {"volume": 0}, {"adjusted_close": 0}])
def test_a_broken_window_has_no_cost(fields):
    prices = share()
    for day in DAYS[2:22]:
        replaced(prices, day, **fields)

    assert trading_cost(DAYS, prices, LAST_CLOSE) is None


@pytest.mark.parametrize("day", [DAYS[1], DAYS[10], LAST_CLOSE])
def test_a_missing_day_is_not_skipped(day):
    prices = share()
    del prices[day]

    assert trading_cost(DAYS, prices, LAST_CLOSE) is None


def test_one_day_without_volume_leaves_the_cost_unknown():
    prices = share()
    replaced(prices, DAYS[10], volume=None)

    assert trading_cost(DAYS, prices, LAST_CLOSE) is None


def test_too_short_a_history_has_no_cost():
    assert trading_cost(DAYS[2:], share(), LAST_CLOSE) is None
