"""The published numbers around an Earnings Call, for a reader to hold against its Call Signals.
The model that reads the calls never sees them."""

from datetime import date, timedelta
from decimal import Decimal

import psycopg
from pydantic import BaseModel, Field

from earnings_signals import store
from earnings_signals.calls import (
    Announcement,
    EpsResult,
    FiscalQuarter,
    eastern_date,
    matching_result,
    reported_earlier,
)
from earnings_signals.groups import VALIDATION_GROUP, WATCH_GROUP, industry_of
from earnings_signals.returns import (
    Closes,
    Unmeasurable,
    day_after_announcement,
    peer_relative_return,
    price_change,
    reaction_start,
)

# Long enough before an announcement to hold the close its reaction starts from.
DAYS_BEFORE = timedelta(days=14)


class EpsAgainstEstimate(BaseModel):
    reported: Decimal
    estimated: Decimal


class PublishedNumbers(BaseModel):
    """What was public about one quarter by the entry day's close; null where it is not stored."""

    eps: EpsAgainstEstimate | None = None
    reaction_from: date | None = Field(
        default=None, description="The Trading Day whose close the reaction starts from."
    )
    entry_day: date | None = Field(
        default=None,
        description="The first Trading Day after the announcement's date, whose close the "
        "validation enters at and the reaction ends at.",
    )
    reaction: float | None = Field(
        default=None, description="The share's own Price Change over the reaction, in percent."
    )
    reaction_vs_peers: float | None = Field(
        default=None,
        description="The same minus the Peers' mean; null with too few Peers with prices.",
    )
    reported_earlier: bool = Field(
        default=False,
        description="Whether the results were reported on an earlier day than the SEC accepted "
        "the release, so that the reaction may miss the first move.",
    )


def published_numbers(
    conn: psycopg.Connection, ticker: str
) -> dict[FiscalQuarter, PublishedNumbers]:
    """The numbers of each of the Company's announced quarters."""
    announcements = store.find_announcements(conn, ticker)
    if not announcements:
        return {}
    eps_results = store.find_eps_results(conn, ticker)
    since = eastern_date(announcements[0].announced_at) - DAYS_BEFORE
    industry = {**VALIDATION_GROUP, **WATCH_GROUP}.get(industry_of(ticker) or "", ())
    closes = {
        peer: {p.trading_day: p.adjusted_close for p in store.daily_prices(conn, peer, since)}
        for peer in {ticker, *industry}
    }
    return {a.fiscal_quarter: _numbers(a, eps_results, closes) for a in announcements}


def _numbers(
    announcement: Announcement, eps_results: list[EpsResult], closes: Closes
) -> PublishedNumbers:
    announced_on = eastern_date(announcement.announced_at)
    result = matching_result(eps_results, announced_on)
    eps = None
    if result is not None and result.numbers is not None:
        reported, estimated = result.numbers
        eps = EpsAgainstEstimate(reported=reported, estimated=estimated)
    # Without a release the quarter is dated by its 10-Q or 10-K, which can come weeks after
    # the news.
    if not announcement.release_text.strip():
        return PublishedNumbers(eps=eps)

    days = sorted({day for prices in closes.values() for day in prices})
    start, _ = reaction_start(days, announcement.announced_at, result)
    entry = day_after_announcement(days, announcement.announced_at)
    if start is None or entry is None:
        return PublishedNumbers(eps=eps, entry_day=entry)
    try:
        against_peers = peer_relative_return(
            closes, announcement.ticker, list(closes), start, entry
        )
    except Unmeasurable:
        against_peers = None
    return PublishedNumbers(
        eps=eps,
        reaction_from=start,
        entry_day=entry,
        reaction=price_change(closes, announcement.ticker, start, entry),
        reaction_vs_peers=against_peers,
        reported_earlier=reported_earlier(result, announced_on),
    )
