from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from earnings_signals.calls import EASTERN
from earnings_signals.trading_calendar import (
    entry_day,
    in_time_deadline,
    is_new_call,
)
from stock_agent.market_calendar import HOLIDAYS, LISTED_UNTIL
from stock_agent.passing import Failure

TAIPEI = ZoneInfo("Asia/Taipei")


def eastern(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=EASTERN)


@pytest.mark.parametrize(
    ("announced", "entry", "taipei"),
    [
        pytest.param(
            eastern(2026, 12, 15, 7), date(2026, 12, 16), "2026-12-17 05:00", id="before the open"
        ),
        pytest.param(
            eastern(2026, 12, 15, 16, 5), date(2026, 12, 16), "2026-12-17 05:00", id="after close"
        ),
        pytest.param(
            eastern(2026, 12, 18, 16, 5), date(2026, 12, 21), "2026-12-22 05:00", id="a Friday"
        ),
        pytest.param(
            eastern(2027, 1, 14, 16, 5), date(2027, 1, 15), "2027-01-16 05:00", id="a Thursday"
        ),
        pytest.param(
            eastern(2027, 1, 15, 7), date(2027, 1, 19), "2027-01-20 05:00", id="a long weekend"
        ),
        pytest.param(
            eastern(2026, 11, 25, 16, 5), date(2026, 11, 27), "2026-11-28 05:00", id="holiday next"
        ),
        pytest.param(
            eastern(2027, 7, 28, 16, 5), date(2027, 7, 29), "2027-07-30 04:00", id="summer time"
        ),
    ],
)
def test_the_entry_day_and_the_deadline_are_known_ahead(announced, entry, taipei):
    # The SEC's times are stored in UTC.
    announced = announced.astimezone(UTC)

    assert entry_day(announced) == entry
    assert f"{in_time_deadline(announced).astimezone(TAIPEI):%Y-%m-%d %H:%M}" == taipei


def test_a_call_is_new_from_its_announcement_until_its_deadline():
    announced = eastern(2027, 1, 15, 7)
    deadline = eastern(2027, 1, 19, 16)
    second = timedelta(seconds=1)

    assert not is_new_call(announced, announced - second)
    assert is_new_call(announced, announced)
    assert is_new_call(announced, deadline - second)
    assert not is_new_call(announced, deadline)


def test_an_old_call_is_not_new_whether_or_not_its_year_is_listed():
    assert not is_new_call(eastern(2025, 11, 5, 16, 5), eastern(2026, 12, 25, 9))


def test_a_day_past_the_calendar_names_the_file_to_extend():
    with pytest.raises(Failure, match=r"market_calendar\.py.*2029-01-01"):
        entry_day(datetime(LISTED_UNTIL.year, 12, 29, 21, 5, tzinfo=UTC))


def test_every_holiday_is_a_weekday():
    assert [day for day in HOLIDAYS if day.weekday() >= 5] == []
