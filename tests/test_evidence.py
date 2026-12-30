"""Each refusal of a quote, with the reason the model is told."""

import pytest

from earnings_signals.calls import Transcript, Turn
from earnings_signals.evidence import (
    CallTexts,
    evidence_problems,
    find_quote,
    outlook_in_release,
    with_checked_reader_fields,
    without_added_marks,
)
from earnings_signals.signals import CallSignal, Evidence, SignalKind, Source

SAID = (
    "We\u2019re seeing \u201cpushouts\u201d \u2014 two large\ncustomers  moved 10,000 units\u2026"
)
PLAIN = 'We\'re seeing "pushouts" -- two large customers moved 10,000 units...'
RELEASE = "Two customers moved their orders into next year."


def turn(speaker: str, title: str, text: str) -> Turn:
    return Turn(speaker=speaker, title=title, text=text)


CALL = Transcript(
    ticker="NVDA",
    fiscal_quarter="2027Q3",
    turns=[
        turn("Operator", "", "Good afternoon and welcome to the call today."),
        turn("Pat", "CEO", SAID),
        turn("Sam", "CFO", "We don't expect that to change this year."),
        turn("Kim", "Equity Analyst", "It sounds like customers are cancelling orders."),
        turn("Lee", "Operator", "That was the last question we have today."),
    ],
)
PREVIOUS = Transcript(
    ticker="NVDA",
    fiscal_quarter="2027Q2",
    turns=[turn("Pat", "CEO", "All of our orders are right on schedule.")],
)
TEXTS = CallTexts(cik=1, call=CALL, previous_call=PREVIOUS, release=RELEASE)


def signal(*evidence: tuple[str, str], new: bool = True) -> CallSignal:
    return CallSignal(
        kind=SignalKind.CUSTOMER_DELAY,
        new_in_call=new,
        explanation="Made up.",
        evidence=[Evidence(source=Source(source), quote=quote) for source, quote in evidence],
    )


def problems(*evidence: tuple[str, str], new: bool = True, texts: CallTexts = TEXTS) -> list[str]:
    return evidence_problems([signal(*evidence, new=new)], texts)


@pytest.mark.parametrize(
    "quote",
    [
        SAID,
        PLAIN,
        'We\'re seeing "pushouts"\u2014two large customers moved 10,000 units',
        "\u201cpushouts\u201d \u2014 two large customers moved",
        "two large customers moved 10,000 units...",
    ],
)
def test_a_quote_may_differ_in_spaces_and_in_the_form_of_its_marks(quote):
    assert problems(("call", quote)) == []
    assert find_quote(quote, CALL.turns) is not None


@pytest.mark.parametrize(
    ("quote", "reason"),
    [
        ('we\'re seeing "pushouts" - two large customers', "is not in call"),
        ("We're seeing pushouts - two large customers", "is not in call"),
        ("two big customers moved 10,000 units", "is not in call"),
        ("large customers moved", "is too short"),
        ("We don't expect it", "is too short"),
        (" ", "is too short"),
        ("large customers moved 10,000 unit", "middle of a word or number"),
        ("wo large customers moved 10,000 units", "middle of a word or number"),
        ('We\'re seeing "pushouts" - two large customers moved 10', "middle of a word or number"),
        ("t expect that to change this year", "middle of a word or number"),
        ('Pat (CEO): We\'re seeing "pushouts"', "a speaker's name or into another"),
        ("moved 10,000 units... Sam (CFO): We don't expect", "a speaker's name or into another"),
        ("It sounds like customers are cancelling orders.", "was said by Kim (Equity Analyst)"),
        ("Good afternoon and welcome to the call today.", "was said by Operator (no title)"),
        ("That was the last question we have today.", "was said by Lee (Operator)"),
    ],
)
def test_a_refused_quote_is_named_with_the_reason(quote, reason):
    [problem] = problems(("call", quote))
    assert problem.startswith(f"customer_delay: the quote {quote!r} ")
    assert reason in problem


def test_a_short_whole_statement_is_enough():
    said = "We are withdrawing guidance."
    assert problems(("call", said), texts=with_turns(turn("Pat", "CEO", said))) == []


def with_turns(*turns: Turn) -> CallTexts:
    return CallTexts(1, CALL.model_copy(update={"turns": list(turns)}), PREVIOUS, RELEASE)


STATEMENT = "Customers are moving their orders out."


@pytest.mark.parametrize(
    "title",
    ["Conference Operator", "SENIOR ANALYST", "Research analyst, Big Bank", "Customer", "", "  "],
)
def test_only_a_management_title_makes_a_statement_managements(title):
    texts = with_turns(turn("Kim", title, STATEMENT), turn("Pat", "CEO", "Thank you."))
    [problem] = problems(("call", STATEMENT), texts=texts)
    assert "was said by Kim (" in problem
    assert "who is not known to be management" in problem


