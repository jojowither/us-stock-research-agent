"""The Companies expected to announce soon, each with what is known from its last quarter. The day
is only estimated from last year's: usually right within a week."""

from collections import defaultdict
from datetime import date, datetime

import psycopg
from pydantic import BaseModel, Field

from earnings_signals.calls import Announcement, FiscalQuarter, eastern_date
from earnings_signals.estimates import DAYS_OVERDUE, estimate_next
from earnings_signals.groups import Group, companies, group_of, industry_of
from earnings_signals.listed_calls import ListedCall, find_readings, listed_calls
from earnings_signals.published import published_numbers
from earnings_signals.readings import find_announcements
from earnings_signals.signals import FLAG_SCORE, WEIGHTS, SignalKind
from earnings_signals.store import QuarterRow
from earnings_signals.trading_cost import POSITION_USD
from stock_agent import db
from stock_agent.facts import Ticker


class PastReaction(BaseModel):
    """How the share moved on one earlier announcement."""

    fiscal_quarter: FiscalQuarter
    announced_at: datetime
    reaction: float = Field(description="The share's own Price Change over the reaction, percent.")
    reaction_vs_peers: float | None = Field(
        description="The same minus the Peers' mean; null with too few Peers with prices."
    )
    peers_with_prices: int | None = Field(description="How many Peers that mean is over.")
    peers: int | None = Field(description="How many Peers there are.")
    reaction_days: int = Field(
        description="Trading Days it covers, 1 or 2: moves over one and two days do not compare."
    )
    reported_earlier: bool = Field(
        description="Whether the results were reported on an earlier day than the SEC accepted "
        "the release, so that the reaction may miss the first move."
    )


class ComingCompany(BaseModel):
    ticker: Ticker
    name: str
    industry: str
    group: Group


class EstimatedCompany(ComingCompany):
    expected_on: date = Field(description="The estimated day of its next announcement.")


class ComingCall(ComingCompany):
    """One Company's next Earnings Call, before it is announced."""

    fiscal_quarter: FiscalQuarter = Field(description="The quarter to be announced.")
    expected_on: date = Field(
        description="Estimated from last year, usually right within a week: `last_year_on` "
        "plus 364 days."
    )
    last_year_on: date = Field(
        description="When the same quarter was announced a year ago, in US Eastern time."
    )
    overdue: bool = Field(
        description="Whether the estimated day has passed without an announcement stored."
    )
    last_call: ListedCall | None = Field(
        description="The quarter before, read or not: `state` says why it is unread, and "
        "`release.next_quarter` holds the outlook it gave for the coming quarter. Null when it "
        "is not announced either."
    )
    past_reactions: list[PastReaction] = Field(
        description="Up to five, newest first. One without the prices it needs is left out."
    )


class ComingCalls(BaseModel):
    as_of: date = Field(description="Today in US Eastern time.")
    days_ahead: int = Field(description="How far ahead an estimated day is listed.")
    days_overdue: int = Field(description="How long a call stays listed after its estimated day.")
    weights: dict[SignalKind, int] = Field(
        description="What each kind of signal adds to a Caution Score when it is new in the call."
    )
    flag_score: int = Field(description="A Caution Score from here on is flagged.")
    calls: list[ComingCall] = Field(description="The first estimated day first.")
    without_estimate: list[ComingCompany] = Field(
        description="Companies without a stored Earnings Release for the same quarter a year ago. "
        "One dated only by its 10-Q or 10-K does not say when the news came. Also those whose "
        "estimated day would not lie about a quarter after their newest announcement, as when a "
        "Company moved its fiscal year. Empty before any announcement is stored."
    )
    not_listed: list[EstimatedCompany] = Field(
        description="Companies whose estimated day is more than `days_ahead` away, or passed more "
        "than `days_overdue` ago."
    )


DAYS_AHEAD = 14
PAST_REACTIONS = 5


