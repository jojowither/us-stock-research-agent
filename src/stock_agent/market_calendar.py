"""The days the US stock exchanges are closed for the whole day. A source can send a row for one: on
2026-12-25 Tiingo gave half of the Companies the close of the day before with no volume."""

from datetime import date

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


def is_market_closed(day: date) -> bool:
    """Whether the day is known to be no Trading Day: a weekend or a listed holiday."""
    return day.weekday() >= 5 or day in HOLIDAYS


# The same in SQL for a row of share_prices, with `holidays` among the query's parameters. Every
# reader of prices uses it, since rows stored before are only removed by the next Ingestion.
IS_TRADING_DAY = "(extract(isodow FROM trading_day) < 6 AND trading_day <> ALL(%(holidays)s))"
HOLIDAY_LIST = sorted(HOLIDAYS)
