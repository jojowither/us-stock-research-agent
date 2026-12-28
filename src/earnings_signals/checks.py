"""What adding the Call Signals to a baseline changed, and the Checks that ask it again with one
thing changed. The Checks were chosen after results had been seen (ADR 0008), so their definitions
are fixed and none of them replaces the main result."""

from collections.abc import Sequence
from datetime import date

from earnings_signals.calls import eastern_date
from earnings_signals.eps_basis import RULE_SINCE, PairBasis
from earnings_signals.release_numbers import OutlookState
from earnings_signals.returns import (
    Outcome,
    announcement_weeks,
    increment_interval,
    mean,
    newly_avoided,
    spread,
    spread_change,
    spread_change_interval,
)
from earnings_signals.validation_report import (
    CallResult,
    Check,
    CheckResult,
    Improvement,
    Increment,
    Rule,
    Weeks,
)

# Only calls announced after its day are an honest test of a Check.
ADDED_ON = {
    Check.REACTION_ONLY: date(2026, 12, 25),
    Check.WITHOUT_ANNOUNCING_PEERS: date(2026, 12, 25),
    Check.BETA_ADJUSTED: date(2026, 12, 25),
    Check.NEW_PERIOD_OUTLOOK: date(2026, 12, 25),
    Check.ANALYSTS_ESTIMATE: RULE_SINCE,
}


def improvement_between(
    baseline: Sequence[Outcome], combined: Sequence[Outcome], weeks: Weeks, horizon: int
) -> Improvement:
    """`baseline` and `combined` list the same calls in the same order."""
    new = newly_avoided(baseline, combined)
    if new:
        change = spread_change(baseline, combined)
        low, high = spread_change_interval(baseline, combined) or (None, None)
    else:
        # The two rules are the same, even where neither has a spread; without a call there is
        # nothing to say.
        change, low, high = 0.0 if baseline else None, None, None
    return Improvement(
        weeks=weeks,
        trading_days=horizon,
        spread_change=change,
        low=low,
        high=high,
        newly_avoided=len(new),
    )


def check_results(calls: Sequence[CallResult], horizon: int) -> list[CheckResult]:
    """Every Check on the calls measured at the main horizon, `horizon` Trading Days."""
    return [_check_result(check, calls, horizon) for check in Check]


def _check_result(check: Check, calls: Sequence[CallResult], horizon: int) -> CheckResult:
    baseline: list[Outcome] = []
    combined: list[Outcome] = []
    used = 0
    for call in calls:
        value, avoids = _return_under(check, call), _baseline_avoids(check, call)
        if value is None or avoids is None:
            continue
        used += _uses_its_change(check, call)
        announced_on = eastern_date(call.announced_at)
        flagged = _is_flagged(call)
        baseline.append(Outcome(announced_on, avoids, value))
        combined.append(Outcome(announced_on, avoids or flagged, value))
    return CheckResult(
        check=check,
        added_on=ADDED_ON[check],
        calls=len(baseline),
        used=used,
        improvement=improvement_between(baseline, combined, Weeks.ALL, horizon),
    )


def _uses_its_change(check: Check, call: CallResult) -> bool:
    """Whether what the Check changes plays a part in the call, whichever way it points."""
    match check:
        case Check.REACTION_ONLY | Check.BETA_ADJUSTED:
            return True
        case Check.WITHOUT_ANNOUNCING_PEERS:
            return any(peer.announced for peer in call.peers)
        case Check.NEW_PERIOD_OUTLOOK:
            return call.outlook is OutlookState.NEW_PERIOD and call.next_quarter_change is not None
        case Check.ANALYSTS_ESTIMATE:
            return call.eps_pair_basis is PairBasis.SAME


def _return_under(check: Check, call: CallResult) -> float | None:
    match check:
        case Check.REACTION_ONLY | Check.NEW_PERIOD_OUTLOOK | Check.ANALYSTS_ESTIMATE:
            return call.main.relative
        case Check.WITHOUT_ANNOUNCING_PEERS:
            return call.relative_without_announcing
        case Check.BETA_ADJUSTED:
            return call.relative_beta_adjusted


def _baseline_avoids(check: Check, call: CallResult) -> bool | None:
    """None when a figure the Check's baseline needs is not known."""
    match check:
        case Check.REACTION_ONLY:
            return call.reaction_vs_peers < 0
        case Check.NEW_PERIOD_OUTLOOK:
            return call.avoided_with_new_period_outlook
        case Check.ANALYSTS_ESTIMATE:
            return call.avoided_with_analysts_estimate
        case Check.WITHOUT_ANNOUNCING_PEERS | Check.BETA_ADJUSTED:
            return Rule.BASELINE in call.avoided_by


def increment_of(calls: Sequence[CallResult]) -> Increment:
    """What the signals add to the published numbers, on the calls measured at the main horizon.
    The other Checks compare two spreads, and calls the signals add dilute the avoided group even
    when they lag; this one looks only at the calls the baseline keeps."""
    kept = [call for call in calls if Rule.BASELINE not in call.avoided_by]
    # `avoided` is here what the signals alone do.
    outcomes = [
        Outcome(eastern_date(call.announced_at), _is_flagged(call), call.main.relative)
        for call in kept
    ]
    flagged = [outcome for outcome in outcomes if outcome.avoided]
    unflagged = [outcome for outcome in outcomes if not outcome.avoided]
    interval = increment_interval(outcomes)
    low, high = interval or (None, None)
    return Increment(
        flagged=len(flagged),
        flagged_weeks=announcement_weeks(flagged),
        flagged_not_in_time=sum(_is_flagged(call) and not call.in_time for call in kept),
        unflagged=len(unflagged),
        overlap=sum(_is_flagged(call) for call in calls) - len(flagged),
        flagged_mean=mean([outcome.peer_relative for outcome in flagged]) if interval else None,
        unflagged_mean=mean([outcome.peer_relative for outcome in unflagged]) if interval else None,
        value=spread(outcomes) if interval else None,
        low=low,
        high=high,
    )


def _is_flagged(call: CallResult) -> bool:
    return Rule.SIGNALS_ONLY in call.avoided_by
