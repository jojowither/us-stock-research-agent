"""The arithmetic of the validation: which days count, returns against Peers, and how far
apart the avoided and the kept calls are. Nothing here reads the store."""

import random
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from itertools import pairwise
from statistics import fmean, linear_regression, quantiles

from earnings_signals.calls import EASTERN, EpsResult, eastern_date, reported_earlier
from earnings_signals.groups import FIRST_VALIDATION_GROUP, LARGER_GROUP_FROM
from stock_agent.db import DailyPrice
from stock_agent.price_checks import doubts_of

# Early closes (13:00, a few days a year) are not modelled: a release between 13:00 and 16:00
# on one has its reaction measured from the day before.
MARKET_CLOSE = time(16)
MARKET_OPEN = time(9, 30)

# A week, in Trading Days, is the main measure: soon enough after the call to be about it. Fixed on
# 2026-12-24, before any result existed.
MAIN_HORIZON = 5
# With fewer, one Peer's own news would move the mean by more than a fifth.
MIN_PEERS = 5
# Daily returns behind a Beta. Fixed on 2026-12-25, after some adjusted figures of the first 8
# calls had been seen, so only calls announced later are an honest test of it (ADR 0008).
BETA_DAYS = 120

# Fixed before any result was seen (ADR 0008). Under these counts an interval would look
# more certain than the calls behind it.
MIN_CALLS_PER_SIDE = 5
MIN_WEEKS = 4
# The change rests on the newly avoided calls alone. With fewer, pure noise gave an interval
# that left out zero in 8 to 15 of 100 simulations instead of 5.
MIN_NEWLY_AVOIDED = 10
MIN_NEWLY_AVOIDED_WEEKS = 4
BOOTSTRAP_DRAWS = 2_000
# Any fixed number: the same calls must give the same interval every time.
BOOTSTRAP_SEED = 20261224
# With more draws than this in which a rule avoided or kept nothing, the calls of one side sit
# in too few weeks for the remaining draws to stand for all of them.
MAX_SKIPPED_SHARE = 0.05

# Why a return that touches a doubtful price is left out. The rule sees the prices alone, never
# what a call said or scored.
DOUBTFUL_PRICE = "a stored price it needs looks wrong"

# Adjusted Closes by ticker, then by Trading Day.
type Closes = Mapping[str, Mapping[date, Decimal]]


# On so few rows an idle day can be a halted share's.
MIN_IDLE_ROWS = 5


def trading_days_of(prices: Mapping[str, Mapping[date, DailyPrice]]) -> list[date]:
    """The days on which any of the Companies has a price; oldest first. A day whose every row has
    no volume and the close of the row before is none of them: the market was closed without being
    in the calendar yet, as after a president's death."""
    rows: Counter[date] = Counter()
    idle: Counter[date] = Counter()
    for own in prices.values():
        rows.update(own.keys())
        before: DailyPrice | None = None
        for day in sorted(own):
            price = own[day]
            if before and price.volume == 0 and price.share_price == before.share_price:
                idle[day] += 1
            before = price
    return sorted(day for day in rows if rows[day] != idle[day] or rows[day] < MIN_IDLE_ROWS)


def group_trading_days(prices: Mapping[str, Mapping[date, DailyPrice]]) -> list[date]:
    """The Trading Days of both groups of Peers. Before LARGER_GROUP_FROM the first Companies alone
    tell them, so that no price of an added one can move a day an earlier result rests on."""
    first = {ticker for tickers in FIRST_VALIDATION_GROUP.values() for ticker in tickers}
    earlier = {ticker: own for ticker, own in prices.items() if ticker in first} or prices
    return [
        *(day for day in trading_days_of(earlier) if day < LARGER_GROUP_FROM),
        *(day for day in trading_days_of(prices) if day >= LARGER_GROUP_FROM),
    ]


class Unmeasurable(Exception):
    """A return cannot be computed; the message is the reason, in plain words."""


def close_before(trading_days: Sequence[date], announced_at: datetime) -> date | None:
    """The last Trading Day whose close came strictly before the announcement."""
    moment = announced_at.astimezone(EASTERN)
    before = [day for day in trading_days if datetime.combine(day, MARKET_CLOSE, EASTERN) < moment]
    return before[-1] if before else None


def day_before_announcement(trading_days: Sequence[date], announced_at: datetime) -> date | None:
    """The last Trading Day before the announcement's date."""
    return last_day_before(trading_days, eastern_date(announced_at))


def last_day_before(trading_days: Sequence[date], day: date) -> date | None:
    index = bisect_left(trading_days, day)
    return trading_days[index - 1] if index else None


def reaction_start(
    trading_days: Sequence[date], announced_at: datetime, eps_result: EpsResult | None
) -> tuple[date | None, bool]:
    """The day whose close the reaction to an announcement starts from, and whether that is a
    day earlier than the SEC's time says."""
    before = close_before(trading_days, announced_at)
    if not _known_pre_market(announced_at, eps_result):
        return before, False
    earlier = day_before_announcement(trading_days, announced_at)
    return earlier, earlier != before


