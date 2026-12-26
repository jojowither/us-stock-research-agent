"""Which transcripts are held, as they are not the whole Earnings Call they are stored as. All words
are made up."""

from dataclasses import replace
from datetime import date

import pytest
from signals_fixtures import made_up_words

from earnings_signals.calls import Turn
from earnings_signals.held_transcript import (
    RULE,
    RULES,
    WHAT,
    WHY,
    Doubt,
    HoldReason,
    StoredText,
    Verdict,
    judge,
    oldest_standing,
)

USED = Verdict(None)
RELEASE = "Chipco reports results for the third quarter of fiscal 2027."


def turn(title: str, words: str, speaker: str | None = None) -> Turn:
    return Turn(speaker=title if speaker is None else speaker, title=title, text=words)


OPERATOR = turn("Operator", "Welcome to Chipco's third quarter earnings conference call.")
QUESTION = turn("Analyst, Example Bank", "How are orders?")
GOODBYE = " This concludes our call."
ANSWER = turn("CEO", "x" * (16_990 - len(GOODBYE)) + GOODBYE)


def remarks(length: int = 9_000, title: str = "CEO") -> Turn:
    return turn(title, "x" * (length - 7) + " Chipco")


def of(*turns: Turn, **changes) -> StoredText:
    text = StoredText("this call", "CHIP", "Chipco, Inc.", "2027Q3", turns, RELEASE)
    return replace(text, **changes)


def verdict(text: StoredText, *stored: StoredText) -> Verdict:
    [found] = judge([text], [text, *stored])
    return found


def held(*turns: Turn) -> HoldReason | None:
    return verdict(of(*turns)).held


# --- Signs that only name a call ---


def test_a_call_that_never_names_its_company_is_used_and_named():
    turns = turn("Operator", "Hi."), turn("CEO", "x" * 9_000), QUESTION, ANSWER
    text = of(*turns, company="Boltworks Machines, Inc.", ticker="BWM")

    assert verdict(text) == Verdict(None, Doubt.COMPANY_NOT_NAMED)


@pytest.mark.parametrize("words", ["Welcome to BOLTWORKS.", "Boltworks Machines is here.", "(BWM)"])
def test_the_first_word_of_the_name_or_the_ticker_is_enough(words):
    turns = turn("Operator", words), remarks(), QUESTION, ANSWER

    assert verdict(of(*turns, company="Boltworks Machines, Inc.", ticker="BWM")) == USED


def test_a_call_that_ends_in_the_middle_of_an_answer_is_used_and_named():
    cut = turn("CEO", "Thank you for joining. " + "x" * 16_990)

    assert verdict(of(OPERATOR, remarks(), QUESTION, cut)) == Verdict(None, Doubt.NO_CLOSING_WORDS)


@pytest.mark.parametrize(
    "words",
    [
        "This concludes today's conference call.",
        "You may now disconnect.",
        "Thank you all for joining us today.",
        "Goodbye.",
        "Have a great rest of your day.",
    ],
)
def test_usual_closing_words_near_the_end_are_enough(words):
    turns = OPERATOR, remarks(), QUESTION, remarks(16_990), turn("Operator", words)

    assert verdict(of(*turns, turn("CEO", "Thanks."), turn("CEO", "See you."))) == USED


def test_closing_words_before_the_last_three_speakers_are_of_something_else():
    after = [turn("CEO", "Well."), QUESTION, turn("CEO", "Good.")]

    found = verdict(of(OPERATOR, remarks(), QUESTION, ANSWER, *after))

    assert found == Verdict(None, Doubt.NO_CLOSING_WORDS)


# --- Not the whole call ---


def test_a_whole_call_is_used():
    assert verdict(of(OPERATOR, remarks(), QUESTION, ANSWER)) == USED


@pytest.mark.parametrize(("length", "reason"), [(19_999, HoldReason.TOO_SHORT), (20_000, None)])
def test_a_transcript_too_short_to_be_the_whole_call_is_held(length, reason):
    rest = length - 8_000 - len(QUESTION.text)

    assert held(remarks(8_000), QUESTION, remarks(rest)) is reason


@pytest.mark.parametrize(
    ("length", "reason"), [(2_999, HoldReason.NO_PREPARED_REMARKS), (3_000, None)]
)
def test_a_call_is_held_when_little_is_said_before_the_questions(length, reason):
    officers = [remarks(1_000), remarks(length - 1_000, "Chief Financial Officer")]

    assert held(*officers, QUESTION, remarks(25_000)) is reason


