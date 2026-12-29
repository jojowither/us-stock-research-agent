"""The published numbers around an Earnings Call, for a reader to hold against its Call Signals.
The model that reads the calls never sees them."""

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import psycopg
from pydantic import BaseModel, Field, ValidationError

from earnings_signals import store, trading_calendar
from earnings_signals.calls import (
    EASTERN,
    Announcement,
    EpsAgainstEstimate,
    EpsResult,
    FiscalQuarter,
    eastern_date,
    matching_result,
    reported_earlier,
)
from earnings_signals.groups import (
    Group,
    companies,
    group_of,
    industry_of,
    peer_group,
)
from earnings_signals.returns import (
    MARKET_CLOSE,
    Closes,
    Unmeasurable,
    close_before,
    compare_with_peers,
    day_after_announcement,
    group_trading_days,
    last_day_before,
    opening_gap,
    peer_relative_return,
    price_change,
    reaction_start,
)
from earnings_signals.trading_cost import TradingCost, cost_of
from stock_agent.db import DailyPrice
from stock_agent.market_calendar import LISTED_FROM
from stock_agent.passing import Failure
from stock_agent.price_checks import ByDay, by_day, closes_of

# Long enough before an announcement to hold the 21 closes its Trading Cost needs, the last of
# which its reaction starts from.
DAYS_BEFORE = timedelta(days=45)
# Before the first price a comparison needs, so that this one can be checked against the day before
# it: longer than any weekend with holidays beside it.
CHECKED_FROM = timedelta(days=7)


class PublishedNumbers(BaseModel):
    """What was public about one quarter by the entry day's close; null where it is not stored."""

    eps: EpsAgainstEstimate | None = None
    reaction_from: date | None = Field(
        default=None, description="The Trading Day whose close the reaction starts from."
    )
    entry_day: date | None = Field(
        default=None,
        description="The first Trading Day after the announcement's date, whose close the "
        "validation enters at and the reaction ends at. Known before that day has a price.",
    )
    deadline: datetime | None = Field(
        default=None,
        description="The entry day's close, before which a reading must be stored to be In Time.",
    )
    reaction: float | None = Field(
        default=None, description="The share's own Price Change over the reaction, in percent."
    )
    doubtful_price_on: date | None = Field(
        default=None,
        description="The Trading Day whose stored price looks wrong, which is why there is no "
        "`reaction`; null when there is another reason or a reaction.",
    )
    reaction_vs_peers: float | None = Field(
        default=None,
        description="The same minus the Peers' mean; null with too few Peers with prices.",
    )
    peers_with_prices: int | None = Field(
        default=None,
        description="How many Peers that mean is over; the others lack a usable price on one of "
        "the days. Null without `reaction_vs_peers`.",
    )
    peers: int | None = Field(
        default=None, description="How many Peers there are. Null without `reaction_vs_peers`."
    )
    reaction_vs_watch_group: float | None = Field(
        default=None,
        description="For a Watch Group call whose `reaction_vs_peers` is null: the reaction minus "
        "the mean of the rest of the Watch Group, whose industries differ. Never a comparison "
        "with Peers. Null when it is not known.",
    )
    reaction_days: int | None = Field(
        default=None,
        description="How many Trading Days the reaction covers: 1, or 2 when the news came before "
        "a day's close, since the entry is only at the next day's.",
    )
    opening_gap: float | None = Field(
        default=None,
        description="The part of the reaction that was over before anyone could trade on the "
        "news: percent from its starting close to the next open. Null when it is not known, and "
        "when the release came while the market was open.",
    )
    reported_earlier: bool = Field(
        default=False,
        description="Whether the results were reported on an earlier day than the SEC accepted "
        "the release, so that the reaction may miss the first move.",
    )
    trading_cost: TradingCost | None = Field(
        default=None,
        description="For the position asked about, from the 20 Trading Days before the news; "
        "null when a price or a volume is missing on any of them, or a price looks wrong.",
    )


@dataclass(frozen=True)
class _IndustryPrices:
    """The stored prices of one industry's Companies, by ticker."""

    prices: Mapping[str, ByDay[DailyPrice]]
    closes: Closes
    trading_days: Sequence[date]


def published_numbers(
    conn: psycopg.Connection, announcements: Iterable[Announcement], position_usd: int
) -> dict[tuple[str, FiscalQuarter], PublishedNumbers]:
    """The numbers around each announcement, by ticker and Fiscal Quarter. Raises Failure when
    the calendar does not reach an entry day."""
    by_industry: defaultdict[str, list[Announcement]] = defaultdict(list)
    for announcement in announcements:
        by_industry[industry_of(announcement.ticker) or ""].append(announcement)
    numbers: dict[tuple[str, FiscalQuarter], PublishedNumbers] = {}
    for announced in by_industry.values():
        # Once for all of its Companies: each is measured against the others.
        prices = _industry_prices(conn, announced)
        eps_results = {
            ticker: stored_eps_results(conn, ticker) for ticker in {a.ticker for a in announced}
        }
        for a in announced:
            numbers[a.ticker, a.fiscal_quarter] = _numbers(
                a, eps_results[a.ticker], prices, position_usd
            )
    _compare_with_watch_group(conn, numbers)
    return numbers


