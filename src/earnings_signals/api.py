"""The API's earnings signals endpoints: stored Call Readings and the Validation Report, read
from Postgres without calling a model, and the log of what the developer expected, the one thing
that is written."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, ValidationError

from earnings_signals import store
from earnings_signals.calls import FiscalQuarter
from earnings_signals.coming_calls import ComingCalls, find_coming_calls
from earnings_signals.expectation_log import (
    ExpectationLog,
    ExpectedCall,
    NotComing,
    add_expectation,
    find_expectations,
)
from earnings_signals.expectations import NewExpectation
from earnings_signals.freshness import Freshness, find_freshness
from earnings_signals.groups import Group, companies, group_of, industry_of
from earnings_signals.hand_check import HandCheck
from earnings_signals.held_transcript import in_words
from earnings_signals.listed_calls import (
    CompanyCall,
    HeldCall,
    ListedCall,
    StoredReadings,
    call_in_time,
    find_readings,
    held_calls,
    listed_calls,
    stored_company,
)
from earnings_signals.local_only import LocalRoute
from earnings_signals.published import PublishedNumbers, published_numbers
from earnings_signals.readings import find_transcript, instructions_hash
from earnings_signals.signals import FLAG_SCORE, VALIDATED_MODEL, WEIGHTS, SignalKind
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
NO_VERDICTS = (
    "the stored transcripts have not been checked yet, so no score can be trusted; run "
    "`uv run signals-update`"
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


class Quarters(StrEnum):
    """Which of the group's calls are listed."""

    # Each Company's newest call, read or not.
    NEWEST = "newest"
    # Every read call, of any Fiscal Quarter, and those that a Held Transcript keeps from it.
    READ = "read"
    # Those of them that are flagged.
    FLAGGED = "flagged"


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
    hand_check: HandCheck | None = Field(
        description="How far a person who had not seen them agreed with the readings that the "
        "validated model made under the current instructions; null: not measured."
    )
    unreadable: int = Field(description="Readings left out: made in an older format.")
    calls: list[ListedCall] = Field(
        description="The calls `quarters` names, newest announcement first; one without an "
        "announcement comes last. `newest` holds unread calls too, one for each Company, and "
        "`read` those that a held transcript keeps from being read."
    )
    held: list[HeldCall] = Field(
        description="Every announced call of the group, of any quarter, that has no reading "
        "because its transcript is held."
    )


@contextmanager
def _earnings_tables(database_url: str) -> Iterator[psycopg.Connection]:
    """A connection to a database that has the earnings tables; any reason it cannot be read
    is a 503."""
    try:
        with db.connect(database_url) as conn:
            if not store.is_ready(conn):
                raise HTTPException(503, NO_TABLES)
            if not store.has_verdicts(conn):
                raise HTTPException(503, NO_VERDICTS)
            yield conn
    except (db.DatabaseUnreachable, Failure) as error:
        raise HTTPException(503, str(error)) from error
    except psycopg.Error as error:
        detail = f"the database is reachable but could not be read ({first_line(error)})"
        raise HTTPException(503, detail) from error


def _chosen(found: StoredReadings, quarters: Quarters) -> list[store.QuarterRow]:
    if quarters is Quarters.NEWEST:
        return list(found.newest.values())
    listed = {
        (call.ticker, call.fiscal_quarter)
        for call in found.calls
        if call.flagged or quarters is Quarters.READ
    }
    if quarters is Quarters.READ:
        listed |= found.held.keys() | found.held_previous.keys()
    return [row for row in found.rows if _key(row) in listed]


