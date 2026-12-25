"""The API's earnings signals endpoints: stored Call Readings and the Validation Report, read
from Postgres without calling a model."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, ValidationError

from earnings_signals import store
from earnings_signals.call_state import (
    CallState,
    TranscriptRequests,
    transcript_requests,
    unread_state,
)
from earnings_signals.calls import Announcement, FiscalQuarter, previous_quarter
from earnings_signals.groups import Group, companies, group_of, industry_of
from earnings_signals.published import PublishedNumbers, published_numbers
from earnings_signals.readings import find_announcements, find_transcript, instructions_hash
from earnings_signals.release_numbers import ReleaseNumbers, release_numbers
from earnings_signals.release_reading import ReleaseReading, current_reading
from earnings_signals.returns import is_in_time
from earnings_signals.signals import (
    FLAG_SCORE,
    VALIDATED_MODEL,
    WEIGHTS,
    CallReading,
    CallSignal,
    Guidance,
    SignalKind,
    caution_score,
    is_flagged,
)
from earnings_signals.trading_cost import POSITION_USD
from earnings_signals.validation_report import ValidationReport
from earnings_signals.waveform import CallShape, call_shape
from stock_agent import db
from stock_agent.error_text import first_line
from stock_agent.facts import Ticker
from stock_agent.passing import Failure

NO_TABLES = (
    "no earnings data is stored yet; run `uv run signals-ingest-announcements`, "
    "`uv run signals-ingest-calls`, then `uv run signals-read`"
)
NO_GROUP = "this Company is in neither group, so its calls are not read"
NO_REPORT = "no validation has been computed yet; run `uv run signals-validate`"
OLD_READINGS = (
    "this Company's readings were made in an older format; run `uv run signals-read --redo`"
)
OLD_REPORT = "the latest validation was computed in an older format; run `uv run signals-validate`"
UNAVAILABLE: dict[int | str, dict[str, Any]] = {
    503: {"description": "The earnings data cannot be read; `detail` says why."}
}

PositionUsd = Annotated[
    int, Query(ge=10_000, le=10_000_000, description="The position the Trading Cost is for.")
]


IN_TIME = (
    "Whether the reading was stored before the deadline, as the validation decides it; false: a "
    "backtest. Null when the call has no reading or no known deadline."
)


class Quarters(StrEnum):
    """Which of the group's calls are listed."""

    # Each Company's newest call, read or not.
    NEWEST = "newest"
    # Every read call, of any Fiscal Quarter.
    READ = "read"
    # Those of them that are flagged.
    FLAGGED = "flagged"


class ReadCall(BaseModel):
    """One Earnings Call with its Call Reading and Caution Score."""

    ticker: Ticker
    name: str
    industry: str
    group: Group
    fiscal_quarter: FiscalQuarter
    announced_at: datetime | None = Field(
        description="When the Earnings Release was public; null when none is stored."
    )
    caution_score: int
    flagged: bool
    signals: list[CallSignal]
    had_previous_call: bool
    had_release: bool
    release_guidance: Guidance = Field(
        description="What the Earnings Release does to the Company's own outlook. `none`: it gives "
        "no outlook, or only a first one for a new period, or the call was read without it."
    )
    earlier_outlook_asked: bool = Field(
        description="Whether the reading looked for the outlook before a guidance cut. False for "
        "one made before that was asked, whose signals then lack it without it being missing."
    )
    read_at: datetime = Field(description="Reading a call again moves it.")
    model: str
    instructions_hash: str = Field(description="Changes with the reading instructions.")


class CompanyCall(ReadCall):
    """A read call with the published numbers around it."""

    in_time: bool | None = Field(description=IN_TIME)
    published: PublishedNumbers
    release: ReleaseNumbers


class ListedCall(BaseModel):
    """One call of the list, read or not."""

    ticker: Ticker
    name: str
    industry: str
    group: Group
    fiscal_quarter: FiscalQuarter
    announced_at: datetime | None = Field(
        description="When the Earnings Release was public; null when none is stored, which only "
        "a read call can lack."
    )
    state: CallState = Field(
        description="Whether the call is read, and otherwise what it waits for. `older_format`: "
        "its reading must be made again. `left_out`: it is read only when its quarter is named."
    )
    caution_score: int | None = Field(description="Null, never 0, unless `state` is `read`.")
    flagged: bool | None = Field(description="Null unless `state` is `read`.")
    signals: list[CallSignal] | None = Field(description="Null unless `state` is `read`.")
    read_at: datetime | None = Field(
        description="Null unless `state` is `read`. Reading a call again moves it."
    )
    in_time: bool | None = Field(description=IN_TIME)
    model: str | None = Field(description="Null unless `state` is `read`.")
    instructions_hash: str | None = Field(
        description="Null unless `state` is `read`. Changes with the reading instructions."
    )
    previous_score: int | None = Field(
        description="The previous fiscal quarter's Caution Score; null when that quarter has no "
        "readable Call Reading."
    )
    previous_flagged: bool | None = Field(description="Null when `previous_score` is.")
    transcript_requests: TranscriptRequests
    published: PublishedNumbers
    release: ReleaseNumbers


