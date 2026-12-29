"""The Increment, the Signal Card and its one decision, on made-up measured calls."""

import random
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pytest

from earnings_signals import returns, stopping_rule, validation
from earnings_signals.calls import Announcement, EpsResult
from earnings_signals.checks import increment_of
from earnings_signals.groups import Group, companies
from earnings_signals.outlook_result import EpsCondition, NoResults, ResultAgainst
from earnings_signals.reading_log import ChosenReading, LoggedReading, Standing
from earnings_signals.release_numbers import EpsBasis, OutlookState
from earnings_signals.returns import Outcome, spread_change
from earnings_signals.signals import Guidance
from earnings_signals.stopping_rule import (
    CONFIRMED_ON,
    COUNTED_AFTER,
    ENDS_ON,
    NEEDED,
    REVIEW_DATES,
    SETTLED_AFTER,
    DecisionMade,
    KnownCall,
    read_before_the_result,
    signal_card,
)
from earnings_signals.validation import MeasuredCall, Stored, known_calls, rules_avoiding
from earnings_signals.validation_report import (
    CallResult,
    Decision,
    HorizonReturn,
    SignalCard,
    WaitingCall,
)

# Both releases are read and the Company met its outlook.
SETTLED = EpsCondition(
    basis=EpsBasis.NON_GAAP,
    low=Decimal(1),
    high=Decimal(1),
    reported=Decimal(1),
    against=ResultAgainst.WITHIN,
    not_known=None,
    waits_for=None,
)
WAITING = EpsCondition(
    basis=None,
    low=None,
    high=None,
    reported=None,
    against=None,
    not_known=NoResults.BEFORE_NOT_READ,
    waits_for="2026Q4",
)
FIRST_MONDAY = date(2027, 1, 4)
TODAY = date(2027, 12, 1)
LONG_AFTER = ENDS_ON + timedelta(days=60)


@pytest.fixture(autouse=True)
def confirmed(monkeypatch):
    """As if the developer had confirmed the rule in time, and with a shorter season."""
    monkeypatch.setattr(stopping_rule, "CONFIRMED_ON", date(2027, 1, 2))
    monkeypatch.setattr(stopping_rule, "NEEDED", 20)


def test_an_unconfirmed_rule_makes_no_decision(monkeypatch):
    monkeypatch.setattr(stopping_rule, "CONFIRMED_ON", None)
    after = ENDS_ON + SETTLED_AFTER

    before = card_of(season(19))
    assert (before.decision, before.confirmed_on) == (Decision.NOT_YET, None)
    for card in (card_of(season(20)), card_of(season(19), today=after)):
        assert (card.decision, card.decided_on, card.decided_by) == (Decision.DUE, None, None)
        assert (card.next_review_on, card.known_at_confirmation) == (None, None)
        assert card.due_since is not None
    assert card_of(season(20)).increment.flagged == 20


@pytest.mark.parametrize(("weeks", "known"), [(0, 0), (1, 1), (19, 19), (20, 20), (30, 20)])
def test_the_card_says_how_much_was_known_when_the_rule_was_confirmed(monkeypatch, weeks, known):
    # The call of each week is known on the Tuesday of the next.
    confirmed_on = FIRST_MONDAY + timedelta(weeks=weeks, days=1)
    monkeypatch.setattr(stopping_rule, "CONFIRMED_ON", confirmed_on)

    decided = card_of(season(20))
    assert (decided.decision, decided.known_at_confirmation) == (Decision.KEEP, known)

    unmeasured = card_of(season(19), today=LONG_AFTER)
    assert unmeasured.decision is Decision.NOT_MEASURED
    assert unmeasured.known_at_confirmation == min(known, 19)
    assert card_of(season(5), today=TODAY).known_at_confirmation == min(known, 5)


