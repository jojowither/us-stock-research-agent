"""By when everything has to be run again so that no call is lost, for a developer who runs it by
hand: from the calls that are announced and unread, from the day the next ones can come, and from
how much one run can do."""

import math
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from enum import Enum

import psycopg

from earnings_signals import store
from earnings_signals.calls import (
    EASTERN,
    Announcement,
    FiscalQuarter,
    eastern_date,
    next_quarter,
    previous_quarter,
)
from earnings_signals.estimates import DAYS_BETWEEN, EXPECTED_DAYS_AHEAD, estimate_next
from earnings_signals.freshness import clocks
from earnings_signals.groups import Group, companies, group_of
from earnings_signals.readings import chosen_call_readings, find_announcements
from earnings_signals.stopping_rule import counts
from earnings_signals.trading_calendar import (
    MARKET_CLOSE,
    NEVER_COUNTED_AFTER,
    counting_deadline,
    entry_day,
    in_time_deadline,
)
from earnings_signals.update import announced_calls
from earnings_signals.validation import decision_made

# How much earlier than its estimated day a call is expected: of 85 past estimates 2 were further
# off, which NEVER_FURTHER is for.
EARLIER_BY = timedelta(days=7)
# While calls are expected, no date is named further ahead.
NEVER_FURTHER = timedelta(days=7)
# Coming calls are taken to come as early as they can, but at most this many a day in New York: the
# busiest day of the past year had 11 of the 90 Companies stored then, which is 22 of 190.
MOST_A_DAY = 22
# A run is taken to start this long before the clock time named.
_BEFORE = timedelta(minutes=1)
_A_DAY = timedelta(days=1)
# How far past the first deadline the runs are followed, for what waits by then.
_LOOK_AHEAD = timedelta(days=21)
_NAMED_COMPANIES = 10


@dataclass(frozen=True)
class OpenCall:
    """A call that no reading that counts is stored of."""

    ticker: str
    fiscal_quarter: FiscalQuarter
    # Of a call that is not announced yet, the earliest moment it can have come at unseen.
    announced_at: datetime
    # Whether the Stopping Rule counts it once it is read.
    for_the_rule: bool
    is_announced: bool = True
    expected_on: date | None = None
    # The quarters whose transcripts its reading still needs: its own and the previous one.
    to_fetch: tuple[FiscalQuarter, ...] = ()

    def __str__(self) -> str:
        name = f"{self.ticker} {self.fiscal_quarter}"
        if self.is_announced:
            return name
        if self.expected_on is None:
            return f"{name} (not announced yet)"
        return (
            f"{name} (not announced yet, expected about {self.expected_on}, perhaps a week earlier)"
        )


@dataclass(frozen=True)
class Capacity:
    """What the runs can do."""

    # Requests for transcripts a day in New York, and how many of today's are used.
    daily: int
    used_today: int
    # A run's --limit.
    readings: int


def find_open_calls(conn: psycopg.Connection, now: datetime) -> list[OpenCall]:
    """Raises Failure and psycopg.Error."""
    is_rule_open = decision_made(conn) is None
    read = {key for key, chosen in chosen_call_readings(conn).items() if chosen.counts}
    looks, long_ago = store.last_looks(conn), now - NEVER_COUNTED_AFTER
    unread: dict[str, list[OpenCall]] = {}
    for call, announced_at in announced_calls(conn, long_ago):
        if (call.ticker, call.fiscal_quarter) not in read:
            for_the_rule = is_rule_open and group_of(call.ticker) is Group.VALIDATION
            unread.setdefault(call.ticker, []).append(
                OpenCall(call.ticker, call.fiscal_quarter, announced_at, for_the_rule)
            )
    found: list[OpenCall] = []
    for group in Group:
        for ticker in companies(group):
            announcements = find_announcements(conn, ticker)
            calls = unread.get(ticker, [])
            coming = coming_call(
                announcements,
                # An older one can no longer be lost.
                max(looks.get(ticker, long_ago), long_ago),
                for_the_rule=is_rule_open and group is Group.VALIDATION,
            )
            if coming is not None:
                calls = [*calls, coming]
            checks = store.transcript_checks(conn, ticker)
            announced = {a.fiscal_quarter for a in announcements}
            found += [replace(call, to_fetch=_to_fetch(call, announced, checks)) for call in calls]
    return found


