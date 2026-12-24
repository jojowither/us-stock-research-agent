import pytest

from earnings_signals.calls import previous_quarter
from earnings_signals.signals import CallSignal, SignalKind, caution_score, is_flagged
from earnings_signals.universe import Group, companies, group_of, industry_of


def with_signals(reading, *signals: tuple[SignalKind, bool]):
    evidence = reading.signals[0].evidence
    return reading.model_copy(
        update={
            "signals": [
                CallSignal(kind=kind, new_in_call=new, explanation="Made up.", evidence=evidence)
                for kind, new in signals
            ]
        }
    )


@pytest.mark.parametrize(
    ("signals", "score", "flagged"),
    [
        ([], 0, False),
        ([(SignalKind.CAUTIOUS_TONE, True)], 1, False),
        ([(SignalKind.CUSTOMER_DELAY, True)], 2, True),
        ([(SignalKind.GUIDANCE_CUT, False)], 0, False),
        ([(SignalKind.GUIDANCE_CUT, True), (SignalKind.CAUTIOUS_TONE, True)], 4, True),
        ([(SignalKind.CAUTIOUS_TONE, True), (SignalKind.CAUTIOUS_TONE, True)], 1, False),
    ],
)
def test_only_kinds_new_in_the_call_score_and_each_counts_once(reading, signals, score, flagged):
    scored = with_signals(reading, *signals)

    assert (caution_score(scored), is_flagged(scored)) == (score, flagged)


def test_the_quarter_before_the_first_is_last_years_fourth():
    assert previous_quarter("2027Q1") == "2026Q4"
    assert previous_quarter("2027Q3") == "2027Q2"


def test_no_company_is_listed_twice():
    listed = [ticker for group in Group for ticker in companies(group)]

    assert len(listed) == len(set(listed))
    assert (group_of("NVDA"), industry_of("NVDA")) == (Group.VALIDATION, "semiconductors")
    assert (group_of("OKLO"), industry_of("OKLO")) == (Group.WATCH, "nuclear")
    assert (group_of("KO"), industry_of("KO")) == (None, None)
