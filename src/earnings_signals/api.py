"""The API's earnings signals endpoints: stored Call Readings and the Validation Report, read
from Postgres without calling a model."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, ValidationError

from earnings_signals import store
from earnings_signals.call_state import CallState, unread_state
from earnings_signals.calls import FiscalQuarter, previous_quarter
from earnings_signals.groups import Group, companies, group_of, industry_of
from earnings_signals.published import PublishedNumbers, published_numbers
from earnings_signals.readings import find_announcements, find_transcript
from earnings_signals.signals import (
    FLAG_SCORE,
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


class CompanyCall(ReadCall):
    """A read call with the published numbers around it."""

    published: PublishedNumbers


class ListedCall(BaseModel):
    """A Company's newest call, read or not."""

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
    previous_score: int | None = Field(
        description="The previous fiscal quarter's Caution Score; null when that quarter has no "
        "readable Call Reading."
    )
    published: PublishedNumbers


class IndustryProgress(BaseModel):
    industry: str
    companies: int
    unread: int = Field(description="Companies whose newest call has no Call Reading yet.")
    unannounced: list[Ticker] = Field(description="Companies without any stored announcement.")


class LatestCalls(BaseModel):
    group: Group
    industries: list[IndustryProgress]
    flag_score: int = Field(description="The Caution Score from which a Company is flagged.")
    weights: dict[SignalKind, int]
    unreadable: int = Field(description="Readings left out: made in an older format.")
    calls: list[ListedCall] = Field(
        description="Each Company's newest call, read or not, newest announcement first; one "
        "without an announcement comes last."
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
    # The Company of each reading whose stored shape is not this version's.
    unreadable: list[Ticker]
    # Each Company's newest quarter, read or not, so that no older one passes for it.
    newest: dict[Ticker, store.QuarterRow]
    # The Companies with at least one stored announcement.
    announced: set[Ticker]


def _find_readings(conn: psycopg.Connection, tickers: list[str]) -> StoredReadings:
    """Every read call of `tickers`, by ticker, newest quarter first."""
    found = StoredReadings([], [], {}, set())
    for row in store.announced_or_read_quarters(conn, tickers):
        found.newest.setdefault(row.ticker, row)
        if row.announced_at is not None:
            found.announced.add(row.ticker)
        if row.reading is None:
            continue
        try:
            reading = CallReading.model_validate(row.reading)
        except ValidationError:
            found.unreadable.append(row.ticker)
        else:
            found.calls.append(_read_call(row.ticker, row.name, row.announced_at, reading))
    return found


def _listed_calls(
    conn: psycopg.Connection, found: StoredReadings, group: Group, position_usd: int
) -> list[ListedCall]:
    read = {(call.ticker, call.fiscal_quarter): call for call in found.calls}
    announcements = {ticker: find_announcements(conn, ticker) for ticker in found.newest}
    newest = {
        ticker: announcement
        for ticker, row in found.newest.items()
        for announcement in announcements[ticker]
        if announcement.fiscal_quarter == row.fiscal_quarter
    }
    numbers = published_numbers(conn, newest.values(), position_usd)
    now = datetime.now(UTC)
    listed = []
    for ticker, row in found.newest.items():
        call = read.get((ticker, row.fiscal_quarter))
        if call is not None:
            state = CallState.READ
        elif row.reading is not None:
            state = CallState.OLDER_FORMAT
        else:
            state = unread_state(
                newest[ticker],
                [a.fiscal_quarter for a in announcements[ticker]],
                store.transcript_checks(conn, ticker),
                group,
                now,
            )
        previous = read.get((ticker, previous_quarter(row.fiscal_quarter)))
        listed.append(
            ListedCall(
                ticker=ticker,
                name=row.name,
                industry=industry_of(ticker) or "",
                group=group,
                fiscal_quarter=row.fiscal_quarter,
                announced_at=row.announced_at,
                state=state,
                caution_score=None if call is None else call.caution_score,
                flagged=None if call is None else call.flagged,
                signals=None if call is None else call.signals,
                previous_score=None if previous is None else previous.caution_score,
                published=numbers.get((ticker, row.fiscal_quarter), PublishedNumbers()),
            )
        )
    return sorted(listed, key=_rank)


def _read_call(
    ticker: Ticker, name: str, announced_at: datetime | None, reading: CallReading
) -> ReadCall:
    # `ticker` is the Company's current one; the reading keeps the one it was made under.
    group, industry = group_of(ticker), industry_of(ticker)
    if group is None or industry is None:
        raise ValueError(f"{ticker} is in no group")
    return ReadCall(
        ticker=ticker,
        name=name,
        industry=industry,
        group=group,
        fiscal_quarter=reading.fiscal_quarter,
        announced_at=announced_at,
        caution_score=caution_score(reading),
        flagged=is_flagged(reading),
        signals=reading.signals,
        had_previous_call=reading.had_previous_call,
        had_release=reading.had_release,
        release_guidance=reading.release_guidance,
        earlier_outlook_asked=all(
            "earlier_outlook" in signal.model_fields_set for signal in reading.signals
        ),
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
    def latest_calls(group: Group, position_usd: PositionUsd = POSITION_USD) -> LatestCalls:
        """The newest call of each Company in the group, read or not, with the published numbers
        around it."""
        tickers = companies(group)
        with _earnings_tables(database_url) as conn:
            found = _find_readings(conn, tickers)
            calls = _listed_calls(conn, found, group, position_usd)
        read = {c.ticker for c in calls if c.state in (CallState.READ, CallState.OLDER_FORMAT)}
        return LatestCalls(
            group=group,
            industries=_progress(tickers, read, found.announced),
            flag_score=FLAG_SCORE,
            weights=WEIGHTS,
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
            numbers = published_numbers(conn, find_announcements(conn, ticker), position_usd)
        if found.unreadable and not found.calls:
            raise HTTPException(503, OLD_READINGS)
        return [
            CompanyCall(
                **call.model_dump(),
                published=numbers.get((ticker, call.fiscal_quarter), PublishedNumbers()),
            )
            for call in found.calls
        ]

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