def _to_fetch(
    call: OpenCall,
    announced: set[FiscalQuarter],
    checks: Mapping[FiscalQuarter, tuple[bool, datetime]],
) -> tuple[FiscalQuarter, ...]:
    """The call is read once its own transcript is stored and the previous one was asked for."""
    previous = previous_quarter(call.fiscal_quarter)
    is_stored, _ = checks.get(call.fiscal_quarter, (False, None))
    needed = () if is_stored else (call.fiscal_quarter,)
    return (previous, *needed) if previous in announced and previous not in checks else needed


def not_covered(conn: psycopg.Connection, looked_since: datetime | None) -> list[str]:
    """The Companies of which a new announcement can be missing: without a stored one, or whose
    last look at the SEC failed. That is one before `looked_since`, when the run began that looked
    at every Company; None when none has."""
    looks = store.last_looks(conn)
    return [
        ticker
        for group in Group
        for ticker in companies(group)
        if ticker not in looks
        or (looked_since is not None and looks[ticker] < looked_since)
        or not find_announcements(conn, ticker)
    ]


def coming_call(
    announcements: Sequence[Announcement], looked_at: datetime, *, for_the_rule: bool = True
) -> OpenCall | None:
    """The Company's next call, as early as it can be expected: not before `looked_at`, when the SEC
    had no newer one. None without any announcement."""
    if not announcements:
        return None
    newest = max(announcements, key=lambda a: a.fiscal_quarter)
    estimate = estimate_next(announcements)
    if estimate is not None:
        expected_on, earliest = estimate.expected_on, estimate.expected_on - EARLIER_BY
    else:
        expected_on = None
        earliest = eastern_date(newest.announced_at) + timedelta(days=DAYS_BETWEEN.start)
    return OpenCall(
        newest.ticker,
        next_quarter(newest.fiscal_quarter),
        max(looked_at, datetime.combine(earliest, time(), EASTERN)),
        for_the_rule,
        is_announced=False,
        expected_on=expected_on,
    )


class _Kind(Enum):
    """What a call loses by being read late: what it no longer counts for, and in words."""

    IN_TIME = "In Time", "no longer In Time"
    RULE = "the Stopping Rule", "lost for the Stopping Rule"

    def __init__(self, counts_for: str, lost: str) -> None:
        self.counts_for = counts_for
        self.lost = lost


@dataclass(frozen=True)
class _Due:
    """An open call with its deadlines ahead."""

    call: OpenCall
    comes_at: datetime
    deadlines: Mapping[_Kind, datetime]

    def next_deadline(self, now: datetime) -> datetime | None:
        """What the order of work goes by, for transcripts and readings alike."""
        return min((at for at in self.deadlines.values() if at > now), default=None)


@dataclass(frozen=True)
class _Loss:
    """What is lost when the next run comes too late."""

    kind: _Kind
    # The last moment to start again at, with one run a day from then on.
    start_by: datetime
    # Those lost when it is a day later.
    calls: list[OpenCall]
    # Whether the run at that moment is not enough for them.
    needs_more_runs: bool


@dataclass(frozen=True)
class _Runs:
    """What one run a day leads to."""

    lost: dict[_Kind, set[OpenCall]]
    read_at: dict[OpenCall, datetime]
    # The most readings one of them makes.
    most_readings: int
    # Whether the first one has anything to ask for or to read.
    is_first_of_use: bool


def run_again_by(calls: Sequence[OpenCall], now: datetime, capacity: Capacity) -> str:
    """By when to run again for each kind of loss, the earlier one first: the last moment from which
    one run a day still saves every call that runs from now on would. Raises Failure outside the
    listed years."""
    due = _due_calls(calls, now)
    latest = now + NEVER_FURTHER if _is_season(calls, now) else None
    losses = _find_losses(due, now, capacity, capacity.readings)
    lost_anyway = _announced_lost(due, now, capacity, capacity.readings)
    lines = [_dates(losses, latest), *_lost_anyway(lost_anyway)]
    if _is_held_up_by_readings(due, now, capacity, losses, lost_anyway, latest):
        starts = [
            now,
            *(loss.start_by - _BEFORE for loss in _find_losses(due, now, capacity, None)),
        ]
        most = max(_run_daily(due, start, now, capacity, None).most_readings for start in starts)
        runs = max(2, math.ceil(most / capacity.readings))
        lines.append(
            f"{capacity.readings} readings a run are too few for later dates or for all calls: "
            f"--limit {runs * capacity.readings}, or {runs} runs a day, should do."
        )
    return " ".join(lines)


def describe_not_covered(tickers: Sequence[str]) -> str:
    named = ", ".join(tickers[:_NAMED_COMPANIES])
    if len(tickers) > _NAMED_COMPANIES:
        named += f" and {len(tickers) - _NAMED_COMPANIES} more"
    return f"Not covered, for want of an announcement or of a look at the SEC that worked: {named}."