def call(
    day: date,
    relative: float,
    *,
    baseline: bool = False,
    flagged: bool = False,
    in_time: bool = True,
    ticker: str = "NVDA",
    read_on: date | None = None,
) -> CallResult:
    announced_at = datetime(day.year, day.month, day.day, 21, 30, tzinfo=UTC)
    avoiding = rules_avoiding(baseline=baseline, flagged=flagged)
    return CallResult(
        ticker=ticker,
        fiscal_quarter="2027Q1",
        announced_at=announced_at,
        entry_day=day + timedelta(days=1),
        main=HorizonReturn(
            trading_days=5,
            exit_day=day + timedelta(days=8),
            own=relative + 50,  # Far off, so reading it instead would show.
            peers_mean=50,
            relative=relative,
        ),
        secondary=None,
        peers=[],
        relative_without_announcing=None,
        beta=None,
        relative_beta_adjusted=None,
        signals=[],
        eps_condition=SETTLED,
        eps=None,
        eps_pair_basis=None,
        release_guidance=Guidance.NONE,
        outlook=OutlookState.NONE,
        next_quarter_change=None,
        reaction=0,
        reaction_vs_peers=0,
        caution_score=0,
        avoided_by=sorted(avoiding),
        avoided_by_old_definition=None,
        avoided_with_new_period_outlook=None,
        avoided_with_analysts_estimate=False,
        read_at=announced_at
        if read_on is None
        else datetime(read_on.year, read_on.month, read_on.day, 12, tzinfo=UTC),
        in_time=in_time,
        migrated=False,
        opening_gap=None,
        cost_percent=None,
    )


def spread_over(weeks: int, count: int, relative: float, **fields: Any) -> list[CallResult]:
    """`count` calls, one a week, starting again after `weeks`."""
    return [
        call(FIRST_MONDAY + timedelta(weeks=i % weeks), relative, **fields) for i in range(count)
    ]


def test_the_increment_shows_laggards_the_main_measure_hides():
    """The example of issue #85."""
    calls = [
        *spread_over(5, 10, -8, baseline=True),
        *spread_over(5, 10, -3, flagged=True),
        *spread_over(5, 90, 1),
    ]

    found = increment_of(calls)

    assert (found.flagged, found.flagged_weeks, found.unflagged, found.overlap) == (10, 5, 90, 0)
    assert (found.unflagged_mean, found.flagged_mean) == (1, -3)
    assert (found.value, found.low, found.high) == (4, 4, 4)
    before = [Outcome(FIRST_MONDAY, "baseline" in c.avoided_by, c.main.relative) for c in calls]
    after = [
        Outcome(FIRST_MONDAY, "baseline_plus_signals" in c.avoided_by, c.main.relative)
        for c in calls
    ]
    assert spread_change(before, after) == pytest.approx(-2.1)


def test_with_full_overlap_there_is_no_increment_rather_than_one_of_zero():
    found = increment_of(
        [*spread_over(5, 20, -8, baseline=True, flagged=True), *spread_over(5, 90, 1)]
    )

    assert (found.flagged, found.unflagged, found.overlap) == (0, 90, 20)
    assert (found.value, found.low, found.high) == (None, None, None)
    assert (found.flagged_mean, found.unflagged_mean) == (None, None)


def test_overlap_and_calls_of_the_baseline_are_in_neither_group():
    calls = [*spread_over(4, 10, -3, flagged=True), *spread_over(4, 5, 1)]
    others = [
        *spread_over(4, 7, -90, baseline=True, flagged=True),
        *spread_over(4, 6, -70, baseline=True),
    ]

    assert increment_of([*calls, *others]) == increment_of(calls).model_copy(update={"overlap": 7})


@pytest.mark.parametrize(
    ("flagged", "weeks", "unflagged", "known"),
    [
        (10, 4, 5, True),
        (9, 4, 5, False),
        (10, 3, 5, False),
        (10, 4, 4, False),
        (0, 4, 20, False),
        (20, 4, 0, False),
        (0, 4, 0, False),
    ],
)
def test_figures_need_the_minimum_sample_and_counts_do_not(flagged, weeks, unflagged, known):
    found = increment_of(
        [*spread_over(weeks, flagged, -3, flagged=True), *spread_over(5, unflagged, 1)]
    )

    assert (found.flagged, found.unflagged) == (flagged, unflagged)
    assert found.flagged_weeks == min(flagged, weeks)
    figures = (found.flagged_mean, found.unflagged_mean, found.value, found.low, found.high)
    assert figures == ((-3, 1, 4, 4, 4) if known else (None,) * 5)