class IndustryProgress(BaseModel):
    industry: str
    companies: int
    unread: int = Field(description="Companies whose newest call has no Call Reading yet.")
    unannounced: list[Ticker] = Field(description="Companies without any stored announcement.")


class LatestCalls(BaseModel):
    group: Group
    quarters: Quarters = Field(description="Which calls `calls` holds.")
    industries: list[IndustryProgress]
    flag_score: int = Field(description="The Caution Score from which a Company is flagged.")
    weights: dict[SignalKind, int]
    looked_for: list[SignalKind] = Field(
        description="The kinds of signal every reading looks for, found or not."
    )
    hand_check: store.HandCheck | None = Field(
        description="What a person found missing in the readings that the validated model made "
        "under the current instructions; null: not measured."
    )
    unreadable: int = Field(description="Readings left out: made in an older format.")
    calls: list[ListedCall] = Field(
        description="The calls `quarters` names, newest announcement first; one without an "
        "announcement comes last. Only `newest` holds unread calls, one for each Company."
    )


@contextmanager
def _earnings_tables(database_url: str) -> Iterator[psycopg.Connection]:
    """A connection to a database that has the earnings tables; any reason it cannot be read
    is a 503."""
    try:
        with db.connect(database_url) as conn:
            if not store.is_ready(conn):
                raise HTTPException(503, NO_TABLES)
            yield conn
    except (db.DatabaseUnreachable, Failure) as error:
        raise HTTPException(503, str(error)) from error
    except psycopg.Error as error:
        detail = f"the database is reachable but could not be read ({first_line(error)})"
        raise HTTPException(503, detail) from error


@dataclass(frozen=True)
class StoredReadings:
    """What a query for some Companies' readings found."""

    calls: list[ReadCall]
    # Those of `calls`, by the Company's current ticker.
    readings: dict[tuple[Ticker, FiscalQuarter], CallReading]
    # Every quarter that is announced or read.
    rows: list[store.QuarterRow]
    # The Company of each reading whose stored shape is not this version's.
    unreadable: list[Ticker]
    # Each Company's newest quarter, read or not, so that no older one passes for it.
    newest: dict[Ticker, store.QuarterRow]
    # The Companies with at least one stored announcement.
    announced: set[Ticker]


def _find_readings(conn: psycopg.Connection, tickers: list[str]) -> StoredReadings:
    """Every read call of `tickers`, by ticker, newest quarter first."""
    rows = store.announced_or_read_quarters(conn, tickers)
    found = StoredReadings([], {}, rows, [], {}, set())
    for row in rows:
        found.newest.setdefault(row.ticker, row)
        if row.announced_at is not None:
            found.announced.add(row.ticker)
        if row.reading is None or row.read_at is None:
            continue
        try:
            reading = CallReading.model_validate(row.reading)
        except ValidationError:
            found.unreadable.append(row.ticker)
        else:
            found.calls.append(_read_call(row, row.read_at, reading))
            found.readings[row.ticker, reading.fiscal_quarter] = reading
    return found


def _chosen(found: StoredReadings, quarters: Quarters) -> list[store.QuarterRow]:
    if quarters is Quarters.NEWEST:
        return list(found.newest.values())
    listed = {
        (call.ticker, call.fiscal_quarter)
        for call in found.calls
        if call.flagged or quarters is Quarters.READ
    }
    return [row for row in found.rows if (row.ticker, row.fiscal_quarter) in listed]