def _key(row: store.QuarterRow) -> store.CallKey:
    return row.ticker, row.fiscal_quarter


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
                "that is read or whose transcript is held, or that is flagged."
            ),
        ] = Quarters.NEWEST,
    ) -> LatestCalls:
        """Calls of the group with the published numbers around each."""
        tickers = companies(group)
        with _earnings_tables(database_url) as conn:
            found = find_readings(conn, tickers)
            calls = listed_calls(conn, found, _chosen(found, quarters), position_usd)
            hand_check = store.find_hand_check(conn, VALIDATED_MODEL, instructions_hash())
        # Of the newest calls, whichever are listed. One in an older format was read too.
        read = {row.ticker for row in found.newest.values() if _key(row) in found.chosen}
        return LatestCalls(
            group=group,
            quarters=quarters,
            industries=_progress(tickers, read, found.announced),
            flag_score=FLAG_SCORE,
            weights=WEIGHTS,
            looked_for=list(SignalKind),
            hand_check=hand_check,
            unreadable=len(found.unreadable),
            held=held_calls(found),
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
            found = find_readings(conn, [ticker])
            company = stored_company(conn, ticker)
            numbers = published_numbers(conn, company.announcements, position_usd)
        if found.unreadable and not found.calls:
            raise HTTPException(503, OLD_READINGS)
        calls = []
        for call in found.calls:
            published = numbers.get((ticker, call.fiscal_quarter), PublishedNumbers())
            pair = company.eps_pair(call.fiscal_quarter, published.eps)
            calls.append(
                CompanyCall(
                    **call.model_dump(),
                    in_time=call_in_time(call, published),
                    published=published,
                    release=company.release_numbers(
                        call.fiscal_quarter,
                        found.chosen[ticker, call.fiscal_quarter].reading,
                        published,
                    ),
                    outlook_result=company.outlook_result(call.fiscal_quarter),
                    eps_pair_basis=pair.basis,
                    eps_pair_not_shown=pair.why_not_shown,
                )
            )
        return calls

    @router.get(
        "/calls/{ticker}/{fiscal_quarter}/shape",
        responses={404: {"description": "No usable transcript, or a Company in neither group."}},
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
            read = find_readings(conn, [ticker]).calls
            held = store.held_transcripts(conn, [ticker]).get((ticker, fiscal_quarter))
        if held is not None:
            detail = f"the transcript of {ticker}'s {fiscal_quarter} call is held: {in_words(held)}"
            raise HTTPException(404, detail)
        if transcript is None:
            raise HTTPException(404, f"no transcript of {ticker}'s {fiscal_quarter} call is stored")
        signals = [
            s for call in read if call.fiscal_quarter == fiscal_quarter for s in call.signals
        ]
        return call_shape(transcript.turns, signals)

    @router.get("/coming")
    def coming_calls() -> ComingCalls:
        """The Companies of both groups expected to announce soon, by estimated date, each with
        what is known from its last quarter."""
        with _earnings_tables(database_url) as conn:
            return find_coming_calls(conn, datetime.now(UTC))

    @router.get("/freshness")
    def freshness() -> Freshness:
        """When announcements were last looked for and until when prices are stored, and the
        Companies for which either is behind."""
        with _earnings_tables(database_url) as conn:
            return find_freshness(conn, datetime.now(UTC))

    own_log = APIRouter(route_class=LocalRoute)

    @own_log.get("/expectations")
    def expectations() -> ExpectationLog:
        """What the developer wrote down before each announcement, with every entry, and what
        came."""
        with _earnings_tables(database_url) as conn:
            return find_expectations(conn)

    @own_log.post(
        "/expectations",
        status_code=201,
        responses={
            403: {"description": "Sent from another website, or not to this machine's own name."},
            409: {"description": "The call is announced already, or not among the coming ones."},
            415: {"description": "Not sent as application/json."},
        },
    )
    def write_expectation(new: NewExpectation) -> ExpectedCall:
        """Add an entry for a coming call, at the server's time. None is ever changed or removed:
        a changed mind is another entry."""
        with _earnings_tables(database_url) as conn:
            try:
                return add_expectation(conn, new, datetime.now(UTC))
            except NotComing as error:
                raise HTTPException(409, str(error)) from error

    router.include_router(own_log)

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