def test_without_an_interval_no_average_is_shown_either():
    # The sample is met, but in most draws of 14 weeks the only week with unflagged calls is rare.
    calls = [*spread_over(14, 14, -3, flagged=True), *spread_over(1, 5, 1)]

    assert increment_of(calls).value is None


def test_flagged_calls_not_in_time_count_and_are_told_apart():
    calls = [
        *spread_over(5, 10, -3, flagged=True),
        *spread_over(5, 2, -3, flagged=True, in_time=False),
        *spread_over(5, 5, 1, in_time=False),
        *spread_over(5, 1, 1, flagged=True, baseline=True, in_time=False),
    ]

    found = increment_of(calls)

    assert (found.flagged, found.flagged_not_in_time) == (12, 2)


def as_known(calls: list[CallResult]) -> list[KnownCall]:
    """Each call from its fifth day, those left out that were read too late."""
    return [KnownCall(c, c.main.exit_day) for c in calls if read_before_the_result(c)]


def card_of(
    calls: list[CallResult],
    today: date = TODAY,
    made: DecisionMade | None = None,
    known: list[KnownCall] | None = None,
    waiting: Sequence[CallResult] = (),
    waits_for_prices: bool = False,
) -> SignalCard:
    return signal_card(
        as_known(calls) if known is None else known,
        waiting=[
            WaitingCall(ticker=c.ticker, fiscal_quarter=c.fiscal_quarter, release_of="2026Q4")
            for c in waiting
        ],
        read_too_late=sum(
            stopping_rule.counts(c.announced_at.date()) and not read_before_the_result(c)
            for c in calls
        ),
        announced=100,
        in_time=50,
        comparisons=9,
        eps_condition_fixed_on=date(2026, 12, 28),
        today=today,
        made=made,
        waits_for_prices=waits_for_prices,
    )


def test_no_decision_is_made_while_a_call_waits_for_prices():
    """The next run may find another one with it."""
    waits = card_of(season(20), waits_for_prices=True)
    assert (waits.decision, waits.due_since) == (Decision.NOT_YET, None)
    assert waits.increment.flagged == 20

    assert card_of(season(20)).decision is Decision.KEEP
    # One made before stands.
    increment = card_of(season(20)).increment
    made = DecisionMade(decision=Decision.RETIRE, decided_on=TODAY, decided_by=increment)
    assert card_of(season(20), made=made, waits_for_prices=True).decision is Decision.RETIRE


def season(newly: int, relative: float = -3) -> list[CallResult]:
    """One flagged call a week that the baseline keeps, each with two unflagged beside it."""
    return [
        found
        for week in range(newly)
        for day in [FIRST_MONDAY + timedelta(weeks=week)]
        for found in (
            call(day, relative, flagged=True, ticker="AMD"),
            call(day, 1, ticker="ADI"),
            call(day, 1, ticker="ADBE"),
        )
    ]


def test_the_19th_newly_avoided_call_decides_nothing_and_the_20th_does():
    before, at = card_of(season(19)), card_of(season(20))

    assert (before.decision, before.decided_on, before.decided_by) == (Decision.NOT_YET, None, None)
    assert before.increment.low == 4  # An interval alone decides nothing.
    assert before.next_review_on == date(2027, 12, 31)
    assert (at.decision, at.decided_on, at.next_review_on) == (Decision.KEEP, TODAY, None)
    assert at.decided_by == at.increment
    assert at.increment.flagged == at.needed == 20


def test_the_rule_the_developer_confirmed_decides_at_the_40th_call(monkeypatch):
    monkeypatch.setattr(stopping_rule, "NEEDED", NEEDED)
    before, at = card_of(season(39)), card_of(season(40))

    assert (before.decision, before.increment.flagged) == (Decision.NOT_YET, 39)
    assert (at.decision, at.increment.flagged, at.needed) == (Decision.KEEP, 40, 40)
    assert CONFIRMED_ON == date(2026, 12, 29)