def find_coming_calls(conn: psycopg.Connection, now: datetime) -> ComingCalls:
    """The Companies of both groups expected to announce soon. Raises Failure and
    psycopg.Error."""
    today = eastern_date(now)
    announcements = {
        ticker: find_announcements(conn, ticker) for group in Group for ticker in companies(group)
    }
    estimates = {ticker: estimate_next(stored) for ticker, stored in announcements.items()}
    expected = {
        ticker: estimate
        for ticker, estimate in estimates.items()
        if estimate is not None and estimate.is_within(DAYS_AHEAD, today)
    }
    last_calls = _last_calls(conn, list(expected))
    reactions = _past_reactions(conn, [a for t in expected for a in announcements[t]])
    calls = [
        ComingCall(
            **_company(conn, ticker).model_dump(),
            fiscal_quarter=estimate.fiscal_quarter,
            expected_on=estimate.expected_on,
            last_year_on=estimate.last_year_on,
            overdue=estimate.days_until(today) < 0,
            last_call=last_calls.get(ticker),
            past_reactions=reactions[ticker][:PAST_REACTIONS],
        )
        for ticker, estimate in expected.items()
    ]
    # Before the first Ingestion nothing is known of any Company, and naming all of them would
    # look like a finding about each.
    lacking = (
        [ticker for ticker, estimate in estimates.items() if estimate is None]
        if any(announcements.values())
        else []
    )
    return ComingCalls(
        as_of=today,
        days_ahead=DAYS_AHEAD,
        days_overdue=DAYS_OVERDUE,
        weights=WEIGHTS,
        flag_score=FLAG_SCORE,
        calls=sorted(calls, key=lambda call: (call.expected_on, call.ticker)),
        without_estimate=[_company(conn, ticker) for ticker in lacking],
        not_listed=[
            EstimatedCompany(
                **_company(conn, ticker).model_dump(), expected_on=estimate.expected_on
            )
            for ticker, estimate in estimates.items()
            if estimate is not None and ticker not in expected
        ],
    )


def _company(conn: psycopg.Connection, ticker: Ticker) -> ComingCompany:
    group, industry = group_of(ticker), industry_of(ticker)
    if group is None or industry is None:
        raise ValueError(f"{ticker} is in no group")
    stored = db.find_company(conn, ticker)
    # One that was never ingested has no stored name.
    name = ticker if stored is None else stored.name
    return ComingCompany(ticker=ticker, name=name, industry=industry, group=group)


def _last_calls(conn: psycopg.Connection, tickers: list[Ticker]) -> dict[Ticker, ListedCall]:
    """Each Company's newest announced call, read or not."""
    found = find_readings(conn, tickers)
    newest: dict[Ticker, QuarterRow] = {}
    for row in found.rows:
        # Not `found.newest`: a call can be read before its announcement is stored.
        if row.announced_at is not None:
            newest.setdefault(row.ticker, row)
    listed = listed_calls(conn, found, list(newest.values()), POSITION_USD)
    return {call.ticker: call for call in listed}


def _past_reactions(
    conn: psycopg.Connection, announcements: list[Announcement]
) -> defaultdict[Ticker, list[PastReaction]]:
    """Every reaction that can be measured, by Company, newest first."""
    numbers = published_numbers(conn, announcements, POSITION_USD)
    reactions: defaultdict[Ticker, list[PastReaction]] = defaultdict(list)
    for a in sorted(announcements, key=lambda a: a.announced_at, reverse=True):
        published = numbers[a.ticker, a.fiscal_quarter]
        if published.reaction is None or published.reaction_days is None:
            continue
        reactions[a.ticker].append(
            PastReaction(
                fiscal_quarter=a.fiscal_quarter,
                announced_at=a.announced_at,
                reaction=published.reaction,
                reaction_vs_peers=published.reaction_vs_peers,
                peers_with_prices=published.peers_with_prices,
                peers=published.peers,
                reaction_days=published.reaction_days,
                reported_earlier=published.reported_earlier,
            )
        )
    return reactions
