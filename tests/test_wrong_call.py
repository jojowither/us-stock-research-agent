"""Which transcripts are held as another call than the Earnings Call. All words are made up."""

import pytest

from earnings_signals.calls import Turn
from earnings_signals.wrong_call import HoldReason, why_held


def turn(title: str, text: str, speaker: str | None = None) -> Turn:
    return Turn(speaker=title if speaker is None else speaker, title=title, text=text)


OPERATOR = turn("Operator", "Welcome to Chipco's third quarter earnings conference call.")
RELATIONS = turn("Vice President, Investor Relations", "Our release is on our site. " * 200)
QUESTION = turn("Analyst, Example Bank", "How are orders?")
ANSWER = turn("CEO", "They are fine. " * 500)


def remarks(length: int, title: str = "CEO") -> Turn:
    return turn(title, "x" * length)


@pytest.mark.parametrize(
    ("length", "reason"), [(2_999, HoldReason.NO_PREPARED_REMARKS), (3_000, None)]
)
def test_a_call_is_held_when_management_says_little_before_the_first_analyst(length, reason):
    assert why_held([OPERATOR, RELATIONS, remarks(length), QUESTION, ANSWER]) is reason


def test_the_remarks_of_several_officers_count_together():
    officers = [remarks(1_500), remarks(1_500, "Chief Financial Officer")]

    assert why_held([OPERATOR, *officers, QUESTION]) is None


@pytest.mark.parametrize("opening", [[], [OPERATOR], [OPERATOR, RELATIONS]])
def test_a_call_without_any_prepared_remarks_is_held(opening):
    assert why_held([*opening, QUESTION, ANSWER]) is HoldReason.NO_PREPARED_REMARKS


@pytest.mark.parametrize(
    "words",
    [
        "Thank you for joining us, and welcome to Chipco's Third Quarter Post-Earnings Analyst "
        "Call. I will now hand over.",
        "Good day. Welcome, everyone, to the Chipco, Inc. fiscal 2027 follow-up call.",
        "This is the Chipco post earnings conference call.",
        "Thanks for joining our followup call with analysts.",
    ],
)
def test_a_call_that_calls_itself_a_follow_up_is_held_however_long_its_remarks(words):
    turns = [turn("Operator", words), remarks(9_000), QUESTION]

    assert why_held(turns) is HoldReason.FOLLOW_UP_CALL
    assert why_held(turns[:2]) is HoldReason.FOLLOW_UP_CALL


@pytest.mark.parametrize(
    "words",
    [
        "Welcome to Chipco's earnings call. We host a post-earnings call at five.",
        "Welcome to Chipco's earnings call, before our follow-up call with analysts.",
        "Welcome to Chipco. This is a reminder that we will hold a post-earnings call today.",
        "After the remarks we welcome your questions on our follow-up call.",
        "Thank you for joining us before our follow-up call.",
        "This is a note that the post-earnings call starts at five.",
    ],
)
def test_a_call_that_only_announces_a_follow_up_is_not_held(words):
    assert why_held([turn("Operator", words), remarks(9_000), QUESTION]) is None


def test_a_post_earnings_call_mentioned_in_a_question_or_an_answer_holds_nothing():
    mention = "This is what we said on the post-earnings call."
    asked = turn("Analyst, Example Bank", mention)

    assert why_held([OPERATOR, remarks(9_000), asked, turn("CEO", mention)]) is None
    assert why_held([OPERATOR, remarks(9_000), turn("CFO", ""), turn("CEO", mention)]) is None


@pytest.mark.parametrize(
    "turns",
    [
        pytest.param([], id="no transcript"),
        pytest.param([turn("", "Hello."), turn("", "How are orders?")], id="no titles"),
        pytest.param([OPERATOR, remarks(3_000, ""), QUESTION], id="untitled remarks"),
        pytest.param([OPERATOR, remarks(3_000, "Speaker"), QUESTION], id="unknown title"),
        pytest.param(
            [remarks(3_000, "CFO and Head of Investor Relations"), QUESTION], id="two roles"
        ),
        pytest.param(
            [
                turn("Analyst", "Good afternoon.", "Pat Example"),
                turn("CEO", "x" * 3_000, "Pat Example"),
                QUESTION,
            ],
            id="management once titled analyst",
        ),
    ],
)
def test_an_unclear_role_holds_nothing_by_itself(turns):
    assert why_held(turns) is None