@pytest.mark.parametrize("extra", [-100, 100])
def test_the_21st_call_changes_nothing_even_when_it_is_there_from_the_start(extra):
    last = FIRST_MONDAY + timedelta(weeks=20)
    later = [
        call(last, extra, flagged=True),
        *(call(last, -extra, ticker=ticker) for ticker in ("ADI", "ADBE", "NET")),
    ]
    at = card_of(season(20))

    card = card_of([*later, *season(20)])

    assert (card.decision, card.decided_by) == (at.decision, at.decided_by)
    assert card.increment.flagged == 21


@pytest.mark.parametrize(("relative", "decision"), [(3, Decision.RETIRE), (1, Decision.RETIRE)])
def test_the_score_is_retired_unless_the_interval_lies_above_zero(relative, decision):
    card = card_of(season(20, relative))

    assert card.decision is decision
    assert card.decided_by is not None
    assert card.decided_by.low == 1 - relative


def test_an_interval_that_only_reaches_above_zero_does_not_pass():
    calls = [*season(19, relative=-1), *season(20, relative=30)[-3:]]

    card = card_of(calls)

    assert card.decided_by is not None
    assert card.decided_by.low is not None
    assert card.decided_by.high is not None
    assert card.decided_by.low < 0 < card.decided_by.high
    assert card.decision is Decision.RETIRE


def test_twenty_calls_in_too_few_weeks_wait_for_an_interval():
    narrow = spread_over(3, 20, -3, flagged=True) + spread_over(3, 20, 1)
    fourth = FIRST_MONDAY + timedelta(weeks=3)
    kept = call(fourth, 1, ticker="ADI")
    flagged = call(fourth + timedelta(days=1), -3, flagged=True)
    beyond = call(fourth + timedelta(days=2), 500, flagged=True)

    assert card_of(narrow).decision is Decision.NOT_YET
    # A fourth week without a flagged call does not help.
    assert card_of([*narrow, kept]).decision is Decision.NOT_YET
    card = card_of([*narrow, kept, flagged, beyond])

    assert card.decision is Decision.KEEP
    assert card.due_since == flagged.main.exit_day
    assert card.decided_by is not None
    assert (card.decided_by.flagged, card.decided_by.flagged_weeks) == (21, 4)
    # The last day comes first when no interval does.
    assert card_of(narrow, today=LONG_AFTER).decision is Decision.NOT_MEASURED


@pytest.mark.parametrize("returns", [(-20, 20), (20, -20), (0, 0)])
def test_when_the_decision_is_made_never_depends_on_returns(returns):
    flagged, kept = returns
    calls = spread_over(3, 22, flagged, flagged=True) + spread_over(9, 30, kept)
    calls += [
        call(FIRST_MONDAY + timedelta(weeks=w), flagged, flagged=True, ticker="MU")
        for w in range(3, 9)
    ]

    assert card_of(calls).due_since == FIRST_MONDAY + timedelta(weeks=3, days=8)


@pytest.mark.parametrize(
    ("read_at", "counts"),
    [
        # The fifth day after the call of Monday 4 January 2027, at 16:00 in New York.
        (datetime(2027, 1, 12, 20, 59, 59, tzinfo=UTC), True),
        (datetime(2027, 1, 12, 21, tzinfo=UTC), False),
        # Long after the entry day, so a backtest, yet before the result.
        (datetime(2027, 1, 11, 12, tzinfo=UTC), True),
        # Before the announcement: a data error.
        (datetime(2027, 1, 4, 21, 29, tzinfo=UTC), False),
    ],
)
def test_only_a_reading_made_before_the_fifth_close_counts(read_at, counts):
    found = call(FIRST_MONDAY, -3).model_copy(update={"read_at": read_at})

    assert read_before_the_result(found) is counts
    assert not read_before_the_result(found.model_copy(update={"migrated": True}))


