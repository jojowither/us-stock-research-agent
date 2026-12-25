"""Days of scheduled market-wide news: FOMC decisions and CPI releases."""

from datetime import date

# The second day of each scheduled meeting, when the decision is published. Checked on 2026-12-24
# against https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm, which calls the
# 2027 dates tentative until the meeting before each one confirms it.
FOMC_DECISIONS = (
    date(2026, 1, 28),
    date(2026, 3, 18),
    date(2026, 4, 29),
    date(2026, 6, 17),
    date(2026, 7, 29),
    date(2026, 9, 16),
    date(2026, 10, 28),
    date(2026, 12, 9),
    date(2027, 1, 27),
    date(2027, 3, 17),
    date(2027, 4, 28),
    date(2027, 6, 9),
    date(2027, 7, 28),
    date(2027, 9, 15),
    date(2027, 10, 27),
    date(2027, 11, 17),
)

# Checked on 2026-12-24 against https://www.bls.gov/schedule/2026/home.htm (2026) and
# https://www.bls.gov/schedule/news_release/cpi.htm (2027). The shutdown moved February 2026's
# release from the 11th to the 13th: https://www.bls.gov/bls/2025-lapse-revised-release-dates.htm
CPI_RELEASES = (
    date(2026, 1, 13),
    date(2026, 2, 13),
    date(2026, 3, 11),
    date(2026, 4, 10),
    date(2026, 5, 12),
    date(2026, 6, 10),
    date(2026, 7, 14),
    date(2026, 8, 12),
    date(2026, 9, 11),
    date(2026, 10, 14),
    date(2026, 11, 10),
    date(2026, 12, 10),
    date(2027, 1, 13),
    date(2027, 2, 11),
    date(2027, 3, 10),
    date(2027, 4, 13),
    date(2027, 5, 12),
    date(2027, 6, 10),
    date(2027, 7, 14),
    date(2027, 8, 11),
    date(2027, 9, 14),
    date(2027, 10, 14),
    date(2027, 11, 10),
    date(2027, 12, 10),
)

# The stopping rule runs until 2028-12-31 (stopping_rule.ENDS_ON). Add 2028's dates once they are
# published, before December 2027, and those of January 2029 before December 2028. signals-validate
# stops at the first call whose five days end after this day, and no decision can then be made.
# Past this day a window without an event may only be one nobody has listed yet.
LISTED_UNTIL = date(2027, 12, 31)


def has_macro_event(start: date, end: date) -> bool:
    """Whether an FOMC decision or a CPI release falls from `start` to `end`, both included."""
    return any(start <= day <= end for day in FOMC_DECISIONS + CPI_RELEASES)