@pytest.mark.parametrize("length", [5_984, 5_985])
def test_a_call_cut_off_before_or_in_the_first_questions_is_held(length):
    reason = HoldReason.NO_QUESTIONS if length == 5_984 else None

    assert len(QUESTION.text) == 15
    assert held(OPERATOR, remarks(25_000), QUESTION, remarks(length)) is reason
    assert held(OPERATOR, remarks(25_000)) is HoldReason.NO_QUESTIONS


@pytest.mark.parametrize(
    "before",
    [
        pytest.param([turn("", "x" * 9_000, "Pat")], id="no title"),
        pytest.param([remarks(9_000, "Operator")], id="an officer titled operator"),
        pytest.param(
            [remarks(9_000, "Executive Vice President, Finance and Investor Relations")],
            id="an officer who also looks after investor relations",
        ),
        pytest.param(
            [turn("Senior Analyst, Investor Relations", "Our release is out."), remarks()],
            id="investor relations titled analyst",
        ),
        pytest.param([turn("Analyst", "Our release is out."), remarks()], id="a host as analyst"),
        pytest.param(
            [turn("Analyst", "Good day.", "Pat"), turn("CEO", "x" * 9_000, "Pat")],
            id="management once titled analyst",
        ),
    ],
)
def test_a_wrong_or_missing_title_holds_nothing_by_itself(before):
    assert held(OPERATOR, *before, QUESTION, ANSWER) is None


def test_without_any_analyst_the_questions_begin_after_the_first_long_speech():
    asked = turn("", "How are orders?", "Sam")

    assert held(OPERATOR, remarks(), asked, ANSWER) is None
    assert held(OPERATOR, remarks(25_000), asked, remarks(100)) is HoldReason.NO_QUESTIONS
    short = [turn("", "x" * 2_900, "Pat"), asked] * 8
    assert held(*short) is HoldReason.NO_PREPARED_REMARKS


def test_a_question_in_the_remarks_themselves_starts_no_questions():
    second = turn("CEO", "Where do we stand? " + "x" * 7_000)

    assert held(OPERATOR, remarks(15_000), second) is HoldReason.NO_QUESTIONS


def test_a_question_of_investor_relations_is_not_one_of_an_analyst():
    host = turn("Analyst, Investor Relations", "Can everybody hear me?")

    assert held(host, remarks(), QUESTION, ANSWER) is None


def test_an_answer_at_length_is_no_prepared_remark():
    greeting = turn("Analyst, Example Bank", "Thanks for the time.")

    assert held(greeting, QUESTION, remarks(25_000)) is HoldReason.NO_PREPARED_REMARKS


# --- Another call ---


@pytest.mark.parametrize(
    "words",
    [
        "Thank you for joining us, and welcome to Chipco's Third Quarter Post-Earnings Analyst "
        "Call. I will now hand over.",
        "Good day. Welcome, everyone, to the Chipco, Inc. fiscal 2027 follow-up call.",
        "This is the Chipco post earnings conference call.",
        "Thanks for joining our followup call with analysts.",
        "My name is Jo, and I will be your operator for the Chipco post-earnings analyst call.",
        "I would like to welcome everyone to the Chipco Post Earnings Analyst Call.",
        "Chipco Post-Earnings Analyst Call. Good afternoon.",
        "Good day. Chipco Third Quarter Follow-Up Call",
        "Welcome to the Chipco third quarter earnings follow-on call.",
        "Welcome to Chipco's sell-side callback.",
        "Chipco Analyst Call-Back.",
    ],
)
def test_a_call_that_calls_itself_a_follow_up_is_held_however_long_it_is(words):
    assert held(turn("Operator", words), remarks(), QUESTION, ANSWER) is HoldReason.FOLLOW_UP_CALL
    assert held(turn("Operator", words)) is HoldReason.FOLLOW_UP_CALL