def test_calls_read_too_late_are_counted_apart():
    late = call(FIRST_MONDAY, 25, flagged=True, ticker="MU", read_on=date(2027, 10, 1))
    old = call(COUNTED_AFTER, 25, flagged=True, ticker="MU", read_on=date(2027, 10, 1))

    card = card_of([*season(19), late, old])

    assert (card.decision, card.increment.flagged, card.read_too_late) == (Decision.NOT_YET, 19, 1)


def test_a_call_read_after_the_deciding_day_changes_nothing_whenever_the_rule_is_run():
    """The review's case: run in June it said keep, and in October, after six early calls had been
    read late, retire."""
    late = [
        call(week, 25, flagged=True, ticker="MU", read_on=date(2027, 10, 1))
        for week in (FIRST_MONDAY + timedelta(weeks=n) for n in range(6))
    ]
    june = card_of(season(20), today=date(2027, 6, 15))
    october = card_of([*season(20), *late], today=date(2027, 10, 20))

    assert june.decision is Decision.KEEP
    assert (june.due_since, june.decided_by) == (october.due_since, october.decided_by)
    assert october.decision is Decision.KEEP
    assert (october.increment.flagged, october.read_too_late) == (20, 6)


def test_a_day_decides_only_once_it_is_a_week_old():
    known_on = season(20)[-1].main.exit_day

    before = card_of(season(20), today=known_on + timedelta(days=6))
    after = card_of(season(20), today=known_on + timedelta(days=7))

    assert (before.decision, before.increment.flagged) == (Decision.NOT_YET, 20)
    assert (after.decision, after.due_since) == (Decision.KEEP, known_on)


def test_a_call_that_waits_for_a_release_does_not_count_and_is_named():
    calls = season(20)

    card = card_of(calls, known=as_known(calls)[1:], waiting=calls[:1])

    assert (card.decision, len(card.waiting_for_release)) == (Decision.NOT_YET, 1)
    assert [(w.ticker, w.fiscal_quarter, w.release_of) for w in card.waiting_for_release] == [
        (calls[0].ticker, "2027Q1", "2026Q4")
    ]
    assert card.increment.flagged == 19


def test_what_arrives_after_a_call_counted_changes_it_from_its_own_day_on():
    calls = season(20)
    miss = call(FIRST_MONDAY, -3, flagged=True, baseline=True, ticker="AMD")
    first, *others = as_known(calls)
    replaced_on = date(2027, 9, 1)
    versions = [
        KnownCall(first.call, first.known_on, replaced_on=replaced_on),
        KnownCall(miss, replaced_on),
    ]

    card = card_of(calls, known=[*versions, *others])

    # The twenty were complete while the call still counted as it was.
    assert (card.decision, card.due_since) == (Decision.KEEP, calls[-1].main.exit_day)
    # On the day itself, too, the call is there once.
    for shown in (card, card_of(calls, today=replaced_on, known=[*versions, *others])):
        assert (shown.increment.flagged, shown.increment.overlap) == (19, 1)


def test_calls_announced_up_to_the_day_the_rule_was_written_never_count():
    old = [call(COUNTED_AFTER - timedelta(days=days), -3, flagged=True) for days in range(11)]
    assert eastern_day_of(old[0]) == COUNTED_AFTER

    card = card_of([*old, *season(19)])

    assert (card.decision, card.increment) == (Decision.NOT_YET, card_of(season(19)).increment)


def eastern_day_of(found: CallResult) -> date:
    return found.announced_at.date()  # 16:30 in New York is the same date in UTC.


def test_the_first_day_that_counts_is_the_one_after():
    card = card_of([call(COUNTED_AFTER + timedelta(days=1), -3, flagged=True)])

    assert card.increment.flagged == 1


def test_a_call_not_in_time_counts_towards_the_twenty():
    calls = season(20)
    calls[0] = calls[0].model_copy(update={"in_time": False})

    card = card_of(calls)

    assert card.decided_by is not None
    assert (card.decided_by.flagged, card.decided_by.flagged_not_in_time) == (20, 1)


def test_overlap_and_calls_the_baseline_alone_avoids_do_not_count_towards_the_twenty():
    others = [
        *spread_over(5, 5, -8, baseline=True, flagged=True),
        *spread_over(5, 5, -8, baseline=True),
    ]

    card = card_of([*season(19), *others])

    assert (card.decision, card.increment.overlap) == (Decision.NOT_YET, 5)