def _is_season(calls: Sequence[OpenCall], now: datetime) -> bool:
    soon = now + timedelta(days=EXPECTED_DAYS_AHEAD) - EARLIER_BY
    return any(not call.is_announced and call.announced_at <= soon for call in calls)


def _due_calls(calls: Sequence[OpenCall], now: datetime) -> list[_Due]:
    """The calls with a deadline ahead, the coming ones spread over the days they can come on."""
    found = []
    a_day: Counter[date] = Counter()
    for call in sorted(calls, key=lambda c: (not c.is_announced, c.announced_at, c.ticker)):
        if now - call.announced_at >= NEVER_COUNTED_AFTER and call.is_announced:
            continue
        comes_at = call.announced_at
        if call.is_announced:
            a_day[eastern_date(comes_at)] += 1
        else:
            while a_day[eastern_date(comes_at)] >= MOST_A_DAY:
                comes_at = _next_trading_day(comes_at)
            a_day[eastern_date(comes_at)] += 1
        deadlines = {_Kind.IN_TIME: _deadline_ahead(in_time_deadline, call, comes_at, now)}
        if call.for_the_rule and counts(eastern_date(comes_at)):
            deadlines[_Kind.RULE] = _deadline_ahead(counting_deadline, call, comes_at, now)
        ahead = {kind: at for kind, at in deadlines.items() if at is not None}
        if ahead:
            found.append(_Due(call, comes_at, ahead))
    return found


def _next_trading_day(moment: datetime) -> datetime:
    return datetime.combine(entry_day(moment), time(), EASTERN)


def _deadline_ahead(
    deadline: Callable[[datetime], datetime], call: OpenCall, comes_at: datetime, now: datetime
) -> datetime | None:
    """The deadline of a call that comes then, None when it has passed. A coming call can also have
    come on a later day, so the first deadline ahead is what can still be missed."""
    while (at := deadline(comes_at)) <= now:
        if call.is_announced:
            return None
        comes_at = _next_trading_day(comes_at)
    return at


def _find_losses(
    due: Sequence[_Due], now: datetime, capacity: Capacity, readings: int | None
) -> list[_Loss]:
    at_best = _run_daily(due, now, now, capacity, readings)
    losses = []
    for kind in _Kind:
        savable = [
            one.deadlines[kind]
            for one in due
            if kind in one.deadlines and one.call not in at_best.lost[kind]
        ]
        if not savable:
            continue
        # The run a day after the first deadline loses at least its call.
        start_by = min(savable)
        followed = [one for one in due if one.comes_at < start_by + _LOOK_AHEAD]
        lost = {
            one.call
            for one in due
            if one.deadlines.get(kind) == start_by and one.call not in at_best.lost[kind]
        }
        while start_by - _BEFORE > now:
            # A call that comes later than it can still goes before those that are no longer new.
            runs = _run_daily(
                followed,
                start_by - _BEFORE,
                now,
                capacity,
                readings,
                coming_first=kind is _Kind.RULE,
            )
            if not (more := runs.lost[kind] - at_best.lost[kind]):
                break
            lost, start_by = more, start_by - _A_DAY
        else:
            # Of no use now, a run is of use again tomorrow, with that day's requests.
            start_by = now if at_best.is_first_of_use else _tomorrow(now)
            runs = at_best
        needs_more_runs = any(runs.read_at.get(call, now) > start_by for call in lost)
        losses.append(_Loss(kind, start_by, _in_order(list(lost)), needs_more_runs))
    return losses


def _tomorrow(now: datetime) -> datetime:
    return datetime.combine(eastern_date(now) + _A_DAY, MARKET_CLOSE, EASTERN)


def _next_run(after: datetime) -> datetime:
    """The next moment just before 16:00 in New York."""
    today = datetime.combine(eastern_date(after), MARKET_CLOSE, EASTERN) - _BEFORE
    return today if today > after else today + _A_DAY


