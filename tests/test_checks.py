"""The Checks on made-up measured calls, with results worked out by hand."""

from datetime import UTC, datetime, timedelta

import pytest

from earnings_signals.checks import check_results
from earnings_signals.eps_basis import PairBasis
from earnings_signals.outlook_result import EpsCondition, NoResults
from earnings_signals.release_numbers import OutlookState
from earnings_signals.signals import Guidance
from earnings_signals.validation_report import (
    CallResult,
    Check,
    CheckResult,
    HorizonReturn,
    PeerReturn,
    Rule,
    Weeks,
)

BASELINE_ALONE = [Rule.BASELINE, Rule.BASELINE_PLUS_SIGNALS]
SIGNALS_ALONE = [Rule.BASELINE_PLUS_SIGNALS, Rule.SIGNALS_ONLY]


def call(
    week: int,
    avoided_by: list[Rule],
    *,
    reaction: float,
    relative: float,
    without_announcing: float | None,
    beta_adjusted: float | None,
) -> CallResult:
    announced_at = datetime(2026, 4, 6, 20, 30, tzinfo=UTC) + timedelta(weeks=week)
    entry = announced_at.date() + timedelta(days=1)
    return CallResult(
        ticker="NVDA",
        fiscal_quarter="2026Q2",
        announced_at=announced_at,
        entry_day=entry,
        main=HorizonReturn(
            trading_days=5,
            exit_day=entry + timedelta(days=7),
            own=relative,
            peers_mean=0,
            relative=relative,
        ),
        secondary=None,
        peers=[],
        relative_without_announcing=without_announcing,
        beta=None if beta_adjusted is None else 1,
        relative_beta_adjusted=beta_adjusted,
        signals=[],
        eps_condition=EpsCondition(
            basis=None,
            low=None,
            high=None,
            reported=None,
            against=None,
            not_known=NoResults.NO_OUTLOOK,
            waits_for=None,
        ),
        eps=None,
        eps_pair_basis=None,
        release_guidance=Guidance.NONE,
        outlook=OutlookState.NEW_PERIOD,
        next_quarter_change=None,
        # Of the opposite sign, so reading it instead of the one against Peers would show.
        reaction=-reaction,
        reaction_vs_peers=reaction,
        caution_score=0,
        avoided_by=avoided_by,
        avoided_by_old_definition=None,
        avoided_with_new_period_outlook=None,
        avoided_with_analysts_estimate=Rule.BASELINE in avoided_by,
        read_at=announced_at,
        in_time=True,
        opening_gap=None,
        cost_percent=None,
    )


def one_week(week: int) -> list[CallResult]:
    """One call the baseline avoids, one that no rule avoids and two that only the signals do."""
    return [
        call(
            week,
            BASELINE_ALONE,
            reaction=-1,
            relative=-4,
            without_announcing=-5,
            beta_adjusted=-6,
        ),
        # A reaction of exactly 0 is not below 0.
        call(week, [], reaction=0, relative=2, without_announcing=3, beta_adjusted=4),
        call(
            week,
            SIGNALS_ALONE,
            reaction=-1,
            relative=-2,
            without_announcing=-3,
            beta_adjusted=0,
        ),
        call(week, SIGNALS_ALONE, reaction=1, relative=-2, without_announcing=-3, beta_adjusted=0),
    ]


def by_check(calls: list[CallResult]) -> dict[Check, CheckResult]:
    found = check_results(calls, horizon=5)
    assert [result.check for result in found] == list(Check)
    for result in found:
        assert (result.improvement.weeks, result.improvement.trading_days) == (Weeks.ALL, 5)
    return {result.check: result for result in found}


def test_each_check_changes_one_thing_about_the_main_question():
    found = by_check([call for week in range(5) for call in one_week(week)])

    assert [result.calls for result in found.values()] == [20, 20, 20, 0, 20]
    # Baseline: kept 3, -3, -3 (mean -1) against -5, spread 4. Combined: 3 against -11/3, 20/3.
    without = found[Check.WITHOUT_ANNOUNCING_PEERS].improvement
    assert without.newly_avoided == 10
    assert (without.spread_change, without.low, without.high) == pytest.approx((8 / 3,) * 3)
    # Kept 4, 0, 0 (mean 4/3) against -6, spread 22/3. Combined: 4 against -2, spread 6.
    adjusted = found[Check.BETA_ADJUSTED].improvement
    assert adjusted.newly_avoided == 10
    assert (adjusted.spread_change, adjusted.low, adjusted.high) == pytest.approx((-4 / 3,) * 3)
    # The third call is avoided for its reaction, so the signals add one a week, 5 in all: under
    # the minimum of 10. Kept 2, -2 (mean 0) against -4, -2, spread 3. Combined: 2 against
    # -8/3, spread 14/3.
    reaction = found[Check.REACTION_ONLY].improvement
    assert reaction.newly_avoided == 5
    assert reaction.spread_change == pytest.approx(5 / 3)
    assert (reaction.low, reaction.high) == (None, None)