def _known_pre_market(announced_at: datetime, eps_result: EpsResult | None) -> bool:
    """Whether the EPS result says the release came before the open of the announcement's date.
    The SEC can accept a release hours after it was published, and then the day's own open and
    close already hold the news."""
    return (
        eps_result is not None
        and eps_result.report_time == "pre-market"
        and eps_result.reported_on == eastern_date(announced_at)
    )


def first_open_after(
    trading_days: Sequence[date], announced_at: datetime, eps_result: EpsResult | None
) -> date | None:
    """The first Trading Day whose open came strictly after the release."""
    if _known_pre_market(announced_at, eps_result):
        index = bisect_left(trading_days, eastern_date(announced_at))
        return trading_days[index] if index < len(trading_days) else None
    return next(
        (day for day in trading_days if datetime.combine(day, MARKET_OPEN, EASTERN) > announced_at),
        None,
    )


def _is_during_trading(trading_days: Sequence[date], announced_at: datetime) -> bool:
    moment = announced_at.astimezone(EASTERN)
    return moment.date() in trading_days and MARKET_OPEN <= moment.time() < MARKET_CLOSE


def opening_gap(
    prices: Mapping[date, DailyPrice],
    trading_days: Sequence[date],
    announced_at: datetime,
    eps_result: EpsResult | None,
) -> float | None:
    """The Opening Gap in percent, from the close the reaction starts from to the first open after
    the release.

    None without either price; for a release that came while the market was open, since anyone
    could trade on it before that open; and when the results were reported on an earlier day than
    the SEC accepted the release, since that close may already hold the news. None too when one
    of the prices looks wrong."""
    if reported_earlier(eps_result, eastern_date(announced_at)):
        return None
    if _is_during_trading(trading_days, announced_at) and not _known_pre_market(
        announced_at, eps_result
    ):
        return None
    before, _ = reaction_start(trading_days, announced_at, eps_result)
    opening = first_open_after(trading_days, announced_at, eps_result)
    if before is None or opening is None or doubts_of(prices).of_change(before, opening):
        return None
    start, end = prices.get(before), prices.get(opening)
    if start is None or not start.adjusted_close or end is None or not end.adjusted_open:
        return None
    return float((end.adjusted_open / start.adjusted_close - 1) * 100)


def is_in_time(read_at: datetime, announced_at: datetime, entry: date) -> bool:
    """Whether a reading was stored strictly before the entry day's close. One from before the
    announcement can only be a data error."""
    return announced_at <= read_at < datetime.combine(entry, MARKET_CLOSE, EASTERN)


def day_after_announcement(
    trading_days: Sequence[date], announced_at: datetime, later: int = 0
) -> date | None:
    """The entry day, the first Trading Day strictly after the announcement's date, or the one
    `later` Trading Days after it. None when the stored prices do not reach it yet."""
    index = bisect_right(trading_days, eastern_date(announced_at)) + later
    return trading_days[index] if index < len(trading_days) else None


def price_change(closes: Closes, ticker: str, start: date, end: date) -> float | None:
    """The Price Change in percent, or None when either day has no price: a gap is never
    filled from a neighbouring day. None too when a price it rests on looks wrong."""
    days = closes.get(ticker, {})
    if doubts_of(days).of_change(start, end):
        return None
    # A zero price is a broken row, and nothing can be divided by it.
    if not days.get(start) or not days.get(end):
        return None
    return float((days[end] / days[start] - 1) * 100)


@dataclass(frozen=True)
class PeerComparison:
    """A Company's Price Change next to its Peers', in percent."""

    own: float
    # Only those with a price on both days.
    peers: dict[str, float]

    @property
    def peers_mean(self) -> float:
        return fmean(self.peers.values())

    @property
    def relative(self) -> float:
        return self.own - self.peers_mean


def compare_with_peers(
    closes: Closes, ticker: str, peers: Collection[str], start: date, end: date
) -> PeerComparison:
    """The Price Changes from `start` to `end`; raises Unmeasurable."""
    own = price_change(closes, ticker, start, end)
    if own is None:
        if doubts_of(closes.get(ticker, {})).of_change(start, end):
            raise Unmeasurable(DOUBTFUL_PRICE)
        raise Unmeasurable("no price on a needed Trading Day")
    known = {
        peer: change
        for peer in peers
        if peer != ticker
        if (change := price_change(closes, peer, start, end)) is not None
    }
    if len(known) < MIN_PEERS:
        raise Unmeasurable(f"fewer than {MIN_PEERS} peers with prices")
    return PeerComparison(own, known)


def peer_relative_return(
    closes: Closes, ticker: str, peers: Collection[str], start: date, end: date
) -> float:
    """The Company's Price Change minus its Peers' mean one; raises Unmeasurable."""
    return compare_with_peers(closes, ticker, peers, start, end).relative


