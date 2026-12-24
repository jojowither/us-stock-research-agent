"""An Earnings Call and the published numbers around it: what Ingestion stores and the
reading and the validation use."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, StringConstraints

from stock_agent.facts import Ticker

# As the Company names its quarter: NVIDIA's quarter ended 2026-10-25 is "2027Q3". Text order
# is time order.
FiscalQuarter = Annotated[str, StringConstraints(pattern=r"^\d{4}Q[1-4]$")]


def previous_quarter(quarter: FiscalQuarter) -> FiscalQuarter:
    year, number = int(quarter[:4]), int(quarter[-1])
    return f"{year - 1}Q4" if number == 1 else f"{year}Q{number - 1}"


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


class StoredCall(BaseModel):
    """What the store holds about one Earnings Call, for a list."""

    ticker: Ticker
    fiscal_quarter: FiscalQuarter
    announced_at: datetime | None
    has_transcript: bool
    has_reading: bool
