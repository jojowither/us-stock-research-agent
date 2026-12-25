"""When a Company will probably announce its next quarter: an estimate from last year's date, good
to about a week. The preparation page and the order of requests both go by it."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from earnings_signals.calls import Announcement, FiscalQuarter, eastern_date, next_quarter

# 52 weeks, so that the estimate falls on the same weekday. It may fall on a holiday: it is not
# moved, since it is usually right only within a week.
A_YEAR = timedelta(days=364)
# From when on its last two transcripts and its last release come before older work. A week more
# than the preparation page lists: the day's requests must reach every Company first.
EXPECTED_DAYS_AHEAD = 21
# How many days after the newest announcement the next one can come: about a quarter, with room for
# a late one. When a Company moved its fiscal year, the same quarter of last year falls elsewhere.
DAYS_BETWEEN = range(60, 151)
# How long a Company is still expected after its estimated day has passed.
DAYS_OVERDUE = 14


@dataclass(frozen=True)
class Estimate:
    """The day a Company's next quarter is expected on."""

    fiscal_quarter: FiscalQuarter
    # When the same quarter was announced a year ago, in US Eastern time.
    last_year_on: date

    @property
    def expected_on(self) -> date:
        return self.last_year_on + A_YEAR

    def days_until(self, today: date) -> int:
        """Negative once the day has passed."""
        return (self.expected_on - today).days

    def is_within(self, days_ahead: int, today: date) -> bool:
        """Whether the day is at most `days_ahead` ahead or DAYS_OVERDUE past."""
        return -DAYS_OVERDUE <= self.days_until(today) <= days_ahead


def estimate_next(announcements: Sequence[Announcement]) -> Estimate | None:
    """The estimate for the quarter after the newest of one Company's `announcements`. None without
    a release for the same quarter a year ago: a quarter without one is dated by its 10-Q or 10-K,
    and how long after the news that came is not known. None also when the day would not lie
    about a quarter after the newest announcement."""
    if not announcements:
        return None
    newest = max(announcements, key=lambda a: a.fiscal_quarter)
    coming = next_quarter(newest.fiscal_quarter)
    a_year_ago = f"{int(coming[:4]) - 1}{coming[4:]}"
    for announcement in announcements:
        if announcement.fiscal_quarter == a_year_ago and announcement.release_text.strip():
            estimate = Estimate(coming, eastern_date(announcement.announced_at))
            days = (estimate.expected_on - eastern_date(newest.announced_at)).days
            return estimate if days in DAYS_BETWEEN else None
    return None