def test_the_reaction_only_baseline_ignores_what_the_main_baseline_did():
    risen = call(0, list(Rule), reaction=1, relative=-4, without_announcing=-4, beta_adjusted=-4)

    found = by_check([risen])

    # The main baseline avoided it for its EPS and guidance; the reaction alone does not.
    assert found[Check.REACTION_ONLY].improvement.newly_avoided == 1
    assert found[Check.WITHOUT_ANNOUNCING_PEERS].improvement.newly_avoided == 0


def test_a_call_a_check_cannot_measure_drops_out_of_that_check_alone():
    calls = one_week(0)
    calls[3] = calls[3].model_copy(update={"relative_without_announcing": None})
    calls[2] = calls[2].model_copy(update={"beta": None, "relative_beta_adjusted": None})
    calls[1] = calls[1].model_copy(update={"beta": None, "relative_beta_adjusted": None})

    found = by_check(calls)

    assert {check: result.calls for check, result in found.items()} == {
        Check.REACTION_ONLY: 4,
        Check.WITHOUT_ANNOUNCING_PEERS: 3,
        Check.BETA_ADJUSTED: 2,
        Check.NEW_PERIOD_OUTLOOK: 0,
        Check.ANALYSTS_ESTIMATE: 4,
    }
    # Kept 3, -3 (mean 0) against -5, spread 5. Combined: 3 against -4, spread 7.
    without = found[Check.WITHOUT_ANNOUNCING_PEERS].improvement
    assert without.spread_change == pytest.approx(2)


def test_a_check_counts_the_calls_that_used_what_it_changes():
    peer = PeerReturn(ticker="AMD", percent=1, announced=False)
    alone, beside = one_week(0)[:2]
    alone = alone.model_copy(update={"peers": [peer]})
    beside = beside.model_copy(update={"peers": [peer.model_copy(update={"announced": True})]})

    found = by_check([alone, beside])

    # A Peers' mean without announcing Peers is the same mean when none announced.
    assert [result.used for result in found.values()] == [2, 1, 2, 0, 0]
    assert by_check([alone])[Check.WITHOUT_ANNOUNCING_PEERS].used == 0


def test_without_any_call_the_checks_say_nothing():
    for result in by_check([]).values():
        assert (result.calls, result.used, result.improvement.newly_avoided) == (0, 0, 0)
        assert result.improvement.spread_change is None


def test_the_new_period_check_changes_what_the_baseline_avoids_and_nothing_else():
    # Main returns -4, 2, -2, -2; the signals avoid the last two. One call is not known.
    calls = [
        call.model_copy(update={"avoided_with_new_period_outlook": avoids})
        for call, avoids in zip(one_week(0), (False, False, True, None), strict=True)
    ]

    found = by_check(calls)[Check.NEW_PERIOD_OUTLOOK]

    # The third is avoided already, so the signals add nothing.
    assert (found.calls, found.improvement.newly_avoided) == (3, 0)

    calls[2] = calls[2].model_copy(update={"avoided_with_new_period_outlook": False})
    calls[0] = calls[0].model_copy(update={"avoided_with_new_period_outlook": True})
    changed = by_check(calls)[Check.NEW_PERIOD_OUTLOOK].improvement
    # Kept 2, -2 (mean 0) against -4, spread 4. Combined: 2 against -4, -2 (mean -3), spread 5.
    assert (changed.newly_avoided, changed.spread_change) == (1, pytest.approx(1))


def test_the_analysts_estimate_check_uses_only_pairs_on_one_basis_and_keeps_every_call():
    bases = (PairBasis.SAME, PairBasis.DIFFERENT, PairBasis.NOT_SHOWN, None)
    # The estimate avoids the third call too, so the signals add the fourth alone.
    avoids = (True, False, True, False)
    calls = [
        call.model_copy(update={"eps_pair_basis": basis, "avoided_with_analysts_estimate": avoided})
        for call, basis, avoided in zip(one_week(0), bases, avoids, strict=True)
    ]

    found = by_check(calls)[Check.ANALYSTS_ESTIMATE]

    assert (found.calls, found.used, found.improvement.newly_avoided) == (4, 1, 1)
