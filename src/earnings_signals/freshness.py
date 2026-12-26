"""How old the stored announcements and prices are, so that a reader can tell "nothing new" from
"nobody looked"."""

from collections.abc import Sequence
from datetime import date, datetime, timedelta

import psycopg
from pydantic import BaseModel, Field

from earnings_signals import store
from earnings_signals.calls import EASTERN, TAIWAN, eastern_date
from earnings_signals.groups import Group, companies
from earnings_signals.trading_calendar import is_trading_day, missing_trading_days
from stock_agent.facts import Ticker
from stock_agent.market_calendar import LISTED_FROM

LOOK_EVERY = timedelta(hours=24)
# A line names the Companies up to this many, and otherwise only counts them.
NAMED = 5


class Freshness(BaseModel):
    """Until when the announcements and prices of both groups are stored."""

    companies: int = Field(description="Companies in both groups together.")
    looked_for_at: datetime | None = Field(
        description="When announcements of any Company were last looked for, also when there was "
        "nothing new. Null when that is not known."
    )
    not_looked_for: list[Ticker] = Field(
        description="Companies whose announcements were not looked for in the last 24 hours, or "
        "whose last try failed before that; a new one may be missing."
    )
    prices_until: date | None = Field(
        description="The last Trading Day any Company has a price of. Null without prices."
    )
    prices_due_until: date = Field(
        description="The last finished Trading Day. A day counts as finished from midnight in New "
        "York, since its prices only arrive during the evening."
    )
    prices_behind: list[Ticker] = Field(
        description="Companies without a price of `prices_due_until` or a later day."
    )
    prices_checked_from: date = Field(
        description="From this day on the prices are checked for missing Trading Days."
    )
    prices_with_gaps: list[Ticker] = Field(
        description="Companies without a price of a Trading Day between their first one since "
        "`prices_checked_from` and their last one."
    )


def prices_due_until(now: datetime) -> date:
    """The last Trading Day whose prices have to be stored by `now`. The evening run starts at
    20:00 in New York and can need three more rounds of an hour each, so a day is not due before
    its midnight: noon or 13:00 of the next day in Taiwan. Raises Failure outside the listed
    years."""
    day = eastern_date(now) - timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day


def find_freshness(conn: psycopg.Connection, now: datetime) -> Freshness:
    """Raises Failure when the calendar does not reach `now`."""
    tickers = [ticker for group in Group for ticker in companies(group)]
    looks, prices = store.last_looks(conn), store.last_price_days(conn)
    days, due = store.price_days(conn, LISTED_FROM), prices_due_until(now)
    return Freshness(
        companies=len(tickers),
        looked_for_at=max((looks[t] for t in tickers if t in looks), default=None),
        not_looked_for=[t for t in tickers if t not in looks or now - looks[t] > LOOK_EVERY],
        prices_until=max((prices[t] for t in tickers if t in prices), default=None),
        prices_due_until=due,
        prices_behind=[t for t in tickers if t not in prices or prices[t] < due],
        prices_checked_from=LISTED_FROM,
        prices_with_gaps=[
            t for t in tickers if t in days and missing_trading_days(days[t], max(days[t]))
        ],
    )


def describe(found: Freshness) -> list[str]:
    """A line about the announcements and one or two about the prices; what is behind or missing is
    a warning."""
    return [_announcements(found), *_prices(found)]


def _announcements(found: Freshness) -> str:
    missing = "so new ones may be missing"
    if found.looked_for_at is None:
        return f"Warning: when announcements were last looked for is not known, {missing}."
    last = clocks(found.looked_for_at)
    if not found.not_looked_for:
        return f"Announcements were last looked for on {last}."
    if len(found.not_looked_for) == found.companies:
        return (
            f"Warning: announcements were last looked for on {last}, more than 24 hours ago, "
            f"{missing}."
        )
    return (
        f"Warning: announcements of {_some(found.not_looked_for, found)} were not looked for in "
        f"the last 24 hours, {missing}{_named(found.not_looked_for)}. The last look was on {last}."
    )


def _prices(found: Freshness) -> list[str]:
    since, gaps = found.prices_checked_from, found.prices_with_gaps
    if not gaps:
        return [_last_prices(found)]
    return [
        _last_prices(found),
        f"Warning: share prices of {_some(gaps, found)} lack a Trading Day since {since}"
        f"{_named(gaps)}; `uv run stock-ingest-prices TICKER` names the days.",
    ]


def _last_prices(found: Freshness) -> str:
    due, command = found.prices_due_until, "run `uv run stock-ingest-prices`"
    if found.prices_until is None:
        return f"Warning: no share prices are stored; {command}."
    if not found.prices_behind:
        if found.prices_with_gaps:
            return f"Share prices are stored up to {due}."
        return f"Share prices since {found.prices_checked_from} are complete up to {due}."
    if len(found.prices_behind) == found.companies:
        return (
            f"Warning: share prices end on {found.prices_until}, but {due} was the last finished "
            f"Trading Day; {command}."
        )
    return (
        f"Warning: share prices of {_some(found.prices_behind, found)} end before {due}, the last "
        f"finished Trading Day{_named(found.prices_behind)}; {command}."
    )


def _some(tickers: Sequence[Ticker], found: Freshness) -> str:
    return f"{len(tickers)} of {found.companies} Companies"


def _named(tickers: Sequence[Ticker]) -> str:
    return f": {', '.join(tickers)}" if len(tickers) <= NAMED else ""


def clocks(moment: datetime) -> str:
    eastern, taiwan = moment.astimezone(EASTERN), moment.astimezone(TAIWAN)
    return f"{eastern:%Y-%m-%d %H:%M} US Eastern ({taiwan:%Y-%m-%d %H:%M} Taiwan)"