def _run_daily(
    due: Sequence[_Due],
    start: datetime,
    now: datetime,
    capacity: Capacity,
    readings: int | None,
    *,
    coming_first: bool = False,
) -> _Runs:
    """Runs at `start` and then just before each 16:00 in New York, in the order of work of the
    transcripts and of the readings: the first deadline ahead first, and then the previous
    transcripts of the calls to come. EPS results come after all of these. With `coming_first`,
    calls that are not announced yet go before those that are."""
    fetched: set[tuple[str, FiscalQuarter]] = set()
    used = Counter({eastern_date(now): capacity.used_today})
    read_at: dict[OpenCall, datetime] = {}
    end = max((at for one in due for at in one.deadlines.values()), default=start)
    most, run_at, is_first_of_use = 0, start, False
    while run_at < end:
        there = [
            (deadline, one)
            for one in due
            # One that can come from the last look on is not there at a run at that moment.
            if one.comes_at < run_at
            and one.call not in read_at
            and (deadline := one.next_deadline(run_at)) is not None
        ]
        there.sort(key=lambda each: (coming_first and each[1].call.is_announced, each[0]))
        missing = [(one.call.ticker, q) for _, one in there for q in one.call.to_fetch]
        missing += [
            (one.call.ticker, quarter)
            for one in due
            if one.comes_at >= run_at
            for quarter in one.call.to_fetch
            if quarter != one.call.fiscal_quarter
        ]
        to_ask = [item for item in dict.fromkeys(missing) if item not in fetched]
        today = eastern_date(run_at)
        asked = to_ask[: max(0, capacity.daily - used[today])]
        used[today] += len(asked)
        fetched.update(asked)
        ready = [
            one.call
            for _, one in there
            if all((one.call.ticker, quarter) in fetched for quarter in one.call.to_fetch)
        ][:readings]
        read_at |= dict.fromkeys(ready, run_at)
        most = max(most, len(ready))
        if run_at == start:
            is_first_of_use = bool(asked or ready)
        run_at = _next_run(run_at)
    lost = {
        kind: {
            one.call
            for one in due
            if kind in one.deadlines and read_at.get(one.call, end) >= one.deadlines[kind]
        }
        for kind in _Kind
    }
    return _Runs(lost, read_at, most, is_first_of_use)


def _announced_lost(
    due: Sequence[_Due], now: datetime, capacity: Capacity, readings: int | None
) -> dict[_Kind, list[OpenCall]]:
    """The announced calls that even a run a day from now on loses."""
    lost = _run_daily(due, now, now, capacity, readings).lost
    return {kind: _in_order([call for call in lost[kind] if call.is_announced]) for kind in _Kind}


def _is_held_up_by_readings(
    due: Sequence[_Due],
    now: datetime,
    capacity: Capacity,
    losses: Sequence[_Loss],
    lost_anyway: Mapping[_Kind, list[OpenCall]],
    latest: datetime | None,
) -> bool:
    """Whether more readings a run would name a later date or save a call that is announced."""

    def dates(found: Sequence[_Loss]) -> dict[_Kind, datetime]:
        return {
            one.kind: one.start_by if latest is None else min(one.start_by, latest) for one in found
        }

    if _announced_lost(due, now, capacity, None) != lost_anyway:
        return True
    return dates(_find_losses(due, now, capacity, None)) != dates(losses)


def _dates(losses: Sequence[_Loss], latest: datetime | None) -> str:
    parts: list[str] = []
    named: list[OpenCall] = []
    for loss in sorted(losses, key=lambda one: one.start_by):
        if latest is not None and loss.start_by > latest:
            if parts:
                parts.append(f"For {loss.kind.counts_for}, {_weekly(latest)}")
            continue
        # Its name is long only when it is not announced.
        is_same = len(loss.calls) == 1 and loss.calls == named and not named[0].is_announced
        who = "the same call is" if is_same else _named(loss.calls)
        by = clocks(loss.start_by) + (" and then every day" if loss.needs_more_runs else "")
        if parts:
            parts.append(f"By {by}, {who} {loss.kind.lost}.")
        else:
            parts.append(f"Run again by {by}: then {who} {loss.kind.lost}.")
        named = loss.calls
    if parts:
        return " ".join(parts)
    if latest is not None:
        return f"R{_weekly(latest)[1:]}"
    return "No call is known or expected that a later run could lose."


def _weekly(latest: datetime) -> str:
    return (
        f"run again by {clocks(latest)}: calls are expected, and one can come earlier than "
        "estimated."
    )


def _lost_anyway(lost: Mapping[_Kind, list[OpenCall]]) -> list[str]:
    return [
        f"Even with a run every day from now on, {_named(calls)} {kind.lost}."
        for kind, calls in lost.items()
        if calls
    ]


def _in_order(calls: Sequence[OpenCall]) -> list[OpenCall]:
    """The announced ones first, then those that count for the rule."""
    return sorted(calls, key=lambda c: (not c.is_announced, not c.for_the_rule, c.ticker))


def _named(calls: Sequence[OpenCall]) -> str:
    first, *others = calls
    return f"{first} and {len(others)} more are" if others else f"{first} is"