def _compare_with_watch_group(
    conn: psycopg.Connection, numbers: Mapping[tuple[str, FiscalQuarter], PublishedNumbers]
) -> None:
    """Fill in `reaction_vs_watch_group`, over the days each reaction covers already."""
    lacking = [
        (ticker, found, found.reaction_from, found.entry_day)
        for (ticker, _), found in numbers.items()
        if group_of(ticker) is Group.WATCH
        and found.reaction is not None
        and found.reaction_vs_peers is None
        and found.reaction_from is not None
        and found.entry_day is not None
    ]
    if not lacking:
        return
    since = min(start for _, _, start, _ in lacking) - CHECKED_FROM
    closes = {
        ticker: closes_of(by_day(store.daily_prices(conn, ticker, since)))
        for ticker in companies(Group.WATCH)
    }
    for ticker, found, start, entry in lacking:
        try:
            found.reaction_vs_watch_group = peer_relative_return(
                closes, ticker, list(closes), start, entry
            )
        except Unmeasurable:
            pass


def stored_eps_results(conn: psycopg.Connection, ticker: str) -> list[EpsResult]:
    """Raises Failure when one is stored in an older format."""
    try:
        return store.find_eps_results(conn, ticker)
    except ValidationError:
        raise Failure(
            f"an EPS result of {ticker} is stored in an older format; delete the Company's rows "
            f"in earnings.eps_results, then run `uv run signals-ingest-calls {ticker}`"
        ) from None


def _industry_prices(
    conn: psycopg.Connection, announced: Sequence[Announcement]
) -> _IndustryPrices:
    since = min(eastern_date(a.announced_at) for a in announced) - DAYS_BEFORE
    prices = {
        ticker: by_day(store.daily_prices(conn, ticker, since))
        for ticker in dict.fromkeys(
            peer
            for a in announced
            for peer in (a.ticker, *peer_group(a.ticker, eastern_date(a.announced_at)))
        )
    }
    return _IndustryPrices(
        prices=prices,
        closes={ticker: closes_of(days) for ticker, days in prices.items()},
        trading_days=group_trading_days(prices),
    )


def _numbers(
    announcement: Announcement,
    eps_results: list[EpsResult],
    stored: _IndustryPrices,
    position_usd: int,
) -> PublishedNumbers:
    announced_on = eastern_date(announcement.announced_at)
    result = matching_result(eps_results, announced_on)
    numbers = PublishedNumbers()
    if result is not None and result.numbers is not None:
        reported, estimated = result.numbers
        numbers.eps = EpsAgainstEstimate(reported=reported, estimated=estimated)
    # Without a release the quarter is dated by its 10-Q or 10-K, which can come weeks after
    # the news.
    if not announcement.release_text.strip():
        return numbers

    ticker, closes, days = announcement.ticker, stored.closes, stored.trading_days
    entry = day_after_announcement(days, announcement.announced_at)
    start, _ = reaction_start(days, announcement.announced_at, result)
    numbers.entry_day = entry or _entry_day_ahead(announcement.announced_at)
    if numbers.entry_day is not None:
        numbers.deadline = datetime.combine(numbers.entry_day, MARKET_CLOSE, EASTERN)
    numbers.reported_earlier = reported_earlier(result, announced_on)

    # The same last close as the validation's: the one before the news was out.
    cost_until = start
    if result is not None and numbers.reported_earlier:
        cost_until = last_day_before(days, result.reported_on)
    if cost_until is not None and _reach_the_announcement(days, announcement.announced_at):
        numbers.trading_cost = cost_of(position_usd, days, stored.prices[ticker], cost_until)

    if start is None or entry is None:
        return numbers
    numbers.reaction_from = start
    numbers.reaction_days = bisect_left(days, entry) - bisect_left(days, start)
    numbers.reaction = price_change(closes, ticker, start, entry)
    numbers.doubtful_price_on = stored.prices[ticker].doubts.of_change(start, entry)
    numbers.opening_gap = opening_gap(
        stored.prices[ticker], days, announcement.announced_at, result
    )
    try:
        industry = peer_group(ticker, announced_on)
        comparison = compare_with_peers(closes, ticker, industry, start, entry)
        numbers.reaction_vs_peers = comparison.relative
        numbers.peers_with_prices, numbers.peers = len(comparison.peers), len(industry) - 1
    except Unmeasurable:
        pass
    return numbers


def _entry_day_ahead(announced_at: datetime) -> date | None:
    """The entry day by the calendar, for an announcement the stored prices do not go beyond."""
    if eastern_date(announced_at) < LISTED_FROM:
        return None
    return trading_calendar.entry_day(announced_at)


def _reach_the_announcement(trading_days: Sequence[date], announced_at: datetime) -> bool:
    """Whether the last stored close before the announcement is the last there was. Prices that
    end weeks earlier would give the cost of another time."""
    if day_after_announcement(trading_days, announced_at) is not None:
        return True
    last = close_before(trading_days, announced_at)
    if last is None or last < LISTED_FROM:
        return False
    next_close = trading_calendar.in_time_deadline(datetime.combine(last, MARKET_CLOSE, EASTERN))
    return next_close >= announced_at
