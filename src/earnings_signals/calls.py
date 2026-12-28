"""An Earnings Call and the published numbers around it: what Ingestion stores and the
reading and the validation use."""

from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, StringConstraints

from stock_agent.facts import Ticker

# As the Company names its quarter: NVIDIA's quarter ended 2026-10-25 is "2027Q3". Text order
# is time order.
FiscalQuarter = Annotated[str, StringConstraints(pattern=r"^\d{4}Q[1-4]$")]


def previous_quarter(quarter: FiscalQuarter) -> FiscalQuarter:
    year, number = int(quarter[:4]), int(quarter[-1])
    return f"{year - 1}Q4" if number == 1 else f"{year}Q{number - 1}"


def next_quarter(quarter: FiscalQuarter) -> FiscalQuarter:
    year, number = int(quarter[:4]), int(quarter[-1])
    return f"{year + 1}Q1" if number == 4 else f"{year}Q{number + 1}"


# The clock of the exchanges, the SEC and the Companies' announcements.
EASTERN = ZoneInfo("America/New_York")
# Where the developer who runs the commands lives.
TAIWAN = ZoneInfo("Asia/Taipei")


def eastern_date(moment: datetime) -> date:
    """The day it is in US Eastern time at `moment`, whatever zone it is given in."""
    return moment.astimezone(EASTERN).date()


class Turn(BaseModel):
    """What one speaker said before the next one spoke."""

    speaker: str
    title: str
    text: str


class Transcript(BaseModel):
    """One Earnings Call, word for word."""

    ticker: Ticker
    fiscal_quarter: FiscalQuarter
    turns: list[Turn]

    @property
    def text(self) -> str:
        return "\n\n".join(f"{turn.speaker} ({turn.title}): {turn.text}" for turn in self.turns)


class Announcement(BaseModel):
    """One Earnings Release, as the Company sent it to the SEC."""

    ticker: Ticker
    fiscal_quarter: FiscalQuarter
    period_end: date
    # When the SEC accepted the 8-K: the earliest moment the release was certainly public.
    announced_at: AwareDatetime
    accession_number: str
    release_text: str


class EpsResult(BaseModel):
    """Earnings per share against the analysts' estimate for one quarter."""

    ticker: Ticker
    # As the source gives it: a month's last day, up to a week off the Company's Period End.
    period_end: date
    reported_on: date
    report_time: Literal["pre-market", "post-market"] | None
    reported_eps: Decimal | None
    estimated_eps: Decimal | None

    @property
    def numbers(self) -> tuple[Decimal, Decimal] | None:
        """The reported and the estimated EPS, or None when either is missing."""
        if self.reported_eps is None or self.estimated_eps is None:
            return None
        return self.reported_eps, self.estimated_eps


class EpsAgainstEstimate(BaseModel):
    reported: Decimal
    estimated: Decimal


# So long that one report the source lacks before a late annual one, about 202 days, is no gap. Set
# on 2026-12-28: S was Sprint's ticker until 2020 and is SentinelOne's now, a year apart.
MAX_DAYS_BETWEEN_REPORTS = 270


def present_company_since(reported: Iterable[date]) -> date | None:
    """The first of a ticker's report days that is the present Company's: the one after the last
    gap of more than MAX_DAYS_BETWEEN_REPORTS. A source files the results of a Company that had the
    ticker before under it too. None without any."""
    days = sorted(reported)
    after_gaps = [
        day for before, day in pairwise(days) if (day - before).days > MAX_DAYS_BETWEEN_REPORTS
    ]
    return after_gaps[-1] if after_gaps else min(days, default=None)


def of_present_company(results: Sequence[EpsResult]) -> list[EpsResult]:
    """One ticker's results without those of a Company that had it before."""
    since = present_company_since(result.reported_on for result in results)
    return [result for result in results if since is not None and result.reported_on >= since]


# A source dates a report by its own clock, so it can be a day or two off the SEC's.
EPS_MATCH_DAYS = 3


def matching_result(results: Iterable[EpsResult], announced_on: date) -> EpsResult | None:
    """The EPS result with both numbers reported nearest the announcement, or None when none is
    near enough."""

    def distance(result: EpsResult) -> timedelta:
        return abs(result.reported_on - announced_on)

    near = [
        result
        for result in results
        if result.numbers is not None and distance(result) <= timedelta(days=EPS_MATCH_DAYS)
    ]
    return min(near, key=distance, default=None)


def reported_earlier(result: EpsResult | None, announced_on: date) -> bool:
    """Whether the results were reported on an earlier day than the SEC accepted the release, so
    that a reaction measured from the SEC's time may start after the news."""
    return result is not None and result.reported_on < announced_on


class StoredCall(BaseModel):
    """What the store holds about one Earnings Call, for a list."""

    ticker: Ticker
    fiscal_quarter: FiscalQuarter
    announced_at: datetime | None
    has_transcript: bool
    has_reading: bool