def _listed_calls(
    conn: psycopg.Connection,
    found: StoredReadings,
    group: Group,
    quarters: Quarters,
    position_usd: int,
) -> list[ListedCall]:
    read = {(call.ticker, call.fiscal_quarter): call for call in found.calls}
    rows = _chosen(found, quarters)
    companies = {ticker: _company(conn, ticker) for ticker in {row.ticker for row in rows}}
    announced = [
        announcement
        for row in rows
        if (announcement := companies[row.ticker].announcement(row.fiscal_quarter)) is not None
    ]
    numbers = published_numbers(conn, announced, position_usd)
    now = datetime.now(UTC)
    listed = []
    for row in rows:
        ticker, quarter = row.ticker, row.fiscal_quarter
        company, call = companies[ticker], read.get((ticker, quarter))
        history = store.request_history(conn, ticker)
        announcement = company.announcement(quarter)
        if call is not None:
            state = CallState.READ
        elif row.reading is not None:
            state = CallState.OLDER_FORMAT
        elif announcement is None:
            raise ValueError(f"{ticker} {quarter} is neither announced nor read")
        else:
            state = unread_state(
                announcement,
                [a.fiscal_quarter for a in company.announcements],
                store.transcript_checks(conn, ticker),
                history,
                group,
                now,
            )
        previous = read.get((ticker, previous_quarter(quarter)))
        published = numbers.get((ticker, quarter), PublishedNumbers())
        listed.append(
            ListedCall(
                ticker=ticker,
                name=row.name,
                industry=industry_of(ticker) or "",
                group=group,
                fiscal_quarter=quarter,
                announced_at=row.announced_at,
                state=state,
                caution_score=None if call is None else call.caution_score,
                flagged=None if call is None else call.flagged,
                signals=None if call is None else call.signals,
                read_at=None if call is None else call.read_at,
                in_time=None if call is None else _in_time(call, published),
                model=None if call is None else call.model,
                instructions_hash=None if call is None else call.instructions_hash,
                previous_score=None if previous is None else previous.caution_score,
                previous_flagged=None if previous is None else previous.flagged,
                transcript_requests=transcript_requests(history, quarter),
                published=published,
                release=company.release_numbers(
                    quarter, found.readings.get((ticker, quarter)), published
                ),
            )
        )
    return sorted(listed, key=_rank)


@dataclass(frozen=True)
class _Company:
    """What is stored of one Company besides its Call Readings."""

    # Oldest first.
    announcements: list[Announcement]
    release_readings: dict[FiscalQuarter, ReleaseReading | None]

    def announcement(self, quarter: FiscalQuarter) -> Announcement | None:
        return next((a for a in self.announcements if a.fiscal_quarter == quarter), None)

    def release_numbers(
        self, quarter: FiscalQuarter, call: CallReading | None, published: PublishedNumbers
    ) -> ReleaseNumbers:
        """What is known of the quarter's release; `call` is None when it is not read."""
        announcement = self.announcement(quarter)
        accession = None if announcement is None else announcement.accession_number
        # Read without the release, or with one replaced since, it says nothing of this one; the
        # validation leaves such a call out.
        is_of_it = call is not None and call.had_release and call.release_accession == accession
        return release_numbers(
            current_reading(self.release_readings.get(quarter), accession),
            call.release_guidance if call is not None and is_of_it else None,
            None if published.eps is None else published.eps.reported,
        )


def _company(conn: psycopg.Connection, ticker: Ticker) -> _Company:
    return _Company(find_announcements(conn, ticker), store.find_release_readings(conn, ticker))


def _in_time(call: ReadCall, published: PublishedNumbers) -> bool | None:
    if call.announced_at is None or published.entry_day is None:
        return None
    return is_in_time(call.read_at, call.announced_at, published.entry_day)


def _read_call(row: store.QuarterRow, read_at: datetime, reading: CallReading) -> ReadCall:
    # The Company's current ticker; the reading keeps the one it was made under.
    ticker = row.ticker
    group, industry = group_of(ticker), industry_of(ticker)
    if group is None or industry is None:
        raise ValueError(f"{ticker} is in no group")
    return ReadCall(
        ticker=ticker,
        name=row.name,
        industry=industry,
        group=group,
        fiscal_quarter=reading.fiscal_quarter,
        announced_at=row.announced_at,
        caution_score=caution_score(reading),
        flagged=is_flagged(reading),
        signals=reading.signals,
        had_previous_call=reading.had_previous_call,
        had_release=reading.had_release,
        release_guidance=reading.release_guidance,
        earlier_outlook_asked=all(
            "earlier_outlook" in signal.model_fields_set for signal in reading.signals
        ),
        read_at=read_at,
        model=reading.model,
        instructions_hash=reading.instructions_hash,
    )


def _rank(call: ListedCall) -> tuple[float, float, str]:
    """Newest announcement first, then highest score and the unread after the read; a call with
    no announcement comes last."""
    announced = float("-inf") if call.announced_at is None else call.announced_at.timestamp()
    score = float("-inf") if call.caution_score is None else call.caution_score
    return -announced, -score, call.ticker


