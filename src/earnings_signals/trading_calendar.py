"""The NYSE's Trading Days ahead of any stored price: when the validation will enter, and until
when a reading of a new call is In Time."""

from collections.abc import Collection
from datetime import date, datetime, timedelta

from earnings_signals.calls import EASTERN, eastern_date
from earnings_signals.returns import MARKET_CLOSE
from stock_agent.passing import Failure

# Checked on 2026-12-25 against https://www.nyse.com/markets/hours-calendars. New Year's Day 2028
# is a Saturday, and the NYSE then closes on no other day for it.
HOLIDAYS = frozenset(
    {
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 4, 3),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 12, 25),
        date(2027, 1, 1),
        date(2027, 1, 18),
        date(2027, 2, 15),
        date(2027, 3, 26),
        date(2027, 5, 31),
        date(2027, 6, 18),
        date(2027, 7, 5),
        date(2027, 9, 6),
        date(2027, 11, 25),
        date(2027, 12, 24),
        date(2028, 1, 17),
        date(2028, 2, 21),
        date(2028, 4, 14),
        date(2028, 5, 29),
        date(2028, 6, 19),
        date(2028, 7, 4),
        date(2028, 9, 4),
        date(2028, 11, 23),
        date(2028, 12, 25),
    }
)
LISTED_FROM = date(2026, 1, 1)
LISTED_UNTIL = date(2028, 12, 31)
# Longer than any weekend with holidays beside it, so an older call's deadline is certainly over.
NEVER_NEW_AFTER = timedelta(days=10)


def is_trading_day(day: date) -> bool:
    """Raises Failure for a day whose holidays nobody has listed."""
    if not LISTED_FROM <= day <= LISTED_UNTIL:
        raise Failure(
            f"the NYSE holidays in trading_calendar.py cover {LISTED_FROM} to {LISTED_UNTIL}, "
            f"not {day}; add that year first"
        )
    return day.weekday() < 5 and day not in HOLIDAYS


def missing_trading_days(stored: Collection[date], until: date) -> list[date]:
    """The Trading Days up to `until` that a Company has no price of, from its first price on and
    only in the listed years."""
    if not stored:
        return []
    day, until = max(min(stored), LISTED_FROM), min(until, LISTED_UNTIL)
    missing, known = [], set(stored)
    while day <= until:
        if day not in known and is_trading_day(day):
            missing.append(day)
        day += timedelta(days=1)
    return missing


def entry_day(announced_at: datetime) -> date:
    """The first Trading Day after the announcement's date, as `returns.day_after_announcement`
    finds it once that day's prices are stored. Raises Failure outside the listed years."""
    day = eastern_date(announced_at) + timedelta(days=1)
    while not is_trading_day(day):
        day += timedelta(days=1)
    return day


def in_time_deadline(announced_at: datetime) -> datetime:
    """The moment before which a reading must be stored to be In Time."""
    return datetime.combine(entry_day(announced_at), MARKET_CLOSE, EASTERN)


def is_new_call(announced_at: datetime, now: datetime) -> bool:
    """Whether a reading stored now would still be In Time."""
    if not announced_at <= now < announced_at + NEVER_NEW_AFTER:
        return False
    return now < in_time_deadline(announced_at)
