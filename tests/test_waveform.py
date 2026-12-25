"""The shape of a made-up call, slice by slice."""

import pytest

from earnings_signals.calls import Turn
from earnings_signals.signals import CallSignal, Evidence, SignalKind, Source
from earnings_signals.waveform import SLICES, call_shape

QUOTE = "Two large customers moved their orders."


def said(text: str, title: str = "CEO") -> Turn:
    return Turn(speaker=f"Pat {title}", title=title, text=text)


def sentence(words: int) -> str:
    return " ".join(["word"] * words) + "."


def signal(quote: str, source: Source = Source.CALL, new: bool = True) -> CallSignal:
    return CallSignal(
        kind=SignalKind.CUSTOMER_DELAY,
        new_in_call=new,
        explanation="Made up.",
        evidence=[Evidence(source=source, quote=quote)],
    )


def marked(turns: list[Turn], *signals: CallSignal) -> list[int]:
    slices = call_shape(turns, signals).slices
    assert len(slices) == SLICES
    return [number for number, piece in enumerate(slices) if piece.new_warning]


def test_height_is_the_mean_sentence_length_scaled_within_the_call():
    # Ten words a slice: a third of the slices in sentences of 5, of 10 and of 2 words.
    third = SLICES // 3
    texts = [
        " ".join([sentence(5)] * 2 * third),
        " ".join([sentence(10)] * third),
        " ".join([sentence(2)] * 5 * third),
    ]

    heights = [piece.height for piece in call_shape([said(text) for text in texts], []).slices]

    assert heights == [pytest.approx(3 / 8)] * third + [1] * third + [0] * third


def test_a_sentence_ends_at_each_mark_and_with_its_speaker():
    # One word a slice: sentences of 8, 3, 2, 3, 48 and 8 words, the last two without a mark.
    turns = [said(f"{sentence(8)} Is it so? It is! Yes, it is."), said("word " * 48)]
    turns.append(said("word " * 8))

    heights = [piece.height for piece in call_shape(turns, []).slices]

    lengths = [8] * 8 + [3] * 3 + [2] * 2 + [3] * 3 + [48] * 48 + [8] * 8
    assert heights == pytest.approx([(length - 2) / 46 for length in lengths])


@pytest.mark.parametrize("closing", ['"', "'", "\u201d", "\u2019", ")", "]", '.")'])
def test_a_closing_mark_after_the_full_stop_ends_the_sentence_too(closing):
    turns = [said(f"{sentence(8)}{closing} {sentence(64)}")]

    heights = [piece.height for piece in call_shape(turns, []).slices]

    assert heights == [0] * 8 + [1] * 64


def test_one_very_long_sentence_does_not_flatten_the_rest():
    # Ten words a slice, of which the long sentence fills two.
    fives, long = [said(sentence(5))] * 70, said(sentence(20))
    twos = [said(sentence(2))] * 175

    heights = [piece.height for piece in call_shape([*twos, *fives, long], []).slices]
    otherwise_equal = [piece.height for piece in call_shape([*fives, *fives, long], []).slices]

    assert heights == [0] * 35 + [1] * 37
    assert otherwise_equal == [0] * 70 + [1] * 2


@pytest.mark.parametrize(("words", "shaded"), [(250, 25), (255, 25), (256, 26)])
def test_a_slice_is_shaded_when_most_of_it_is_a_long_speech(words, shaded):
    # Ten words a slice, 720 in all.
    turns = [said(sentence(words)), said(sentence(240)), said(sentence(480 - words))]

    shades = [piece.long_speech for piece in call_shape(turns, []).slices]

    assert shades == [True] * shaded + [False] * (72 - shaded)


def test_a_speech_one_word_short_is_not_long():
    shape = call_shape([said(sentence(249)), said(sentence(249))], [])

    assert not any(piece.long_speech for piece in shape.slices)


# Six words of a call of 720, ten in a slice.
@pytest.mark.parametrize(
    ("before", "expected"),
    [(0, [0]), (714, [71]), (355, [35, 36]), (354, [35]), (360, [36])],
    ids=["start", "end", "across-two", "up-to-the-border", "from-the-border"],
)
def test_the_slices_a_new_quote_touches_are_marked(before, expected):
    parts = [sentence(before) if before else "", QUOTE]
    parts.append(sentence(714 - before) if before < 714 else "")

    assert marked([said(" ".join(parts))], signal(QUOTE)) == expected
    assert marked([said(part) for part in parts], signal(QUOTE)) == expected


def test_a_long_quote_marks_every_slice_between_its_ends():
    long = f"We begin here {sentence(27)}"
    turns = [said(sentence(100)), said(f"{long} {sentence(590)}")]

    assert marked(turns, signal(long)) == [10, 11, 12]


def test_only_quotes_from_the_call_for_signals_new_in_it_are_marked():
    turns = [said(f"{QUOTE} {sentence(714)}")]

    assert marked(turns, signal(QUOTE, Source.RELEASE)) == []
    assert marked(turns, signal(QUOTE, Source.PREVIOUS_CALL)) == []
    assert marked(turns, signal(QUOTE, new=False)) == []


def test_a_quote_that_is_not_found_marks_nothing():
    turns = [said(f"{sentence(719)} \u2014")]

    assert marked(turns, signal(QUOTE), signal("\u2014")) == []


def test_a_call_shorter_than_the_slices_still_fills_them():
    turns = [said("Thank you all."), said(QUOTE)]

    slices = call_shape(turns, [signal(QUOTE)]).slices

    # Nine words, eight slices each.
    assert [piece.new_warning for piece in slices] == [False] * 24 + [True] * 48
    assert [piece.height for piece in slices] == [0] * 24 + [1] * 48


@pytest.mark.parametrize("turns", [[], [said(" ")], [said("Hello.")]])
def test_a_call_with_nothing_to_compare_is_flat(turns):
    assert [piece.height for piece in call_shape(turns, []).slices] == [0] * SLICES