def _progress(tickers: list[str], read: set[str], announced: set[str]) -> list[IndustryProgress]:
    by_industry: dict[str, list[str]] = {}
    for ticker in tickers:
        by_industry.setdefault(industry_of(ticker) or "", []).append(ticker)
    return [
        IndustryProgress(
            industry=industry,
            companies=len(members),
            unread=len(set(members) - read),
            unannounced=[ticker for ticker in members if ticker not in announced],
        )
        for industry, members in by_industry.items()
    ]


def signals_router(database_url: str) -> APIRouter:
    router = APIRouter(prefix="/signals", tags=["earnings signals"], responses=UNAVAILABLE)

    @router.get("/calls")
    def latest_calls(
        group: Group,
        position_usd: PositionUsd = POSITION_USD,
        quarters: Annotated[
            Quarters,
            Query(
                description="Each Company's newest call, read or not; or every stored quarter "
                "that is read, or that is flagged."
            ),
        ] = Quarters.NEWEST,
    ) -> LatestCalls:
        """Calls of the group with the published numbers around each."""
        tickers = companies(group)
        with _earnings_tables(database_url) as conn:
            found = _find_readings(conn, tickers)
            calls = _listed_calls(conn, found, group, quarters, position_usd)
            hand_check = store.find_hand_check(conn, VALIDATED_MODEL, instructions_hash())
        # Of the newest calls, whichever are listed. One in an older format was read too.
        read = {ticker for ticker, row in found.newest.items() if row.reading is not None}
        return LatestCalls(
            group=group,
            quarters=quarters,
            industries=_progress(tickers, read, found.announced),
            flag_score=FLAG_SCORE,
            weights=WEIGHTS,
            looked_for=list(SignalKind),
            hand_check=hand_check,
            unreadable=len(found.unreadable),
            calls=calls,
        )

    @router.get(
        "/calls/{ticker}", responses={404: {"description": "The Company's calls are not read."}}
    )
    def company_calls(ticker: str, position_usd: PositionUsd = POSITION_USD) -> list[CompanyCall]:
        """One Company's read calls with the published numbers around each, newest first; empty
        when none has been read yet."""
        ticker = ticker.upper()
        if group_of(ticker) is None:
            raise HTTPException(404, NO_GROUP)
        with _earnings_tables(database_url) as conn:
            found = _find_readings(conn, [ticker])
            company = _company(conn, ticker)
            numbers = published_numbers(conn, company.announcements, position_usd)
        if found.unreadable and not found.calls:
            raise HTTPException(503, OLD_READINGS)
        calls = []
        for call in found.calls:
            published = numbers.get((ticker, call.fiscal_quarter), PublishedNumbers())
            calls.append(
                CompanyCall(
                    **call.model_dump(),
                    in_time=_in_time(call, published),
                    published=published,
                    release=company.release_numbers(
                        call.fiscal_quarter,
                        found.readings[ticker, call.fiscal_quarter],
                        published,
                    ),
                )
            )
        return calls

    @router.get(
        "/calls/{ticker}/{fiscal_quarter}/shape",
        responses={404: {"description": "No transcript, or a Company in neither group."}},
    )
    def shape_of_call(ticker: str, fiscal_quarter: FiscalQuarter) -> CallShape:
        """The shape of one call's text, for a waveform: height is how long the sentences are,
        shade is whether somebody speaks at length, and a mark is a new warning. It is drawn from
        the stored transcript, not from sound, and holds none of its words. Without a Call
        Reading, or with one in an older format, nothing is marked."""
        ticker = ticker.upper()
        if group_of(ticker) is None:
            raise HTTPException(404, NO_GROUP)
        with _earnings_tables(database_url) as conn:
            transcript = find_transcript(conn, ticker, fiscal_quarter)
            read = _find_readings(conn, [ticker]).calls
        if transcript is None:
            raise HTTPException(404, f"no transcript of {ticker}'s {fiscal_quarter} call is stored")
        signals = [
            s for call in read if call.fiscal_quarter == fiscal_quarter for s in call.signals
        ]
        return call_shape(transcript.turns, signals)

    @router.get("/validation", responses={404: {"description": "No validation computed yet."}})
    def validation() -> ValidationReport:
        """The latest Validation Report."""
        with _earnings_tables(database_url) as conn:
            try:
                report = store.latest_report(conn)
            except ValidationError as error:
                raise HTTPException(503, OLD_REPORT) from error
        if report is None:
            raise HTTPException(404, NO_REPORT)
        return report

    return router
