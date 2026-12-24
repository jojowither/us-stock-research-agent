"""The API's earnings signals endpoints: stored Call Readings and the Validation Report, read
from Postgres without calling a model."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ValidationError

from earnings_signals import store
from earnings_signals.calls import FiscalQuarter
from earnings_signals.groups import Group, companies, group_of, industry_of
from earnings_signals.signals import (
    FLAG_SCORE,
    WEIGHTS,
    CallReading,
    CallSignal,
    SignalKind,
    caution_score,
    is_flagged,
)
from earnings_signals.validation_report import ValidationReport
from stock_agent import db
from stock_agent.error_text import first_line
from stock_agent.facts import Ticker

NO_TABLES = (
    "no earnings data is stored yet; run `uv run signals-ingest-announcements`, "
    "`uv run signals-ingest-calls`, then `uv run signals-read`"
)
NO_REPORT = "no validation has been computed yet; run `uv run signals-validate`"
OLD_READINGS = (
    "this Company's readings were made in an older format; run `uv run signals-read --redo`"
)
OLD_REPORT = "the latest validation was computed in an older format; run `uv run signals-validate`"
UNAVAILABLE: dict[int | str, dict[str, Any]] = {
    503: {"description": "The earnings data cannot be read; `detail` says why."}
}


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


class AnnouncedQuarter(BaseModel):
    fiscal_quarter: FiscalQuarter
    announced_at: datetime


class LatestCall(ReadCall):
    """A Company's latest read call, and whether a newer one is waiting to be read."""

    newer_unread: AnnouncedQuarter | None = Field(
        description="The Company's newest announced quarter when it has no Call Reading yet, so "
        "this call is of an older one; null otherwise."
    )


class IndustryProgress(BaseModel):
    industry: str
    companies: int
    unread: int = Field(description="Companies with no Call Reading yet.")


class LatestCalls(BaseModel):
    group: Group
    industries: list[IndustryProgress]
    flag_score: int = Field(description="The Caution Score from which a Company is flagged.")
    weights: dict[SignalKind, int]
    unreadable: int = Field(description="Readings left out: made in an older format.")
    newest_unreadable: list[Ticker] = Field(
        description="Companies whose newest reading was left out: an older quarter, or none, "
        "is listed for them."
    )
    calls: list[LatestCall] = Field(
        description="Each Company's latest read call, highest Caution Score first, then newest."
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
    except db.DatabaseUnreachable as error:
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
    # Those whose newest reading is one of them, so that no older quarter passes for the latest.
    newest_unreadable: list[Ticker]
    # Each Company's newest announced quarter, when that one has no reading at all.
    newer_unread: dict[Ticker, AnnouncedQuarter]


def _find_readings(conn: psycopg.Connection, tickers: list[str]) -> StoredReadings:
    """Every read call of `tickers`, by ticker, newest quarter first."""
    found = StoredReadings([], [], [], {})
    # Newest first, so the first row of a Company is its newest quarter.
    seen: set[Ticker] = set()
    read: set[Ticker] = set()
    for row in store.announced_or_read_quarters(conn, tickers):
        newest, newest_read = row.ticker not in seen, row.ticker not in read
        seen.add(row.ticker)
        if row.reading is None:
            if newest and row.announced_at is not None:
                found.newer_unread[row.ticker] = AnnouncedQuarter(
                    fiscal_quarter=row.fiscal_quarter, announced_at=row.announced_at
                )
            continue
        read.add(row.ticker)
        try:
            reading = CallReading.model_validate(row.reading)
        except ValidationError:
            found.unreadable.append(row.ticker)
            if newest_read:
                found.newest_unreadable.append(row.ticker)
        else:
            found.calls.append(_read_call(row.ticker, row.name, row.announced_at, reading))
    return found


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
    )


def _rank(call: ReadCall) -> tuple[int, float, str]:
    """Highest score first, then newest; a call with no announcement time comes last."""
    announced = float("-inf") if call.announced_at is None else call.announced_at.timestamp()
    return -call.caution_score, -announced, call.ticker


def _progress(tickers: list[str], read: set[str]) -> list[IndustryProgress]:
    by_industry: dict[str, list[str]] = {}
    for ticker in tickers:
        by_industry.setdefault(industry_of(ticker) or "", []).append(ticker)
    return [
        IndustryProgress(industry=industry, companies=len(members), unread=len(set(members) - read))
        for industry, members in by_industry.items()
    ]


def signals_router(database_url: str) -> APIRouter:
    router = APIRouter(prefix="/signals", tags=["earnings signals"], responses=UNAVAILABLE)

    @router.get("/calls")
    def latest_calls(group: Group) -> LatestCalls:
        """The latest read call of each Company in the group, and how many have none yet."""
        tickers = companies(group)
        with _earnings_tables(database_url) as conn:
            found = _find_readings(conn, tickers)
        latest: dict[str, LatestCall] = {}
        for call in found.calls:
            if call.ticker not in latest:
                newer = found.newer_unread.get(call.ticker)
                latest[call.ticker] = LatestCall(**call.model_dump(), newer_unread=newer)
        return LatestCalls(
            group=group,
            industries=_progress(tickers, {*latest, *found.unreadable}),
            flag_score=FLAG_SCORE,
            weights=WEIGHTS,
            unreadable=len(found.unreadable),
            newest_unreadable=found.newest_unreadable,
            calls=sorted(latest.values(), key=_rank),
        )

    @router.get(
        "/calls/{ticker}", responses={404: {"description": "The Company's calls are not read."}}
    )
    def company_calls(ticker: str) -> list[ReadCall]:
        """One Company's read calls, newest first; empty when none has been read yet."""
        ticker = ticker.upper()
        if group_of(ticker) is None:
            raise HTTPException(404, "this Company is in neither group, so its calls are not read")
        with _earnings_tables(database_url) as conn:
            found = _find_readings(conn, [ticker])
        if found.unreadable and not found.calls:
            raise HTTPException(503, OLD_READINGS)
        return found.calls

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
