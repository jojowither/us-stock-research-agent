"""The shape of an Earnings Call, drawn from its transcript: numbers and marks, never its words."""

import re
from collections.abc import Sequence

from pydantic import BaseModel, Field

from earnings_signals.calls import Turn
from earnings_signals.evidence import find_quote
from earnings_signals.signals import CallSignal, Source

SLICES = 72
LONG_SPEECH_WORDS = 250
# An abbreviation's full stop counts too, which is close enough for a picture.
SENTENCE_END = re.compile(r"""(?<=[.?!])["'\u201d\u2019)\]]*\s+""")


class CallSlice(BaseModel):
    """One of the equally long pieces of a call."""

    height: float = Field(
        ge=0,
        le=1,
        description="The mean length in words of the sentences the slice's words belong to, "
        "scaled within the call: 0 is its lowest slice, 1 its third highest and the two above "
        "it, so that one very long sentence does not flatten the rest. All are 0 when equal.",
    )
    long_speech: bool = Field(
        description="The shade: true when most of the slice belongs to speeches of "
        f"{LONG_SPEECH_WORDS} words or more, false in the quick exchange of questions and answers."
    )
    new_warning: bool = Field(
        description="Whether the slice holds words of a quote from this call for a Call Signal "
        "that is New in the Call."
    )


class CallShape(BaseModel):
    slices: list[CallSlice] = Field(
        min_length=SLICES,
        max_length=SLICES,
        description=f"The call from start to end in {SLICES} slices of equally many words. In a "
        "shorter call, neighbouring slices share a word.",
    )


def call_shape(turns: Sequence[Turn], signals: Sequence[CallSignal]) -> CallShape:
    """The shape of a call, with the quotes of `signals` that are new in it marked."""
    # For each word of the call: its sentence's length, and whether its speech is a long one.
    lengths: list[int] = []
    in_long_speech: list[bool] = []
    turn_starts = []
    for turn in turns:
        turn_starts.append(len(lengths))
        sentences = [len(sentence.split()) for sentence in SENTENCE_END.split(turn.text)]
        lengths += [length for length in sentences for _ in range(length)]
        in_long_speech += [sum(sentences) >= LONG_SPEECH_WORDS] * sum(sentences)
    if not lengths:
        flat = CallSlice(height=0, long_speech=False, new_warning=False)
        return CallShape(slices=[flat] * SLICES)

    warnings: set[int] = set()
    for signal in signals:
        for evidence in signal.evidence:
            if not signal.new_in_call or evidence.source is not Source.CALL:
                continue
            if (place := find_quote(evidence.quote, turns)) is not None:
                warnings.update(turn_starts[place.turn] + word for word in place.words)

    pieces = [_words_of_slice(number, len(lengths)) for number in range(SLICES)]
    means = [sum(lengths[word] for word in words) / len(words) for words in pieces]
    # To the third highest: one or two very long sentences would flatten all the others.
    lowest, top = min(means), sorted(means)[-3]
    return CallShape(
        slices=[
            CallSlice(
                height=(mean - lowest) / (top - lowest) if mean < top else float(mean > lowest),
                long_speech=sum(in_long_speech[word] for word in words) * 2 > len(words),
                new_warning=not warnings.isdisjoint(words),
            )
            for words, mean in zip(pieces, means, strict=True)
        ]
    )


def _words_of_slice(number: int, words: int) -> range:
    start = number * words // SLICES
    # At least one word, also in a call of fewer words than slices.
    return range(start, max(start + 1, (number + 1) * words // SLICES))
