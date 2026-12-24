"""The arithmetic of the validation: which days count, returns against Peers, and how far
apart the avoided and the kept calls are. Nothing here reads the store."""

import random
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from statistics import fmean, quantiles
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")
# Early closes (13:00, a few days a year) are not modelled: a release between 13:00 and 16:00
# on one has its reaction measured from the day before.
MARKET_CLOSE = time(16)

# With fewer, one Peer's own news would move the mean by more than a fifth.
MIN_PEERS = 5

# Fixed before any result was seen (ADR 0008). Under these counts an interval would look
# more certain than the calls behind it.
MIN_CALLS_PER_SIDE = 5
MIN_WEEKS = 4
BOOTSTRAP_DRAWS = 2_000
# Any fixed number: the same calls must give the same interval every time.
BOOTSTRAP_SEED = 20261224

# Adjusted Closes by ticker, then by Trading Day.
type Closes = Mapping[str, Mapping[date, Decimal]]


class Unmeasurable(Exception):
    """A return cannot be computed; the message is the reason, in plain words."""


def announcement_date(announced_at: datetime) -> date:
    """The day of the announcement in US Eastern time, whatever zone the moment is given in."""
    return announced_at.astimezone(NEW_YORK).date()


def close_before(trading_days: Sequence[date], announced_at: datetime) -> date | None:
    """The last Trading Day whose close came strictly before the announcement."""
    moment = announced_at.astimezone(NEW_YORK)
    before = [day for day in trading_days if datetime.combine(day, MARKET_CLOSE, NEW_YORK) < moment]
    return before[-1] if before else None


def day_after_announcement(
    trading_days: Sequence[date], announced_at: datetime, later: int = 0
) -> date | None:
    """The entry day, the first Trading Day strictly after the announcement's date, or the one
    `later` Trading Days after it. None when the stored prices do not reach it yet."""
    index = bisect_right(trading_days, announcement_date(announced_at)) + later
    return trading_days[index] if index < len(trading_days) else None


def price_change(closes: Closes, ticker: str, start: date, end: date) -> float | None:
    """The Price Change in percent, or None when either day has no price: a gap is never
    filled from a neighbouring day."""
    days = closes.get(ticker, {})
    # A zero price is a broken row, and nothing can be divided by it.
    if not days.get(start) or not days.get(end):
        return None
    return float((days[end] / days[start] - 1) * 100)


def peer_relative_return(
    closes: Closes, ticker: str, peers: Collection[str], start: date, end: date
) -> float:
    """The Company's Price Change minus its Peers' mean one; raises Unmeasurable."""
    own = price_change(closes, ticker, start, end)
    if own is None:
        raise Unmeasurable("no price on a needed Trading Day")
    changes = [price_change(closes, peer, start, end) for peer in peers if peer != ticker]
    known = [change for change in changes if change is not None]
    if len(known) < MIN_PEERS:
        raise Unmeasurable(f"fewer than {MIN_PEERS} peers with prices")
    return own - fmean(known)


@dataclass(frozen=True)
class Outcome:
    """One call under one rule: when it was announced, what the rule did, and the result."""

    announced_on: date
    avoided: bool
    peer_relative: float


def mean(values: Collection[float]) -> float | None:
    return fmean(values) if values else None


def spread(outcomes: Collection[Outcome]) -> float | None:
    """The kept calls' mean minus the avoided calls', or None when either side is empty."""
    kept = mean([o.peer_relative for o in outcomes if not o.avoided])
    avoided = mean([o.peer_relative for o in outcomes if o.avoided])
    return None if kept is None or avoided is None else kept - avoided


def spread_interval(outcomes: Collection[Outcome]) -> tuple[float, float] | None:
    """The spread's 95% percentile interval, or None when there are too few calls or weeks.

    It resamples whole announcement weeks, since calls in one week share the market's mood and
    each other's Peers: resampling single calls would make the interval too narrow."""
    avoided = sum(o.avoided for o in outcomes)
    by_week: defaultdict[tuple[int, int], list[Outcome]] = defaultdict(list)
    for outcome in outcomes:
        year, week, _ = outcome.announced_on.isocalendar()
        by_week[year, week].append(outcome)
    if min(avoided, len(outcomes) - avoided) < MIN_CALLS_PER_SIDE or len(by_week) < MIN_WEEKS:
        return None

    weeks = [by_week[week] for week in sorted(by_week)]
    rng = random.Random(BOOTSTRAP_SEED)
    draws = [
        spread([outcome for week in rng.choices(weeks, k=len(weeks)) for outcome in week])
        for _ in range(BOOTSTRAP_DRAWS)
    ]
    # A draw can hold only weeks in which nothing was avoided; it has no spread to count.
    cuts = quantiles([draw for draw in draws if draw is not None], n=40, method="inclusive")
    return cuts[0], cuts[-1]
