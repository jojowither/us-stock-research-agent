"""The texts a Call Reading is made from, and the check that every quote in it is management's
own words, found where the model says they are (ADR 0008)."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from earnings_signals.calls import FiscalQuarter, Transcript, Turn
from earnings_signals.signals import CallSignal, Evidence, Source

# Shorter quotes ("we expect") are found in almost any call and show nothing.
MIN_QUOTE_WORDS = 5
MIN_QUOTE_CHARACTERS = 25

# Characters a model often swaps for their plain form when it copies a sentence.
PLAIN_CHARACTERS = str.maketrans(
    {
        **dict.fromkeys("\u2018\u2019\u201a\u201b", "'"),
        **dict.fromkeys("\u201c\u201d\u201e\u201f", '"'),
        **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),
        "\u2026": "...",
    }
)
QUOTATION_MARKS = {'"': '"', "'": "'", "\u201c": "\u201d", "\u2018": "\u2019"}
WORD = re.compile(r"\w+(?:['.,]\w+)*")
# Not in the middle of a word ("don't") or of a number ("1.5", "10,000").
BEFORE_QUOTE = r"(?<!\w)(?<!\w')(?<!\d[.,])"
AFTER_QUOTE = r"(?!\w)(?!'\w)(?![.,]\d)"


@dataclass(frozen=True)
class CallTexts:
    """One Earnings Call to read, with the texts that tell what is new in it."""

    cik: int
    call: Transcript
    previous_call: Transcript | None
    release: str | None

    @property
    def ticker(self) -> str:
        return self.call.ticker

    @property
    def fiscal_quarter(self) -> FiscalQuarter:
        return self.call.fiscal_quarter

    @property
    def name(self) -> str:
        return f"{self.ticker} {self.fiscal_quarter}"

    @property
    def can_tell_what_is_new(self) -> bool:
        return self.release is not None or self.previous_call is not None

    def given(self) -> dict[Source, str]:
        """The texts the model is given, by the name it cites them under."""
        texts = {
            Source.RELEASE: self.release,
            Source.PREVIOUS_CALL: self.previous_call and self.previous_call.text,
            Source.CALL: self.call.text,
        }
        return {source: text for source, text in texts.items() if text is not None}

    def turns(self, source: Source) -> list[Turn]:
        """What each speaker said in a given text; a release is all the Company's own."""
        match source:
            case Source.RELEASE:
                return [Turn(speaker="", title="", text=self.release or "")]
            case Source.PREVIOUS_CALL:
                return [] if self.previous_call is None else self.previous_call.turns
            case Source.CALL:
                return self.call.turns

    def prompt(self) -> str:
        given = self.given()
        parts = [f"Company: {self.ticker}. Fiscal quarter of the call: {self.fiscal_quarter}."]
        parts += [f"<{source}>\n{text}\n</{source}>" for source, text in given.items()]
        parts += [f"No <{source}> is available." for source in Source if source not in given]
        return "\n\n".join(parts)


def without_added_marks(signals: Sequence[CallSignal]) -> list[CallSignal]:
    """The signals, without quotation marks the model put around a whole quote."""
    return [
        signal.model_copy(
            update={
                "evidence": [
                    Evidence(source=e.source, quote=_unmarked(e.quote)) for e in signal.evidence
                ]
            }
        )
        for signal in signals
    ]


def _unmarked(quote: str) -> str:
    text = quote.strip()
    if len(text) > 2 and QUOTATION_MARKS.get(text[0]) == text[-1]:
        return text[1:-1].strip() or quote
    return quote


def evidence_problems(signals: Sequence[CallSignal], texts: CallTexts) -> list[str]:
    """What the model has to correct, one line for each problem; empty when all is well."""
    problems = []
    kinds = [signal.kind for signal in signals]
    for kind in dict.fromkeys(kinds):
        if kinds.count(kind) > 1:
            problems.append(f"{kind} is listed more than once; merge its entries into one.")
    for signal in signals:
        problems += [f"{signal.kind}: {problem}" for problem in _source_problems(signal, texts)]
        for evidence in signal.evidence:
            if (problem := _quote_problem(evidence, texts)) is not None:
                problems.append(
                    f"{signal.kind}: the quote {evidence.quote!r} {problem} "
                    "Correct it, or drop the signal."
                )
    return problems


def _source_problems(signal: CallSignal, texts: CallTexts) -> list[str]:
    cited = {evidence.source for evidence in signal.evidence}
    problems = []
    if Source.CALL not in cited:
        problems.append("it has no quote from the call; add one, or drop the signal.")
    if not texts.can_tell_what_is_new:
        # new_in_call is set by code then, whatever the model says.
        return problems
    if signal.new_in_call and cited - {Source.CALL}:
        problems.append(
            "new_in_call is true, so it may quote the call only. If the release or the previous "
            "call already says it, set new_in_call to false; if not, remove their quotes."
        )
    if not signal.new_in_call and cited <= {Source.CALL}:
        problems.append(
            "new_in_call is false, so add the quote from the release or the previous call that "
            "already says it. If neither says it, set new_in_call to true."
        )
    return problems


def _quote_problem(evidence: Evidence, texts: CallTexts) -> str | None:
    """Why the quote is refused, as the end of a sentence that starts with it; None if it holds."""
    source = evidence.source
    given = texts.given()
    if source not in given:
        return f"cites {source}, which was not given to you."
    quote = _plain(evidence.quote)
    if len(WORD.findall(quote)) < MIN_QUOTE_WORDS or len(quote) < MIN_QUOTE_CHARACTERS:
        return (
            f"is too short to show anything: quote at least {MIN_QUOTE_WORDS} words and "
            f"{MIN_QUOTE_CHARACTERS} characters."
        )
    # A quote that starts or ends with a mark cuts no word there.
    before = BEFORE_QUOTE if quote[0].isalnum() else ""
    after = AFTER_QUOTE if quote[-1].isalnum() else ""
    whole = re.compile(before + re.escape(quote) + after)
    turns = [(turn, _plain(turn.text)) for turn in texts.turns(source)]
    speakers = [turn for turn, text in turns if whole.search(text)]
    if any(_is_management(turn) for turn in speakers):
        return None
    if speakers:
        return (
            f"was said by {speakers[0].speaker} ({speakers[0].title}), an analyst or the operator. "
            "Quote management's own words."
        )
    if any(quote in text for _, text in turns):
        return "starts or ends in the middle of a word or number. Quote whole words."
    if quote in _plain(given[source]):
        return (
            "runs over a speaker's name or into another speaker's words. "
            "Quote one speaker, without the name."
        )
    return f"is not in {source}. Copy the words exactly as they are there."


def _is_management(turn: Turn) -> bool:
    speaker, title = turn.speaker.strip().casefold(), turn.title.strip().casefold()
    return "operator" not in (speaker, title) and "analyst" not in title


def _plain(text: str) -> str:
    """The text with one form for each kind of space, quotation mark, ellipsis and dash."""
    words = " ".join(text.translate(PLAIN_CHARACTERS).split())
    # Writers differ in "a--b", "a - b" and "a-b" for the same dash.
    return re.sub(r" ?-+ ?", "-", words)
