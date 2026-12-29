"""By when everything has to be run again so that no call is lost, for a developer who runs it by
hand: from the calls that are announced and unread, and from the day the next ones can come."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

import psycopg

from earnings_signals.calls import EASTERN, Announcement, FiscalQuarter, eastern_date, next_quarter
from earnings_signals.estimates import DAYS_BETWEEN, estimate_next
from earnings_signals.freshness import clocks
from earnings_signals.groups import Group, companies, group_of
from earnings_signals.readings import chosen_call_readings, find_announcements
from earnings_signals.returns import MARKET_CLOSE, day_after_announcement
from earnings_signals.stopping_rule import counts
from earnings_signals.trading_calendar import in_time_deadline, is_trading_day
from earnings_signals.update import announced_calls
from earnings_signals.validation import MAIN_HORIZON, _decision_made

# How much earlier than its estimated day a call is expected at most: the estimate is usually right
# within a week.
EARLIER_BY = timedelta(days=7)
# Longer than six Trading Days with the weekends and holidays between them, so an older call has no
# deadline ahead. The calendar need not reach back to it.
NEVER_OPEN_AFTER = timedelta(days=20)


@dataclass(frozen=True)
class OpenCall:
    """A call that no reading that counts is stored of."""

    ticker: str
    fiscal_quarter: FiscalQuarter
    # Of a call that is not announced yet, the earliest moment it is expected at.
    announced_at: datetime
    # Whether the Stopping Rule counts it once it is read.
    for_the_rule: bool
    is_announced: bool = True
    expected_on: date | None = None

    def __str__(self) -> str:
        name = f"{self.ticker} {self.fiscal_quarter}"
        if self.is_announced:
            return name
        if self.expected_on is None:
            return f"{name} (not announced yet)"
        return (
            f"{name} (not announced yet, expected about {self.expected_on}, perhaps a week earlier)"
        )


def find_open_calls(conn: psycopg.Connection, now: datetime) -> list[OpenCall]:
    """Raises Failure and psycopg.Error."""
    is_rule_open = _decision_made(conn) is None
    read = {key for key, chosen in chosen_call_readings(conn).items() if chosen.counts}
    found = [
        OpenCall(
            call.ticker,
            call.fiscal_quarter,
            announced_at,
            is_rule_open and group_of(call.ticker) is Group.VALIDATION,
        )
        for call, announced_at in announced_calls(conn, now - NEVER_OPEN_AFTER)
        if (call.ticker, call.fiscal_quarter) not in read
    ]
    for ticker in companies(Group.VALIDATION):
        coming = coming_call(find_announcements(conn, ticker), now, for_the_rule=is_rule_open)
        if coming is not None:
            found.append(coming)
    return found


def coming_call(
    announcements: Sequence[Announcement], now: datetime, *, for_the_rule: bool = True
) -> OpenCall | None:
    """The Company's next call, as early as it can be expected. None without any announcement."""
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
        max(now, datetime.combine(earliest, time(), EASTERN)),
        for_the_rule,
        is_announced=False,
        expected_on=expected_on,
    )


def lost_for_the_rule_at(announced_at: datetime) -> datetime:
    """The close from which the Stopping Rule no longer counts a call that was not read: that of the
    day its measured return ends on. Raises Failure outside the listed years."""
    day = eastern_date(announced_at)
    days: list[date] = []
    while (end := day_after_announcement(days, announced_at, later=MAIN_HORIZON)) is None:
        day += timedelta(days=1)
        if is_trading_day(day):
            days.append(day)
    return datetime.combine(end, MARKET_CLOSE, EASTERN)


def run_again_by(calls: Sequence[OpenCall], now: datetime) -> str:
    """The first deadline after `now` of each kind, the earlier one first, with the calls it is of.
    Raises Failure outside the listed years."""
    calls = [call for call in calls if now - call.announced_at < NEVER_OPEN_AFTER]
    in_time = [(in_time_deadline(call.announced_at), call) for call in calls]
    for_the_rule = [
        (lost_for_the_rule_at(call.announced_at), call)
        for call in calls
        if call.for_the_rule and counts(eastern_date(call.announced_at))
    ]
    kinds = [(in_time, "no longer In Time"), (for_the_rule, "lost for the Stopping Rule")]
    firsts = []
    for deadlines, what in kinds:
        ahead = [(at, call) for at, call in deadlines if at > now]
        if ahead:
            first = min(at for at, _ in ahead)
            firsts.append((first, _in_order([call for at, call in ahead if at == first]), what))
    if not firsts:
        return "No call is known or expected that a later run could lose."
    firsts.sort(key=lambda one: one[0])
    (at, first_calls, what), *rest = firsts
    line = f"Run again by {clocks(at)}: then {_named(first_calls)} {what}."
    for at, its_calls, what in rest:
        is_same = len(its_calls) == 1 and its_calls[0] == first_calls[0]
        # Its name is long only when it is not announced.
        named = "the same call is" if is_same and not its_calls[0].is_announced else None
        line += f" By {clocks(at)}, {named or _named(its_calls)} {what}."
    return line


def _in_order(calls: Sequence[OpenCall]) -> list[OpenCall]:
    """The announced ones first, then those that count for the rule."""
    return sorted(calls, key=lambda c: (not c.is_announced, not c.for_the_rule, c.ticker))


def _named(calls: Sequence[OpenCall]) -> str:
    first, *others = calls
    return f"{first} and {len(others)} more are" if others else f"{first} is"