@pytest.mark.parametrize(
    "words",
    [
        "Welcome to Chipco's earnings call. We host a post-earnings call at five.",
        "Welcome to Chipco's earnings call, before our follow-up call with analysts.",
        "Welcome to Chipco. This is a reminder that we will hold a post-earnings call today.",
        "After the remarks we welcome your questions on our follow-up call.",
        "Thank you for joining us before our follow-up call.",
        "This is a note that the post-earnings call starts at five.",
        "Thank you for joining us today, please limit yourself to one question and one follow-up "
        "during the call.",
        "Thank you for joining us. To ask a follow-up question press star one on this call.",
        "This is the operator, limit yourself to one question and one follow-up on today's call.",
        "Welcome to Chipco. Join our post-earnings call.",
        "Welcome. If you lose the line, please dial in again. Please call back.",
        "This is Jo, and if you get disconnected, please call back.",
        "Call back.",
    ],
)
def test_a_call_that_only_mentions_a_follow_up_is_used(words):
    assert held(turn("Operator", words), remarks(), QUESTION, ANSWER) is None


def test_a_post_earnings_call_mentioned_in_an_answer_holds_nothing():
    mention = turn("CEO", "This is what we said on the post-earnings call.")

    assert held(OPERATOR, remarks(), QUESTION, mention, ANSWER) is None


def opened_with(*words: str, **changes) -> Verdict:
    opening = [turn("Operator", each) for each in words]
    return verdict(of(*opening, remarks(), QUESTION, ANSWER, **changes))


@pytest.mark.parametrize(
    "words",
    [
        "Welcome to the second quarter fiscal 2027 earnings call.",
        "Welcome to Chipco's Q2 2027 results webcast.",
        "Welcome to the 2Q27 earnings call.",
        "Welcome to Chipco Inc. and its earnings call for the second quarter.",
        "Thank you for joining us for Chipco's second quarter results conference call.",
        "Welcome to the third quarter and full year 2026 earnings call.",
        "Welcome to the Q3 FY26 earnings call.",
        "Welcome to the 2026 third quarter earnings call.",
    ],
)
def test_a_call_that_names_another_quarter_at_its_start_is_held(words):
    assert opened_with(words) == Verdict(HoldReason.OTHER_QUARTER)


@pytest.mark.parametrize(
    "words",
    [
        "Welcome to the earnings call.",
        "Welcome to the third quarter call.",
        "Welcome to the Q3 '27 call.",
        "Welcome to the 3rd quarter fiscal year 2027 call. We guide for the fourth quarter 2027.",
        "Third quarter 2027 revenue rose from the third quarter of 2026.",
        "Our guidance is for the fourth quarter. Welcome to the third quarter call.",
    ],
)
def test_a_call_that_names_its_own_quarter_or_none_is_used(words):
    assert opened_with(words) == USED


@pytest.mark.parametrize(
    "words",
    [
        "Unless otherwise noted, all comparisons are to the third quarter of fiscal 2026.",
        "After the strong second quarter results, welcome to Chipco's call.",
        "As we said on our second quarter earnings call, orders are strong.",
        "Following our second quarter 2027 earnings call in May, we met many investors.",
        "Our fourth quarter 2027 earnings conference call will be held in three months.",
        "Welcome to everyone who listened to the second quarter 2027 webcast.",
        "Welcome to our call, which we compare with our second quarter 2027 earnings call.",
        "The replay of the second quarter call is on our site.",
        "Welcome to the second quarter call. We will also speak of the third quarter.",
        "Welcome to Chipco's Q2 2027 results.",
    ],
)
@pytest.mark.parametrize("own", ["", "Welcome to the third quarter 2027 earnings call. "])
def test_a_quarter_that_is_not_clearly_the_calls_own_never_holds_it(words, own):
    assert opened_with(f"{own}{words}").held is None
    assert opened_with(f"{own}Hello.", f"{words} Hello.").held is None


def test_only_the_first_two_speakers_say_which_quarter_the_call_is_about():
    other = "Compared with the second quarter of 2027, the call went well."

    assert opened_with("Hello.", other).doubt is Doubt.OTHER_QUARTER
    assert opened_with("Hello.", "Hello.", other) == USED


@pytest.mark.parametrize(
    "release",
    [
        None,
        "No quarter named.",
        "Results for the fourth quarter of 2026, our third fiscal quarter.",
    ],
)
def test_another_name_is_only_noted_when_the_company_may_count_in_its_own_way(release):
    words = "Welcome to the fourth quarter 2026 earnings call."

    assert opened_with(words, release_text=release) == Verdict(None, Doubt.OTHER_QUARTER)


# --- A text stored for another call ---