def beta(
    trading_days: Sequence[date],
    closes: Closes,
    ticker: str,
    peers: Collection[str],
    last_close: date,
) -> float | None:
    """The least squares slope of the share's daily returns on its Peers' mean daily return, over
    the 120 Trading Days that end with `last_close`.

    None when the share lacks any of the 121 closes, or when fewer than MIN_PEERS Peers have a
    return on any of the days; a day's mean is over the Peers that have one."""
    end = trading_days.index(last_close) + 1
    # One close more than returns: the first day's return needs the close before it.
    window = trading_days[max(0, end - BETA_DAYS - 1) : end]
    if len(window) <= BETA_DAYS:
        return None
    try:
        days = [
            compare_with_peers(closes, ticker, peers, before, day)
            for before, day in pairwise(window)
        ]
    except Unmeasurable:
        return None
    peer_means = [day.peers_mean for day in days]
    if len(set(peer_means)) == 1:
        return None  # Peers that never moved have no slope.
    return linear_regression(peer_means, [day.own for day in days]).slope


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


def spread_change(baseline: Sequence[Outcome], combined: Sequence[Outcome]) -> float | None:
    """The combined rule's spread minus the baseline's, on the same calls."""
    before, after = spread(baseline), spread(combined)
    return None if before is None or after is None else after - before


def newly_avoided(
    baseline: Sequence[Outcome], combined: Sequence[Outcome]
) -> list[tuple[Outcome, Outcome]]:
    """The calls that only the combined rule avoids, as both rules' outcomes."""
    pairs = zip(baseline, combined, strict=True)
    return [(before, after) for before, after in pairs if after.avoided and not before.avoided]


def spread_interval(outcomes: Collection[Outcome]) -> tuple[float, float] | None:
    """The spread's 95% percentile interval, or None when there are too few calls or weeks.

    It resamples whole announcement weeks, since calls in one week share the market's mood and
    each other's Peers: resampling single calls would make the interval too narrow."""
    weeks = _by_week(outcomes, lambda outcome: outcome.announced_on)
    if not _enough_calls(outcomes) or len(weeks) < MIN_WEEKS:
        return None
    return _middle_95_percent(_resample(weeks, spread))


def spread_change_interval(
    baseline: Sequence[Outcome], combined: Sequence[Outcome]
) -> tuple[float, float] | None:
    """The spread change's 95% percentile interval, or None when there are too few calls or
    weeks. `baseline` and `combined` list the same calls in the same order.

    Both rules are computed on the same resampled weeks: they agree on most calls, and what
    those calls did would otherwise count as doubt about the difference."""
    pairs = list(zip(baseline, combined, strict=True))
    weeks = _by_week(pairs, lambda pair: pair[0].announced_on)
    if not (_enough_calls(baseline) and _enough_calls(combined)) or len(weeks) < MIN_WEEKS:
        return None
    new = newly_avoided(baseline, combined)
    new_weeks = _by_week(new, lambda pair: pair[0].announced_on)
    if len(new) < MIN_NEWLY_AVOIDED or len(new_weeks) < MIN_NEWLY_AVOIDED_WEEKS:
        return None

    def change(drawn: Sequence[tuple[Outcome, Outcome]]) -> float | None:
        return spread_change([before for before, _ in drawn], [after for _, after in drawn])

    return _middle_95_percent(_resample(weeks, change))


def increment_interval(kept: Collection[Outcome]) -> tuple[float, float] | None:
    """The interval of the spread between the calls the baseline keeps, `avoided` telling those
    the signals flag. The flagged ones are the newly avoided calls, so it needs as many of them
    as the spread change does."""
    flagged = [outcome for outcome in kept if outcome.avoided]
    if len(flagged) < MIN_NEWLY_AVOIDED or announcement_weeks(flagged) < MIN_NEWLY_AVOIDED_WEEKS:
        return None
    return spread_interval(kept)


def announcement_weeks(outcomes: Collection[Outcome]) -> int:
    """In how many different weeks the calls were announced."""
    return len(_by_week(outcomes, lambda outcome: outcome.announced_on))


def _enough_calls(outcomes: Collection[Outcome]) -> bool:
    avoided = sum(outcome.avoided for outcome in outcomes)
    return min(avoided, len(outcomes) - avoided) >= MIN_CALLS_PER_SIDE


def _by_week[T](items: Collection[T], day_of: Callable[[T], date]) -> list[list[T]]:
    weeks: defaultdict[tuple[int, int], list[T]] = defaultdict(list)
    for item in items:
        year, week, _ = day_of(item).isocalendar()
        weeks[year, week].append(item)
    return [weeks[week] for week in sorted(weeks)]


def _resample[T](
    weeks: list[list[T]], statistic: Callable[[Sequence[T]], float | None]
) -> list[float | None]:
    """The statistic on each draw of as many weeks as there are, with repeats."""
    rng = random.Random(BOOTSTRAP_SEED)
    return [
        statistic([item for week in rng.choices(weeks, k=len(weeks)) for item in week])
        for _ in range(BOOTSTRAP_DRAWS)
    ]


def _middle_95_percent(draws: list[float | None]) -> tuple[float, float] | None:
    # A draw can hold only weeks in which nothing was avoided; it has no spread to count.
    known = [draw for draw in draws if draw is not None]
    if len(draws) - len(known) > MAX_SKIPPED_SHARE * len(draws):
        return None
    cuts = quantiles(known, n=40, method="inclusive")
    return cuts[0], cuts[-1]
