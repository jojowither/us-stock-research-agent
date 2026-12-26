"""The log of Expectations beside what is stored of each call: what may be written down, and what
came."""

from datetime import datetime

import psycopg
from pydantic import BaseModel, Field

from earnings_signals import store
from earnings_signals.calls import FiscalQuarter, eastern_date
from earnings_signals.coming_calls import DAYS_AHEAD
from earnings_signals.estimates import estimate_next
from earnings_signals.expectations import JudgedExpectation, NewExpectation, judge, result_of
from earnings_signals.groups import Group, group_of
from earnings_signals.listed_calls import ListedCall, find_readings, listed_calls
from earnings_signals.published import stored_eps_results
from earnings_signals.readings import find_announcements
from earnings_signals.trading_cost import POSITION_USD
from stock_agent import db
from stock_agent.facts import Ticker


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


def add_expectation(conn: psycopg.Connection, new: NewExpectation, now: datetime) -> ExpectedCall:
    """Add an entry for a call on the preparation page. Raises NotComing, Failure and
    psycopg.Error."""
    ticker, quarter = new.ticker, new.fiscal_quarter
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
    store.save_expectation(conn, company.cik, new, now)
    [expected] = [
        call for call in find_expectations(conn, [ticker]).calls if call.fiscal_quarter == quarter
    ]
    return expected


def find_expectations(conn: psycopg.Connection, tickers: list[str] | None = None) -> ExpectationLog:
    """Every entry, of `tickers` or of all Companies, beside what came. Raises Failure and
    psycopg.Error."""
    written = store.find_expectations(conn, tickers)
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
            result = result_of(quarter, announcements, results)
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
