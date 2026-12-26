from datetime import UTC, datetime

import pytest

from earnings_signals.hand_check import (
    CheckedCall,
    KindAnswer,
    agreement_report,
    exact_interval,
    hand_check,
)
from earnings_signals.signals import CallReading, CallSignal, Evidence, Guidance, SignalKind, Source

NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)
CUT, TONE, DELAY = SignalKind.GUIDANCE_CUT, SignalKind.CAUTIOUS_TONE, SignalKind.CUSTOMER_DELAY


def checked(
    model: dict[SignalKind, bool] | None = None, person: dict[SignalKind, bool] | None = None
) -> CheckedCall:
    """A call where each side found the kinds given, each new in the call or not."""
    person = person or {}
    signals = [
        CallSignal(
            kind=kind,
            new_in_call=new,
            explanation="Made up.",
            evidence=[Evidence(source=Source.CALL, quote="Made up as well.")],
        )
        for kind, new in (model or {}).items()
    ]
    reading = CallReading(
        ticker="NVDA",
        fiscal_quarter="2027Q3",
        release_guidance=Guidance.NONE,
        signals=signals,
        model="test-model",
        instructions_hash="test",
        had_previous_call=True,
        had_release=True,
    )
    answers = {
        kind: KindAnswer(in_call=kind in person, new=person.get(kind, False)) for kind in SignalKind
    }
    return CheckedCall(answers, reading)


# Published Clopper-Pearson values: https://en.wikipedia.org/wiki/Binomial_proportion_confidence_interval
@pytest.mark.parametrize(
    ("part", "whole", "low", "high"),
    [
        (19, 20, 0.7513, 0.9987),
        (38, 40, 0.8308, 0.9939),
        (0, 10, 0.0, 0.3085),
        (10, 10, 0.6915, 1.0),
        (0, 0, 0.0, 1.0),
    ],
)
def test_the_interval_is_the_exact_binomial_one(part, whole, low, high):
    assert exact_interval(part, whole) == pytest.approx((low, high), abs=0.0001)


@pytest.mark.parametrize(
    ("model", "person", "agrees"),
    [
        ({DELAY: True}, {DELAY: True}, True),
        # Another kind, but the same flag.
        ({DELAY: True}, {CUT: True}, True),
        # Not new, or too light, is no flag.
        ({DELAY: True}, {DELAY: False}, False),
        ({DELAY: True}, {TONE: True}, False),
        ({TONE: True}, {}, True),
        ({}, {CUT: True}, False),
    ],
)
def test_agreement_is_about_the_flag_that_the_projects_weights_give(model, person, agrees):
    found = hand_check([checked(model, person)], NOW)

    assert (found.calls, found.agreed) == (1, int(agrees))


def test_the_report_tells_the_two_parts_and_both_kinds_of_error_apart():
    calls = [
        checked({DELAY: True}, {DELAY: True}),
        checked({DELAY: True}, {DELAY: False}),
        checked({CUT: True, TONE: True}, {CUT: True}),
        checked({}, {TONE: True}),
        checked({TONE: True}),
        *[checked() for _ in range(5)],
    ]

    found = hand_check(calls, NOW)
    lines = agreement_report(calls, found).splitlines()

    assert (found.calls, found.agreed, found.flagged, found.flagged_agreed) == (10, 9, 3, 2)
    assert (found.missed, found.added, found.checked_at) == (1, 2, NOW)
    assert lines[1].split() == "all calls checked: 9 of 10 (95% interval 55% to 99.7%)".split()
    assert lines[2].split() == "by finding nothing anywhere: 7 of 10 (70%)".split()
    assert lines[3].split() == "calls the model flags: 2 of 3 (95% interval 9% to 99%)".split()
    assert lines[4].split() == (
        "calls the model does not flag: 7 of 7 (95% interval 59% to 100%)".split()
    )
    counts = {line.split()[0]: line.split()[1:] for line in lines[-5:]}
    # Both, the model alone, the person alone, and both but not on whether it is new.
    assert counts == {
        "guidance_cut": ["1", "0", "0", "0"],
        "cautious_tone": ["0", "2", "1", "0"],
        "customer_delay": ["2", "0", "0", "1"],
        "milestone_delay": ["0", "0", "0", "0"],
        "funding_pressure": ["0", "0", "0", "0"],
    }


@pytest.mark.parametrize(("flagged", "is_known"), [(0, False), (9, False), (10, True)])
def test_with_few_flagged_calls_nothing_is_concluded_about_them(flagged, is_known):
    calls = [checked({DELAY: True}, {DELAY: True})] * flagged + [checked()]

    report = agreement_report(calls, hand_check(calls, NOW))

    assert ("nothing can be concluded about flagged calls yet" in report) is not is_known
    assert ("none checked" in report) is (flagged == 0)