def test_a_decision_once_made_is_kept_whatever_the_calls_say_now():
    first = card_of(season(20))
    assert first.decided_on is not None
    assert first.decided_by is not None
    made = DecisionMade(
        decision=first.decision,
        decided_on=first.decided_on,
        decided_by=first.decided_by,
        due_since=first.due_since,
        known_at_confirmation=7,
    )
    # An early call whose reading was made again under other instructions, for example.
    late = call(COUNTED_AFTER + timedelta(days=2), 500, flagged=True)
    assert card_of([late, *season(20)]).decision is Decision.RETIRE

    for calls in ([late, *season(20)], season(20)[:10], []):
        card = card_of(calls, today=LONG_AFTER, made=made)
        assert (card.decision, card.decided_on, card.decided_by) == (
            first.decision,
            first.decided_on,
            first.decided_by,
        )
        assert (card.due_since, card.known_at_confirmation) == (first.due_since, 7)
        assert card.next_review_on is None


def test_with_too_few_calls_after_the_last_day_it_could_not_be_measured():
    on_the_day = card_of(season(19), today=ENDS_ON)
    before = card_of(season(19), today=ENDS_ON + SETTLED_AFTER - timedelta(days=1))
    after = card_of(season(19), today=ENDS_ON + SETTLED_AFTER)

    assert (on_the_day.decision, on_the_day.next_review_on) == (Decision.NOT_YET, ENDS_ON)
    assert (before.decision, before.next_review_on) == (Decision.NOT_YET, None)
    assert (after.decision, after.next_review_on) == (Decision.NOT_MEASURED, None)
    assert (after.decided_on, after.due_since) == (ENDS_ON + SETTLED_AFTER, ENDS_ON)
    assert after.decided_by == after.increment


@pytest.mark.parametrize(
    ("known_on", "decision"),
    [
        (ENDS_ON, Decision.KEEP),
        (ENDS_ON + timedelta(days=1), Decision.NOT_MEASURED),
    ],
)
def test_a_late_run_decides_on_what_was_known_on_the_last_day(known_on, decision):
    last = call(ENDS_ON - timedelta(days=30), -3, flagged=True)
    known = [*as_known(season(19)), KnownCall(last, known_on)]

    card = card_of([*season(19), last], today=LONG_AFTER, known=known)

    assert card.decision is decision


def test_the_reviews_end_with_the_rule():
    assert REVIEW_DATES[-1] == ENDS_ON == date(2028, 12, 31)
    assert list(REVIEW_DATES) == sorted(REVIEW_DATES)
    assert card_of([], today=date(2026, 12, 25)).next_review_on == date(2027, 3, 31)
    assert card_of([], today=date(2027, 3, 31)).next_review_on == date(2027, 3, 31)
    assert card_of([], today=date(2027, 4, 1)).next_review_on == date(2027, 6, 30)


@dataclass(frozen=True)
class Fact:
    """One call of a made-up world: what is true of it, and when each part arrives."""

    ticker: str
    announced_on: date
    flagged: bool
    # What the baseline does before the source's EPS moved the start of the reaction and after it.
    avoided: tuple[bool, bool]
    relative: float
    prices_on: date
    read_on: date
    # None when the source never has it.
    eps_on: date | None
    # When the release of the quarter before was read; None when it never is.
    release_on: date | None

    def result(self, *, with_eps: bool) -> CallResult:
        return call(
            self.announced_on,
            self.relative,
            baseline=self.avoided[with_eps],
            flagged=self.flagged,
            ticker=self.ticker,
            read_on=self.read_on,
        )


