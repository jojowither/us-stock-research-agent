"""The texts a Call Reading is made from, and the check that every quote in it is management's
own words, found where the model says they are (ADR 0008)."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from earnings_signals.calls import FiscalQuarter, Transcript, Turn
from earnings_signals.release_instructions import Unit
from earnings_signals.release_text import find_expressions
from earnings_signals.signals import CallSignal, Evidence, SignalKind, Source

# Shorter quotes ("we expect") are found in almost any call and show nothing.
MIN_QUOTE_WORDS = 4
MIN_QUOTE_CHARACTERS = 20

# Characters a model often swaps for their plain form when it copies a sentence.
PLAIN_CHARACTERS = str.maketrans(
    {
        **dict.fromkeys("\u2018\u2019\u201a\u201b", "'"),
        **dict.fromkeys("\u201c\u201d\u201e\u201f", '"'),
        **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),
        "\u2026": "...",
        # Soft hyphens and zero-width characters, which nobody sees.
        **dict.fromkeys("\u00ad\u200b\u200c\u200d\u2060\ufeff", ""),
    }
)
QUOTATION_MARKS = {'"': '"', "'": "'", "\u201c": "\u201d", "\u2018": "\u2019"}
WORD = re.compile(r"\w+(?:['.,]\w+)*")
# Not in the middle of a word ("don't") or of a number ("1.5", "10,000"). A word may follow a
# number's full stop ("in 2026.We"), where a transcript lost the space between sentences.
BEFORE_QUOTE = r"(?<!\w)(?<!\w')"
BEFORE_DIGIT = r"(?<!\d[.,])"
AFTER_QUOTE = r"(?!\w)(?!'\w)(?![.,]\d)"


@dataclass(frozen=True)
class CallTexts:
    """One Earnings Call to read, with the texts that tell what is new in it."""

    cik: int
    call: Transcript
    previous_call: Transcript | None
    release: str | None
    # The SEC's number for that release.
    release_accession: str | None = None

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


def with_checked_reader_fields(
    signals: Sequence[CallSignal], texts: CallTexts
) -> tuple[list[CallSignal], int]:
    """The same signals, without a `lowered` or `earlier_outlook` that does not apply or whose
    quote is refused, and how many quotes were refused. Never a problem for the model to correct:
    asked again, it could drop the signal, and these fields must not decide whether one counts
    (ADR 0008)."""
    checked = []
    refused = 0
    for signal in signals:
        is_cut = signal.kind is SignalKind.GUIDANCE_CUT
        earlier = signal.earlier_outlook if is_cut and signal.new_in_call else None
        if earlier is not None:
            earlier = Evidence(source=earlier.source, quote=_unmarked(earlier.quote))
            if earlier.source is Source.CALL or _quote_problem(earlier, texts) is not None:
                earlier = None
                refused += 1
        lowered = signal.lowered if is_cut else None
        checked.append(signal.model_copy(update={"lowered": lowered, "earlier_outlook": earlier}))
    return checked, refused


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


def outlook_already_in_release(signals: Sequence[CallSignal], texts: CallTexts) -> list[str]:
    """One line for each guidance cut that is marked new although the release gives the same
    range, and the previous call does not. A question to the model, not proof: the range in the
    release may be of another measure or period. A single figure is not compared, as a release
    holds many by chance. Not seen: a range whose unit, or whose other end, stands elsewhere in a
    table."""
    if texts.release is None:
        return []
    before = set() if texts.previous_call is None else set(_ranges(texts.previous_call.text))
    in_release = _ranges(texts.release)
    problems = []
    for signal in signals:
        if signal.kind is not SignalKind.GUIDANCE_CUT or not signal.new_in_call:
            continue
        said = _ranges("\n".join(evidence.quote for evidence in signal.evidence))
        shared = [in_release[found] for found in said if found in in_release.keys() - before]
        if shared:
            problems.append(
                f"{signal.kind}: new_in_call is true, but the release gives the same range: "
                f"{' and '.join(map(repr, dict.fromkeys(shared)))}. If that is the lowered "
                "outlook, keep the signal, set new_in_call to false and add a quote from the "
                "release that has it, even when it does not call the outlook lowered; take in the "
                "words before or after when the line is shorter than 4 words or 20 characters. If "
                "it is another measure or period, give the same answer again."
            )
    return problems


def _ranges(text: str) -> dict[tuple[bool, Decimal, Decimal], str]:
    """Each range of percentages or amounts in the text, with the first line that has it."""
    ranges: dict[tuple[bool, Decimal, Decimal], str] = {}
    for line in text.splitlines():
        for found in find_expressions(line):
            if len(found.parts) == 2:
                ranges.setdefault((found.is_percent, *found.bounds(Unit.DOLLARS)), line.strip())
    return ranges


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
    whole = _whole_words(quote)
    turns = [(turn, _plain(turn.text)) for turn in texts.turns(source)]
    speakers = [turn for turn, text in turns if whole.search(text)]
    if source is Source.RELEASE and speakers:
        return None
    management = _management_names(texts.turns(source))
    if any(_is_management(turn, management) for turn in speakers):
        return None
    if speakers:
        return (
            f"was said by {speakers[0].speaker} ({speakers[0].title or 'no title'}), who is not "
            "known to be management. "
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


@dataclass(frozen=True)
class QuotePlace:
    """Where a quote stands in a call."""

    # The index of the turn, and of the quote's words in its text split at spaces.
    turn: int
    words: range


def find_quote(quote: str, turns: Sequence[Turn]) -> QuotePlace | None:
    """Where management first says the quote, matched as when it was accepted, so that every
    accepted quote from a call is found; None when management does not say it."""
    plain = _plain(quote)
    if not _letters(plain):
        return None
    whole = _whole_words(plain)
    management = _management_names(turns)
    for index, turn in enumerate(turns):
        text = _plain(turn.text)
        if not _is_management(turn, management) or (match := whole.search(text)) is None:
            continue
        # _plain joins and drops words made of marks, but keeps every letter and digit. Counting
        # those leads back to the words of the text as it is stored.
        word_of_letter = [
            number for number, word in enumerate(turn.text.split()) for _ in range(_letters(word))
        ]
        first = _letters(text[: match.start()])
        last = first + _letters(match.group()) - 1
        return QuotePlace(index, range(word_of_letter[first], word_of_letter[last] + 1))
    return None


def _letters(text: str) -> int:
    """How many letters and digits the text has."""
    return sum(character.isalnum() for character in text)


def _whole_words(quote: str) -> re.Pattern[str]:
    """Finds a plain quote where it cuts no word or number."""
    # A quote that starts or ends with a mark cuts no word there.
    before = BEFORE_QUOTE if quote[0].isalnum() else ""
    before += BEFORE_DIGIT if quote[0].isdigit() else ""
    after = AFTER_QUOTE if quote[-1].isalnum() else ""
    return re.compile(before + re.escape(quote) + after)


def _management_names(turns: Sequence[Turn]) -> set[str]:
    return {_key(turn.speaker) for turn in turns if _has_management_title(turn)}


def _is_management(turn: Turn, management: set[str]) -> bool:
    """Whether management speaks; `management` names who has such a title somewhere in the call,
    for the turns where the transcript leaves it out."""
    if _key(turn.speaker) == "operator":
        return False
    return _has_management_title(turn) or (
        not turn.title.strip() and _key(turn.speaker) in management
    )


def _has_management_title(turn: Turn) -> bool:
    # An analyst titled only "Managing Director, Big Bank" passes, and so does a guest titled
    # "CEO of Otherco": no simple rule tells another firm from the Company's own divisions. The
    # instructions ask for management's words.
    title = _key(turn.title)
    return title not in ("", "customer") and "operator" not in title and "analyst" not in title


def _key(name: str) -> str:
    return name.strip().casefold()


def _plain(text: str) -> str:
    """The text with one form for each kind of space, quotation mark, ellipsis and dash."""
    words = " ".join(text.translate(PLAIN_CHARACTERS).split())
    # Writers differ in "a--b", "a - b" and "a-b" for the same dash.
    return re.sub(r" ?-+ ?", "-", words)
