"""What the developer expected of an Earnings Call, written down before it was announced, and
which of the entries counts. Entries are only ever added."""

import unicodedata
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from earnings_signals.calls import (
    EASTERN,
    Announcement,
    EpsResult,
    FiscalQuarter,
    previous_quarter,
)
from earnings_signals.returns import MARKET_CLOSE
from stock_agent.facts import Ticker

# The table has the same limit.
MAX_NOTE_LENGTH = 500
A_QUARTER = timedelta(days=91)
# The source gives a month's last day, up to a week off the Period End, and the end of a quarter
# not announced yet is itself an estimate. Two quarters are never this close.
SAME_PERIOD = timedelta(days=20)


class ResultsExpected(StrEnum):
    """The coming results against the Company's own outlook for the quarter."""

    ABOVE = "above"
    WITHIN = "within"
    BELOW = "below"
    # The Company gave none to compare with.
    NO_OUTLOOK = "no_outlook"


class NextOutlook(StrEnum):
    """The tone of the outlook the Company will give for the time after."""

    BETTER = "better"
    SAME = "same"
    WORSE = "worse"


class Confidence(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class EntryStanding(StrEnum):
    COUNTS = "counts"
    # Why it does not:
    REPLACED = "replaced"
    LATE = "late"
    NOT_KNOWN = "not_known"


def _printable(text: str) -> str:
    # Postgres cannot store a NUL, and the others have no place in a note.
    if any(unicodedata.category(c) == "Cc" and c not in "\n\t" for c in text):
        raise ValueError("the note holds a control character")
    return text


class Expectation(BaseModel):
    results: ResultsExpected = Field(
        description="The results against the Company's own outlook for the quarter; `no_outlook`: "
        "it gave none."
    )
    next_outlook: NextOutlook = Field(description="The tone of the new outlook.")
    confidence: Confidence = Field(description="How sure the writer is.")
    note: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=MAX_NOTE_LENGTH),
        AfterValidator(_printable),
    ] = ""


class NewExpectation(Expectation):
    """An entry to add. It has no time: the server's clock gives it one."""

    model_config = ConfigDict(extra="forbid")

    ticker: Ticker
    fiscal_quarter: FiscalQuarter


class WrittenExpectation(Expectation):
    written_at: AwareDatetime = Field(description="By the server's clock.")


class JudgedExpectation(WrittenExpectation):
    standing: EntryStanding = Field(
        description="`counts`: the last one written before the results were out, as far as is "
        "known now. `replaced`: a later one counts. `late`: the results may have been out. "
        "`not_known`: the call is dated only by its 10-Q or 10-K, which can come weeks after the "
        "results."
    )


def judge(
    entries: Sequence[WrittenExpectation],
    announcement: Announcement | None,
    result: EpsResult | None,
) -> list[JudgedExpectation]:
    """The entries of one call, given in the order they were stored, with what each is worth; the
    last one first. `announcement` and `result` are what is stored of the call now, so an entry
    can turn out late days after it was written."""
    out_by = _out_by(announcement, result)
    is_dated = announcement is None or result is not None or bool(announcement.release_text.strip())
    judged: list[JudgedExpectation] = []
    has_last = False
    for entry in sorted(entries, key=lambda entry: entry.written_at)[::-1]:
        if out_by is not None and entry.written_at >= out_by:
            standing = EntryStanding.LATE
        elif not is_dated:
            standing = EntryStanding.NOT_KNOWN
        elif has_last:
            standing = EntryStanding.REPLACED
        else:
            standing, has_last = EntryStanding.COUNTS, True
        judged.append(JudgedExpectation(**entry.model_dump(), standing=standing))
    return judged


def _out_by(announcement: Announcement | None, result: EpsResult | None) -> datetime | None:
    """The first moment at which the results may have been out."""
    moments = [] if announcement is None else [announcement.announced_at]
    if result is not None:
        # The source gives a day, and at most on which side of the trading hours.
        earliest = MARKET_CLOSE if result.report_time == "post-market" else time(0)
        moments.append(datetime.combine(result.reported_on, earliest, EASTERN))
    return min(moments, default=None)


def result_of(
    quarter: FiscalQuarter,
    announcements: Mapping[FiscalQuarter, Announcement],
    results: Sequence[EpsResult],
) -> EpsResult | None:
    """What the source gives for the quarter. Found by the end of its period: before the
    announcement is stored there is no other date to go by."""
    period_end: date | None = None
    if (own := announcements.get(quarter)) is not None:
        period_end = own.period_end
    elif (before := announcements.get(previous_quarter(quarter))) is not None:
        period_end = before.period_end + A_QUARTER
    if period_end is None:
        return None
    near = [r for r in results if abs(r.period_end - period_end) <= SAME_PERIOD]
    return min(near, key=lambda r: abs(r.period_end - period_end), default=None)