def world(rng: random.Random) -> list[Fact]:
    effect, share = rng.choice([0, 12]), rng.choice([0.2, 0.75, 0.75])
    facts = []
    for ticker in rng.sample(companies(Group.VALIDATION), 50):
        announced_on = date(2028, 1, 3) + timedelta(days=rng.randrange(5) + 7 * rng.randrange(9))
        flagged = rng.random() < share
        found = rng.choice([1, 1, 2, 9, 20, 61, 95, None])
        release_read = rng.choice([-60] * 8 + [1, 9, 20, 61, 95, None])
        without = rng.random() < 0.1
        facts.append(
            Fact(
                ticker,
                announced_on,
                flagged,
                (without, without or rng.random() < 0.15),
                rng.gauss(-effect if flagged else 0, 6),
                announced_on + timedelta(days=8 + rng.randrange(7)),
                announced_on + timedelta(days=rng.choice([1, 1, 1, 5, 7, 8, 9, 30])),
                None if found is None else announced_on + timedelta(days=found),
                None if release_read is None else announced_on + timedelta(days=release_read),
            )
        )
    return facts


def run_on(day: date, facts: list[Fact], rng: random.Random, monkeypatch) -> SignalCard:
    """The card of a run at some hour of `day`, on what had arrived by then."""

    def is_there(arrival: date | None) -> bool:
        return arrival is not None and (arrival < day or (arrival == day and rng.random() < 0.5))

    noon = time(17, tzinfo=UTC)
    tickers = companies(Group.VALIDATION)
    announcements: dict[str, list[Announcement]] = {ticker: [] for ticker in tickers}
    eps_results: dict[str, list[EpsResult]] = {ticker: [] for ticker in tickers}
    since: dict[str, dict[date, datetime]] = {ticker: {} for ticker in tickers}
    release_readings = {}
    there = {}
    for fact in facts:
        if not (is_there(fact.prices_on) and is_there(fact.read_on)):
            continue
        there[fact.ticker] = fact
        announcements[fact.ticker] = [
            Announcement(
                ticker=fact.ticker,
                fiscal_quarter="2027Q1",
                period_end=fact.announced_on,
                announced_at=fact.result(with_eps=False).announced_at,
                accession_number="1",
                release_text="Made up.",
            )
        ]
        if fact.release_on is not None and is_there(fact.release_on):
            read_at = datetime.combine(fact.release_on, noon)
            chosen = ChosenReading(LoggedReading(None, read_at), Standing.COUNTS, 1)
            release_readings[fact.ticker, "2026Q4"] = chosen
        if fact.eps_on is not None and is_there(fact.eps_on):
            eps_results[fact.ticker] = [
                EpsResult(
                    ticker=fact.ticker,
                    period_end=fact.announced_on,
                    reported_on=fact.announced_on,
                    report_time=None,
                    reported_eps=Decimal(1),
                    estimated_eps=Decimal(1),
                )
            ]
            since[fact.ticker] = {fact.announced_on: datetime.combine(fact.eps_on, noon)}
    stored = Stored(
        announcements=announcements,
        readings={},
        release_readings=release_readings,
        eps_results=eps_results,
        eps_complete_since=since,
        prices={},
        closes={},
        trading_days=[],
        undated_readings=0,
    )

    def measure(then: Stored, announcement: Announcement) -> MeasuredCall:
        ticker = announcement.ticker
        result = there[ticker].result(with_eps=bool(then.eps_results[ticker]))
        is_read = (ticker, "2026Q4") in then.release_readings
        condition = SETTLED if is_read else WAITING
        return measured_call(result.model_copy(update={"eps_condition": condition}))

    monkeypatch.setattr(validation, "_measure_stored_call", measure)
    calls = [measure(stored, announcements[ticker][0]) for ticker in there]
    return card_of([c.result for c in calls], today=day, known=known_calls(stored, calls))


def measured_call(result: CallResult) -> MeasuredCall:
    return MeasuredCall(
        result=result,
        announced_on=result.announced_at.date(),
        no_secondary=None,
        in_macro_week=False,
        guidance_missing=False,
        peer_announced=False,
        pre_market_start=False,
        accepted_later=False,
        has_unstated_eps=False,
        eps_changed=False,
        announcement_changed=False,
        large_moves=frozenset(),
        swings=frozenset(),
        model="made-up",
    )


