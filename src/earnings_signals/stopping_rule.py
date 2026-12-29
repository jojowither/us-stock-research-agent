"""The Signal Card and the Stopping Rule: when the Caution Score is judged, once, and when the
validation gives up. Written down on 2026-12-25 and last changed on 2026-12-29, both before any
call it counts was announced (ADR 0008), so changing a value here after such a call has been seen
would fit the rule to the result."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from pydantic import BaseModel

from earnings_signals.calls import eastern_date
from earnings_signals.checks import increment_of
from earnings_signals.reading_log import was_in_time
from earnings_signals.validation_report import (
    CallResult,
    Decision,
    Increment,
    Rule,
    SignalCard,
    WaitingCall,
)

FIXED_ON = date(2026, 12, 25)
# When the developer confirmed the rule as it stands here. None would make it a proposal again,
# which decides nothing.
CONFIRMED_ON: date | None = date(2026, 12, 29)
# Only calls announced on a later date in New York count.
COUNTED_AFTER = date(2026, 12, 25)
NEEDED = 40
ENDS_ON = date(2028, 12, 31)
# A day is looked at only once it is this old. Prices carry no time of arrival, so a call counts
# from its fifth day even when that day's prices came later; and a run in the middle of a day sees
# only a part of what arrives on it. Either would let the day of the run change the decision.
SETTLED_AFTER = timedelta(days=7)
# After each round of announcements. A review looks at the counts; it decides nothing.
REVIEW_DATES = (
    date(2027, 3, 31),
    date(2027, 6, 30),
    date(2027, 9, 30),
    date(2027, 12, 31),
    date(2028, 3, 31),
    date(2028, 6, 30),
    date(2028, 9, 30),
    ENDS_ON,
)


@dataclass(frozen=True)
class KnownCall:
    """One measured call as it could be judged from `known_on` on. A call for which something it
    rests on arrives after that is there again: as it was until `replaced_on`, and as it is from
    then."""

    call: CallResult
    known_on: date
    replaced_on: date | None = None


class DecisionMade(BaseModel):
    """The one decision, as the report that made it holds it."""

    decision: Decision
    decided_on: date
    decided_by: Increment
    due_since: date | None = None
    known_at_confirmation: int | None = None


@dataclass(frozen=True)
class _Due:
    """What the rule says, whoever runs it and whenever."""

    decision: Decision
    since: date
    increment: Increment


def signal_card(
    known: Sequence[KnownCall],
    *,
    waiting: Sequence[WaitingCall],
    read_too_late: int,
    announced: int,
    in_time: int,
    comparisons: int,
    eps_condition_fixed_on: date,
    today: date,
    made: DecisionMade | None,
    waits_for_prices: bool = False,
) -> SignalCard:
    """`waiting`, `read_too_late`, `announced` and `in_time` are only of the calls announced late
    enough to count here, and `known` has none of those read too late.
    `made` is the decision of an earlier report: it stands even when a figure it rests on was
    corrected since. `waits_for_prices`: a call that counts lacks prices that other shares have
    already, or stored ones may have been corrected since, so a later run could find another
    decision."""
    counted = [one for one in known if counts(eastern_date(one.call.announced_at))]
    current = _as_of(counted, today)
    known_at_confirmation = None
    if CONFIRMED_ON is not None:
        known_at_confirmation = sum(map(_is_newly_avoided, _as_of(counted, CONFIRMED_ON)))
    due = None if waits_for_prices else _due(counted, today)
    # An unconfirmed rule may still be changed, so what it says is not a decision to be kept.
    if made is None and due is not None and CONFIRMED_ON is not None:
        made = DecisionMade(
            decision=due.decision,
            decided_on=today,
            decided_by=due.increment,
            due_since=due.since,
            known_at_confirmation=known_at_confirmation,
        )
    if made is not None:
        decision, due_since = made.decision, made.due_since
        known_at_confirmation = made.known_at_confirmation
    elif due is not None:
        decision, due_since = Decision.DUE, due.since
    else:
        decision, due_since = Decision.NOT_YET, None
    return SignalCard(
        fixed_on=FIXED_ON,
        eps_condition_fixed_on=eps_condition_fixed_on,
        confirmed_on=CONFIRMED_ON,
        known_at_confirmation=known_at_confirmation,
        counted_after=COUNTED_AFTER,
        comparisons=comparisons,
        announced=announced,
        in_time=in_time,
        waiting_for_release=list(waiting),
        read_too_late=read_too_late,
        increment=increment_of(current),
        needed=NEEDED,
        ends_on=ENDS_ON,
        next_review_on=next((day for day in REVIEW_DATES if day >= today), None)
        if decision is Decision.NOT_YET
        else None,
        decision=decision,
        due_since=due_since,
        decided_on=None if made is None else made.decided_on,
        decided_by=None if made is None else made.decided_by,
    )


def counts(announced_on: date) -> bool:
    return announced_on > COUNTED_AFTER


def read_before_the_result(call: CallResult) -> bool:
    """Whether the call was read before the close that its five days end at. Someone who picks the
    calls to read after it can pick them by their returns, and so make a useless score pass."""
    return was_in_time(
        call.read_at,
        announced_at=call.announced_at,
        entry=call.main.exit_day,
        migrated=call.migrated,
    )


def _as_of(known: Sequence[KnownCall], day: date) -> list[CallResult]:
    """The calls known on `day`, as they were known then, by announcement."""
    then = [
        one.call
        for one in known
        if one.known_on <= day and (one.replaced_on is None or day < one.replaced_on)
    ]
    return sorted(then, key=lambda call: (call.announced_at, call.ticker))


def _due(counted: Sequence[KnownCall], today: date) -> _Due | None:
    """None before the rule has an answer. It goes through the days one by one, each with only what
    was known on it, and stops at the first that decides. So a run on that day and one a year later
    find the same."""
    last = min(today - SETTLED_AFTER, ENDS_ON)
    for day in sorted({one.known_on for one in counted if one.known_on <= last}):
        increment = _deciding_increment(_as_of(counted, day))
        if increment is not None:
            passed = increment.low is not None and increment.low > 0
            return _Due(Decision.KEEP if passed else Decision.RETIRE, day, increment)
    if last < ENDS_ON:
        return None
    return _Due(Decision.NOT_MEASURED, ENDS_ON, increment_of(_as_of(counted, ENDS_ON)))


def _deciding_increment(calls: Sequence[CallResult]) -> Increment | None:
    """The increment of the first calls by announcement that hold NEEDED newly avoided ones and
    are spread widely enough for an interval; None when there are none such. Whether there is an
    interval depends on which calls are flagged and on their weeks, never on their returns."""
    newly = 0
    for end, call in enumerate(calls, start=1):
        newly += _is_newly_avoided(call)
        if newly >= NEEDED and (increment := increment_of(calls[:end])).low is not None:
            return increment
    return None


def _is_newly_avoided(call: CallResult) -> bool:
    return Rule.SIGNALS_ONLY in call.avoided_by and Rule.BASELINE not in call.avoided_by