def test_a_speaker_titled_elsewhere_in_the_call_needs_no_title_again():
    texts = with_turns(turn("Pat", "CEO", "Welcome."), turn("PAT ", "", STATEMENT))
    assert problems(("call", STATEMENT), texts=texts) == []


@pytest.mark.parametrize(
    ("said", "quote"),
    [
        ("Cus\u00adtomers are\u200b moving their orders out.", STATEMENT),
        (STATEMENT, "Customers are mov\u00ading their\ufeff orders out."),
        (f"That was in 2026.{STATEMENT}", STATEMENT),
    ],
    ids=["unseen-in-text", "unseen-in-quote", "lost-space-after-a-number"],
)
def test_unseen_characters_and_a_lost_space_do_not_matter(said, quote):
    texts = with_turns(turn("Pat", "CEO", said))
    assert problems(("call", quote), texts=texts) == []
    assert find_quote(quote, texts.call.turns) is not None


def test_a_quote_never_starts_inside_a_number():
    texts = with_turns(turn("Pat", "CEO", "We will spend 1.5 million dollars more on it."))
    [problem] = problems(("call", "5 million dollars more on it."), texts=texts)
    assert "middle of a word or number" in problem


def test_words_management_repeats_after_an_analyst_are_managements():
    repeated = "It sounds like customers are cancelling orders."
    turns = [*CALL.turns, turn("Pat", "CEO", f"Yes. {repeated}")]
    texts = CallTexts(1, CALL.model_copy(update={"turns": turns}), PREVIOUS, RELEASE)

    assert problems(("call", repeated), texts=texts) == []


def test_a_quote_must_be_in_the_text_it_names():
    [problem] = problems(("call", PLAIN), ("previous_call", PLAIN), new=False)
    assert "is not in previous_call" in problem


def test_a_text_that_was_not_given_cannot_be_cited():
    texts = CallTexts(1, CALL, PREVIOUS, None)
    [problem] = problems(("call", PLAIN), ("release", RELEASE), new=False, texts=texts)
    assert "cites release, which was not given to you" in problem


def test_a_signal_needs_a_quote_from_the_call_itself():
    [problem] = problems(("release", RELEASE), new=False)
    assert "it has no quote from the call" in problem


def test_what_is_new_may_quote_the_call_only():
    [problem] = problems(("call", PLAIN), ("release", RELEASE))
    assert "new_in_call is true, so it may quote the call only" in problem


def test_what_is_not_new_needs_the_quote_that_says_it_already():
    [problem] = problems(("call", PLAIN), new=False)
    assert "new_in_call is false, so add the quote from the release or the previous" in problem
    assert problems(("call", PLAIN), ("release", RELEASE), new=False) == []
    earlier = "All of our orders are right on schedule."
    assert problems(("call", PLAIN), ("previous_call", earlier), new=False) == []


@pytest.mark.parametrize("new", [True, False])
def test_without_a_text_to_compare_new_in_call_is_not_checked(new):
    assert problems(("call", PLAIN), new=new, texts=CallTexts(1, CALL, None, None)) == []


def test_a_kind_is_listed_once():
    [problem] = evidence_problems([signal(("call", PLAIN))] * 2, TEXTS)
    assert "customer_delay is listed more than once" in problem


@pytest.mark.parametrize(
    ("quote", "kept"),
    [
        ('"two large customers moved"', "two large customers moved"),
        ("\u201ctwo large customers moved\u201d", "two large customers moved"),
        ("two large customers moved", "two large customers moved"),
        ('"pushouts" from two customers', '"pushouts" from two customers'),
    ],
)
def test_marks_put_around_a_whole_quote_are_taken_off(quote, kept):
    [cleaned] = without_added_marks([signal(("call", quote))])
    assert cleaned.evidence[0].quote == kept


@pytest.mark.parametrize(
    ("source", "quote", "kept"),
    [
        ("previous_call", "We expect revenue of 90 to 100 million dollars.", True),
        ("release", RELEASE, True),
        ("previous_call", "I assume you still expect 100 million dollars.", False),
    ],
    ids=["management", "release", "analyst"],
)
def test_an_earlier_outlook_is_the_companys_own_words(source, quote, kept):
    previous = PREVIOUS.model_copy(
        update={
            "turns": [
                turn("Pat", "CEO", "We expect revenue of 90 to 100 million dollars."),
                turn("Kim", "Equity Analyst", "I assume you still expect 100 million dollars."),
            ]
        }
    )
    earlier = Evidence(source=Source(source), quote=quote)
    cut = signal(("call", PLAIN)).model_copy(
        update={"kind": SignalKind.GUIDANCE_CUT, "earlier_outlook": earlier}
    )

    [checked], refused = with_checked_reader_fields([cut], CallTexts(1, CALL, previous, RELEASE))

    assert checked.earlier_outlook == (earlier if kept else None)
    assert refused == (0 if kept else 1)