def test_neither_the_order_of_arrival_nor_the_day_of_the_run_changes_the_decision(monkeypatch):
    """Made-up worlds, each looked at on many days. From the first day on which a decision is
    possible, every run without a stored one must come to the same."""
    monkeypatch.setattr(returns, "BOOTSTRAP_DRAWS", 60)
    seen: Counter[Decision] = Counter()
    for seed in range(60):
        rng = random.Random(seed)
        facts = world(rng)
        final = run_on(date(2029, 6, 1), facts, rng, monkeypatch)
        seen[final.decision] += 1
        assert final.due_since is not None
        possible_from = final.due_since + SETTLED_AFTER
        near = [possible_from + timedelta(days=n) for n in (-8, -7, -3, -1, 0, 1, 2, 5, 9)]
        others = [date(2028, 1, 10) + timedelta(days=rng.randrange(300)) for _ in range(8)]
        for day in (*near, *others):
            card = run_on(day, facts, rng, monkeypatch)
            if day < possible_from:
                assert card.decision is Decision.NOT_YET, (seed, day)
            else:
                found = (card.decision, card.due_since, card.decided_by)
                assert found == (final.decision, final.due_since, final.decided_by), (seed, day)
    assert min(seen[d] for d in (Decision.KEEP, Decision.RETIRE, Decision.NOT_MEASURED)) >= 5, seen


def test_choosing_what_to_read_after_seeing_the_prices_changes_nothing(monkeypatch):
    """Scores without any effect. Someone reads half of the calls when they come and of the
    others, once their five days are over, only the flagged ones that lagged and those not flagged
    that did not. Whatever they do, the decision is that of the first half."""
    monkeypatch.setattr(stopping_rule, "NEEDED", 10)
    monkeypatch.setattr(returns, "BOOTSTRAP_DRAWS", 100)
    end = date(2029, 6, 1)

    def runs(facts: list[Fact], seed: int) -> tuple[SignalCard, SignalCard]:
        """With only the calls read when they came, and with those chosen later as well."""
        first = [fact for number, fact in enumerate(facts) if number % 2 == 0]
        chosen = [
            replace(fact, read_on=fact.prices_on + timedelta(days=1))
            for number, fact in enumerate(facts)
            if number % 2 and fact.flagged == (fact.relative < 0)
        ]
        return (
            run_on(end, first, random.Random(seed), monkeypatch),
            run_on(end, [*first, *chosen], random.Random(seed), monkeypatch),
        )

    honest_keeps, steered_keeps, without_the_rule = 0, 0, 0
    for seed in range(60):
        facts = useless_score(random.Random(seed))
        honest, steered = runs(facts, seed)
        assert (steered.decision, steered.due_since, steered.decided_by, steered.increment) == (
            honest.decision,
            honest.due_since,
            honest.decided_by,
            honest.increment,
        ), seed
        assert steered.read_too_late > 0
        honest_keeps += honest.decision is Decision.KEEP
        steered_keeps += steered.decision is Decision.KEEP
        assert honest.decision is not Decision.NOT_MEASURED, seed
        with monkeypatch.context() as patched:
            patched.setattr(validation, "read_before_the_result", lambda _: True)
            without_the_rule += runs(facts, seed)[1].decision is Decision.KEEP
    assert steered_keeps == honest_keeps <= 8
    # The choice would have worked, so the test can tell.
    assert without_the_rule >= 2 * honest_keeps > 0


def useless_score(rng: random.Random) -> list[Fact]:
    """Every Company once, in eight weeks, with everything known at once and no effect."""
    facts = []
    for number, ticker in enumerate(rng.sample(companies(Group.VALIDATION), 50)):
        announced_on = date(2028, 1, 3) + timedelta(days=7 * (number % 8) + rng.randrange(5))
        facts.append(
            Fact(
                ticker,
                announced_on,
                # Three of five, in either half.
                number % 5 > 1,
                (False, False),
                rng.gauss(0, 6),
                announced_on + timedelta(days=8),
                announced_on + timedelta(days=1),
                announced_on + timedelta(days=1),
                announced_on - timedelta(days=60),
            )
        )
    return facts
