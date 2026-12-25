"""What the developer expected of an Earnings Call, written down before it was announced, and
which of the entries counts. Entries are only ever added."""

import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from typing import Annotated

import psycopg
from psycopg.rows import dict_row
from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from earnings_signals import store
from earnings_signals.calls import (
    EASTERN,
    Announcement,
    EpsResult,
    FiscalQuarter,
    eastern_date,
    previous_quarter,
)
from earnings_signals.coming_calls import DAYS_AHEAD
from earnings_signals.estimates import estimate_next
from earnings_signals.groups import Group, group_of
from earnings_signals.listed_calls import ListedCall, find_readings, listed_calls
from earnings_signals.published import stored_eps_results
from earnings_signals.readings import find_announcements
from earnings_signals.returns import MARKET_CLOSE
from earnings_signals.trading_cost import POSITION_USD
from stock_agent import db
from stock_agent.facts import Ticker
from stock_agent.passing import Failure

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


class ExpectedCall(BaseModel):
    """One call that something was expected of."""

    ticker: Ticker
    name: str
    group: Group
    fiscal_quarter: FiscalQuarter
    entries: list[JudgedExpectation] = Field(description="Every entry, the last written first.")
    call: ListedCall | None = Field(
        description="What came: the call with its release and the share's reaction. Null until "
        "its announcement is stored, which is often days after the event."
    )


class ExpectationLog(BaseModel):
    calls: list[ExpectedCall] = Field(
        description="Those not announced yet first, then the newest announcement first."
    )


class NotComing(Exception):
    """Nothing can be written down for this call; the message says why."""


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


def add_expectation(conn: psycopg.Connection, new: NewExpectation, now: datetime) -> ExpectedCall:
    """Add an entry for a call on the preparation page. Raises NotComing, Failure and
    psycopg.Error."""
    ticker, quarter = new.ticker, new.fiscal_quarter
    if not _has_table(conn):
        raise Failure("the log has no table yet; run `uv run signals-update`, which makes it")
    company = db.find_company(conn, ticker)
    if group_of(ticker) is None or company is None:
        raise NotComing(f"{ticker} is not a Company of either group")
    announcements = find_announcements(conn, ticker)
    if any(a.fiscal_quarter == quarter for a in announcements):
        raise NotComing(f"{ticker} has announced {quarter} already, so nothing was written down")
    estimate = estimate_next(announcements)
    if (
        estimate is None
        or estimate.fiscal_quarter != quarter
        or not estimate.is_within(DAYS_AHEAD, eastern_date(now))
    ):
        raise NotComing(
            f"{ticker} {quarter} is not among the coming calls, so nothing was written down"
        )
    save_expectation(conn, company.cik, new, now)
    [expected] = [
        call for call in find_expectations(conn, [ticker]).calls if call.fiscal_quarter == quarter
    ]
    return expected


def save_expectation(
    conn: psycopg.Connection, cik: int, new: NewExpectation, written_at: datetime
) -> None:
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO earnings.expectations
                (cik, fiscal_quarter, results, next_outlook, confidence, note, written_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                cik,
                new.fiscal_quarter,
                new.results,
                new.next_outlook,
                new.confidence,
                new.note,
                written_at,
            ),
        )


def find_expectations(conn: psycopg.Connection, tickers: list[str] | None = None) -> ExpectationLog:
    """Every entry, of `tickers` or of all Companies, beside what came. Raises Failure and
    psycopg.Error."""
    written = _entries(conn, tickers)
    came = _announced_calls(conn, set(written))
    calls = []
    for ticker in {ticker for ticker, _ in written}:
        # A Company taken out of the groups since: its calls are shown nowhere.
        if (group := group_of(ticker)) is None:
            continue
        company = db.find_company(conn, ticker)
        announcements = {a.fiscal_quarter: a for a in find_announcements(conn, ticker)}
        results = stored_eps_results(conn, ticker)
        for quarter, entries in ((q, e) for (t, q), e in written.items() if t == ticker):
            announcement = announcements.get(quarter)
            result = _result_of(quarter, announcements, results)
            calls.append(
                ExpectedCall(
                    ticker=ticker,
                    name=ticker if company is None else company.name,
                    group=group,
                    fiscal_quarter=quarter,
                    entries=judge(entries, announcement, result),
                    call=came.get((ticker, quarter)),
                )
            )
    return ExpectationLog(calls=sorted(calls, key=_rank))


def _rank(expected: ExpectedCall) -> tuple[bool, float, str]:
    announced_at = None if expected.call is None else expected.call.announced_at
    moment = expected.entries[0].written_at if announced_at is None else announced_at
    return expected.call is not None, -moment.timestamp(), expected.ticker


def _entries(
    conn: psycopg.Connection, tickers: list[str] | None
) -> dict[store.CallKey, list[WrittenExpectation]]:
    if not _has_table(conn):
        return {}
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT c.ticker, e.fiscal_quarter, e.results, e.next_outlook, e.confidence, e.note,
                   e.written_at
            FROM earnings.expectations e JOIN companies c USING (cik)
            WHERE %(tickers)s::text[] IS NULL OR c.ticker = ANY(%(tickers)s)
            ORDER BY e.id
            """,
            {"tickers": tickers},
        ).fetchall()
    found: defaultdict[store.CallKey, list[WrittenExpectation]] = defaultdict(list)
    for row in rows:
        found[row["ticker"], row["fiscal_quarter"]].append(WrittenExpectation.model_validate(row))
    return found


def _announced_calls(
    conn: psycopg.Connection, keys: set[store.CallKey]
) -> dict[store.CallKey, ListedCall]:
    tickers = sorted({ticker for ticker, _ in keys if group_of(ticker) is not None})
    found = find_readings(conn, tickers)
    rows = [
        row
        for row in found.rows
        if (row.ticker, row.fiscal_quarter) in keys and row.announced_at is not None
    ]
    return {
        (call.ticker, call.fiscal_quarter): call
        for call in listed_calls(conn, found, rows, POSITION_USD)
    }


def _result_of(
    quarter: FiscalQuarter,
    announcements: dict[FiscalQuarter, Announcement],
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


def _has_table(conn: psycopg.Connection) -> bool:
    """False in a database whose schema the next Ingestion has yet to bring up to date."""
    row = conn.execute("SELECT to_regclass('earnings.expectations') IS NOT NULL").fetchone()
    return row == (True,)
