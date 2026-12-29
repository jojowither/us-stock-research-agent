"""The NYSE's Trading Days ahead of any stored price: when the validation will enter, and until
when a reading of a new call is In Time."""

from collections.abc import Collection
from datetime import date, datetime, time, timedelta

from earnings_signals.calls import EASTERN, eastern_date
from earnings_signals.returns import MAIN_HORIZON, MARKET_CLOSE
from stock_agent.market_calendar import LISTED_FROM, LISTED_UNTIL, is_market_closed
from stock_agent.passing import Failure

# Longer than any weekend with holidays beside it, so an older call's deadline is certainly over.
NEVER_NEW_AFTER = timedelta(days=10)
# The same for the deadline five Trading Days later. The calendar need not reach back further.
NEVER_COUNTED_AFTER = timedelta(days=20)


def is_trading_day(day: date) -> bool:
    """Raises Failure for a day whose holidays nobody has listed."""
    if not LISTED_FROM <= day <= LISTED_UNTIL:
        raise Failure(
            f"the NYSE holidays in market_calendar.py cover {LISTED_FROM} to {LISTED_UNTIL}, "
            f"not {day}; add that year first"
        )
    return not is_market_closed(day)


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


def counting_deadline(announced_at: datetime) -> datetime:
    """The moment before which a measured call must be read to count for the Stopping Rule: the
    close its MAIN_HORIZON Trading Days end at. Raises Failure outside the listed years."""
    day = entry_day(announced_at)
    for _ in range(MAIN_HORIZON):
        day = entry_day(datetime.combine(day, time(), EASTERN))
    return datetime.combine(day, MARKET_CLOSE, EASTERN)


def is_new_call(announced_at: datetime, now: datetime) -> bool:
    """Whether a reading stored now would still be In Time."""
    if not announced_at <= now < announced_at + NEVER_NEW_AFTER:
        return False
    return now < in_time_deadline(announced_at)


def is_counted_call(announced_at: datetime, now: datetime) -> bool:
    """Whether a measured call would count for the Stopping Rule if its reading were stored now."""
    if not announced_at <= now < announced_at + NEVER_COUNTED_AFTER:
        return False
    return now < counting_deadline(announced_at)