@pytest.mark.parametrize(
    ("said", "quote", "words"),
    [
        (SAID, PLAIN, range(0, 10)),
        (SAID, "two large customers moved 10,000 units...", range(4, 10)),
        # Marks that stand alone, or that nobody sees, move no word.
        (
            "So - \u2014 yes. Cus\u00adtomers \u200b are leaving us now.",
            "are leaving us",
            range(6, 9),
        ),
        ("We lost 1.5 million units. Then 5 million units.", "5 million units.", range(6, 9)),
    ],
)
def test_a_quote_is_placed_by_the_words_of_the_text_as_stored(said, quote, words):
    place = find_quote(quote, [turn("Pat", "CEO", "Welcome."), turn("Pat", "CEO", said)])

    assert place is not None
    assert (place.turn, place.words) == (1, words)


def test_a_quote_is_placed_where_management_says_it_not_an_analyst():
    turns = [turn("Kim", "Equity Analyst", STATEMENT), turn("Pat", "CEO", f"Yes. {STATEMENT}")]

    place = find_quote(STATEMENT, turns)

    assert place is not None
    assert (place.turn, place.words) == (1, range(1, 7))
    assert find_quote(STATEMENT, turns[:1]) is None


# A lowered outlook that the release gives too ------------------------------------------------

EARLIER_RANGE = "We expect revenue between $430 million and $441 million for the year."


def said_in_release(
    quote: str, release: str | None, previous: str | None = EARLIER_RANGE, **changes: object
) -> list[str]:
    def said(quarter: str, text: str) -> Transcript:
        return Transcript(ticker="NVDA", fiscal_quarter=quarter, turns=[turn("Sam", "CFO", text)])

    texts = CallTexts(
        1, said("2027Q3", quote), previous and said("2027Q2", previous) or None, release
    )
    cut = signal(("call", quote)).model_copy(update={"kind": SignalKind.GUIDANCE_CUT, **changes})
    assert evidence_problems([cut], texts) == []
    return outlook_in_release([cut], texts)


LOWERED = "For the year we now expect revenue between $430 million and $435 million."


@pytest.mark.parametrize(
    ("quote", "line"),
    [
        (LOWERED, "Chipco expects revenue of approximately $430 million to $435 million."),
        (LOWERED, "Revenue $430 - 435 million $1.2 - 1.3 billion"),
        (LOWERED, "Revenue of $0.430 billion to $0.435 billion"),
        ("We expect earnings per share in the range of $0.30 to $0.32.", "EPS $0.30 \u2013 $0.32"),
        ("We now expect a gross margin of 71% to 72% this year.", "Gross margin of 71 to 72%"),
        (
            "We now expect revenue of $430 million, plus or minus 2%.",
            "Revenue is expected to be $430 million, plus or minus 2%.",
        ),
    ],
)
def test_a_cut_whose_range_the_release_gives_is_not_new(quote, line):
    assert said_in_release(quote, f"Chipco Reports Results.\n{line}\nThe end.") == [line]


def test_only_the_sentence_with_the_range_is_given():
    release = "Orders grew. Revenue will be $430 million to $435 million. Margins hold."
    assert said_in_release(LOWERED, release) == ["Revenue will be $430 million to $435 million."]


def test_every_line_with_a_shared_range_is_named():
    # Without a previous call, code cannot tell the old range from the new one.
    assert said_in_release(
        "We lower our revenue outlook from $440 - 450 million to $430 - 435 million.",
        "Before: $440 - 450 million\nNow: $430 - 435 million",
        None,
    ) == ["Before: $440 - 450 million", "Now: $430 - 435 million"]


@pytest.mark.parametrize(
    ("quote", "release", "previous"),
    [
        (LOWERED, "Revenue of $430 million to $441 million", EARLIER_RANGE),
        # One figure is found in a release by chance too often.
        ("We now expect revenue of about $430 million this year.", "Revenue $430 million", None),
        # The range before the cut, which the release still gives.
        (
            "We lower our outlook of $430 million to $441 million, but give no new one.",
            "Revenue of $430 million to $441 million",
            EARLIER_RANGE,
        ),
        ("We now expect a gross margin of 71% to 72% this year.", "Between $71 and $72", None),
        (LOWERED, None, EARLIER_RANGE),
    ],
    ids=["another range", "one figure", "the earlier range", "other unit", "no release"],
)
def test_a_cut_whose_new_range_the_release_does_not_give_stays_new(quote, release, previous):
    assert said_in_release(quote, release, previous) == []


def test_the_range_of_a_cut_is_compared_without_a_previous_call_too():
    assert len(said_in_release(LOWERED, "Revenue $430 - 435 million", None)) == 1


def test_only_a_guidance_cut_that_is_marked_new_is_compared():
    release = "Revenue $430 - 435 million"
    assert said_in_release(LOWERED, release, kind=SignalKind.CAUTIOUS_TONE) == []
    known = signal(("call", LOWERED), new=False).model_copy(
        update={"kind": SignalKind.GUIDANCE_CUT}
    )
    texts = CallTexts(1, CALL, None, release)
    assert outlook_in_release([known], texts) == []