def whole(about: str, opening: str = "Welcome.") -> list[Turn]:
    return [
        turn("Operator", opening),
        turn("CEO", made_up_words(f"{about}a", 14_000)),
        QUESTION,
        turn("CEO", made_up_words(f"{about}b", 9_000)),
    ]


def other(*turns: Turn, **changes) -> StoredText:
    return of(*turns, **{"item": "another call", "fiscal_quarter": "2027Q2", **changes})


def test_the_same_text_for_two_quarters_holds_both_as_nobody_knows_whose_it_is():
    text = of(*whole("one"))

    found = judge([text, other(*whole("one"))], [text, other(*whole("one"))])

    assert found == [Verdict(HoldReason.STORED_ELSEWHERE)] * 2


def test_nearly_the_same_text_is_held_and_one_that_shares_less_is_not():
    a, b = made_up_words("one", 14_000), made_up_words("two", 14_000)
    mine = of(turn("CEO", a), QUESTION, turn("CEO", made_up_words("three", 9_000)))
    near = other(turn("CEO", a), QUESTION, turn("CEO", made_up_words("four", 9_000)))
    far = other(turn("CEO", b), QUESTION, turn("CEO", made_up_words("three", 9_000)))

    assert verdict(mine, near).held is HoldReason.STORED_ELSEWHERE
    assert verdict(mine, far).held is None


def test_an_earlier_version_of_the_same_call_says_nothing():
    text = of(*whole("one"))

    assert verdict(text, replace(text)).held is None


@pytest.mark.parametrize("words", ["Welcome to Chipco.", "Welcome to the CHIP call."])
def test_a_text_that_names_one_of_two_companies_is_held_only_for_the_other(words):
    mine = of(*whole("one", words))
    theirs = other(*whole("one", words), ticker="BOLT", company="Boltworks Corp")

    found = judge([mine, theirs], [mine, theirs])

    assert [v.held for v in found] == [None, HoldReason.STORED_ELSEWHERE]


@pytest.mark.parametrize(
    ("words", "right_is_held", "wrong_is_held"),
    [
        ("Welcome to the third quarter 2027 earnings call.", False, True),
        ("Welcome to the third quarter 2027 call. The second quarter was good.", False, True),
        # Named later on only, and with the year before beside it.
        ("Hello. Revenue of the third quarter rose from the third quarter of 2026.", False, True),
        ("Hello.", True, True),
        # Neither: the call is of a year that no label has.
        ("Welcome to the third quarter 2025 earnings call.", True, True),
    ],
)
def test_of_two_quarters_with_one_text_the_one_it_names_wins(words, right_is_held, wrong_is_held):
    right = of(*whole("one", words), release_text=None)
    wrong = other(*whole("one", words), release_text=None)

    found = judge([right, wrong], [right, wrong])

    assert [v.held is HoldReason.STORED_ELSEWHERE for v in found] == [right_is_held, wrong_is_held]


def test_a_text_that_names_both_companies_is_held_for_both():
    words = "Welcome to Chipco, which bought from Boltworks."
    mine = of(*whole("one", words))
    theirs = other(*whole("one", words), ticker="BOLT", company="Boltworks Corp")

    assert [v.held for v in judge([mine, theirs], [mine, theirs])] == (
        [HoldReason.STORED_ELSEWHERE] * 2
    )


def test_a_transcript_held_for_its_own_words_does_not_hold_the_call_it_was_taken_from():
    opening = "Welcome to the third quarter 2027 call."
    release = "Results for the second quarter of fiscal 2027."
    mine = of(*whole("one", opening))
    theirs = other(*whole("one", opening), release_text=release)

    found = judge([mine, theirs], [mine, theirs])

    assert [v.held for v in found] == [None, HoldReason.OTHER_QUARTER]


# --- Versions of the rule ---


def test_a_rule_made_before_2027_judges_everything_again_and_a_later_one_does_not():
    first = {1: date(2026, 12, 26)}

    assert oldest_standing({**first, 2: date(2026, 12, 31)}) == 2
    assert oldest_standing({**first, 2: date(2026, 12, 31), 3: date(2027, 1, 1)}) == 2


def test_the_rules_are_numbered_in_the_order_of_their_dates():
    assert list(RULES) == list(range(1, RULE + 1))
    assert list(RULES.values()) == sorted(RULES.values())


def test_every_reason_has_words():
    assert WHAT.keys() == WHY.keys() == {*HoldReason, *Doubt}
