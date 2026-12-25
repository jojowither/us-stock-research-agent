"""Whether a transcript is held: kept, but not used, because it is not the whole Earnings Call it is
stored as (ADR 0008). Decided by texts alone: never by a price, a score or the time.

The limits come from the 43 transcripts stored on 2026-12-26: 42 good ones, and ONE bad one, the
call analysts had with management some hours later. Each limit lies well below the least of the
good ones. A real call held wrongly shows as such on the pages."""

import re
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from earnings_signals.calls import FiscalQuarter, Turn

# Every version of the rule and the day it came. Every change to what is held needs a new one.
RULES = {
    # Follow-up calls only. It never ran on the live database.
    1: date(2026, 12, 26),
    2: date(2026, 12, 26),
}
RULE = max(RULES)
# From here on a new rule judges only transcripts without a verdict: once returns are known, nobody
# may change which calls the Stopping Rule counts by changing this file.
VERDICTS_STAND_FROM = date(2027, 1, 1)


def oldest_standing(rules: dict[int, date]) -> int:
    """The rule whose verdicts, and those of every later one, are not judged again."""
    return max(rule for rule, since in rules.items() if since < VERDICTS_STAND_FROM)


# Of the good ones the shortest has 32,061 characters.
MIN_CHARACTERS = 20_000
# Before the first analyst: 6,128 in the good ones, 1,476 in the bad one.
MIN_REMARKS = 3_000
# From the first analyst to the end: 12,321.
MIN_QUESTIONS = 6_000
# Of the 8-word sequences of the smaller text, the share that is also in the other one. No two of
# the 43 share more than 0.083.
SAME_TEXT = 0.5
SEQUENCE = 8
# A call says what it is right at its start: the operator, then investor relations.
OPENING_TURNS = 3
# The third speaker already compares with other quarters.
NAMING_TURNS = 2


class HoldReason(StrEnum):
    FOLLOW_UP_CALL = "follow_up_call"
    OTHER_QUARTER = "other_quarter"
    STORED_ELSEWHERE = "stored_elsewhere"
    TOO_SHORT = "too_short"
    NO_PREPARED_REMARKS = "no_prepared_remarks"
    NO_QUESTIONS = "no_questions"
    # `judge` never gives it: no verdict is stored.
    NOT_CHECKED = "not_checked"


class Doubt(StrEnum):
    """Signs that some good calls have too, so they only name a call and never hold it."""

    # A good one can rest on a single mention, or on a word that is not a name alone.
    COMPANY_NOT_NAMED = "company_not_named"
    # 2 of the 42 good ones close in other words.
    NO_CLOSING_WORDS = "no_closing_words"


_ANOTHER_CALL = "the source sent another call's transcript"
# What is wrong and how that shows, both for the reader and to stand after a colon.
WHAT = {
    HoldReason.FOLLOW_UP_CALL: _ANOTHER_CALL,
    HoldReason.OTHER_QUARTER: _ANOTHER_CALL,
    HoldReason.STORED_ELSEWHERE: _ANOTHER_CALL,
    HoldReason.NO_PREPARED_REMARKS: _ANOTHER_CALL,
    HoldReason.TOO_SHORT: "the transcript is too short to be the whole call",
    HoldReason.NO_QUESTIONS: "the transcript lacks the analysts' questions, so it is not the whole "
    "call",
    HoldReason.NOT_CHECKED: "the transcript has not been checked yet",
    Doubt.COMPANY_NOT_NAMED: "the transcript may be of another company's call",
    Doubt.NO_CLOSING_WORDS: "the transcript may be cut off",
}
WHY = {
    HoldReason.FOLLOW_UP_CALL: "it calls itself a post-earnings or follow-up call",
    HoldReason.OTHER_QUARTER: "it names another fiscal quarter at its start",
    HoldReason.STORED_ELSEWHERE: "the same text is stored for another quarter or company",
    HoldReason.NO_PREPARED_REMARKS: f"it has under {MIN_REMARKS:,} characters before the questions",
    HoldReason.TOO_SHORT: f"it has under {MIN_CHARACTERS:,} characters",
    HoldReason.NO_QUESTIONS: f"it has under {MIN_QUESTIONS:,} characters of questions and answers",
    HoldReason.NOT_CHECKED: "only `uv run signals-update` checks it",
    Doubt.COMPANY_NOT_NAMED: "it never names the company or its ticker",
    Doubt.NO_CLOSING_WORDS: "it has no closing words at its end",
}


def in_words(reason: HoldReason | Doubt) -> str:
    return f"{WHAT[reason]}, as {WHY[reason]}"


@dataclass(frozen=True)
class StoredText:
    """A transcript with what it is stored as."""

    # Equal for the versions of one call's transcript.
    item: Hashable
    ticker: str
    company: str
    fiscal_quarter: FiscalQuarter
    turns: Sequence[Turn]
    # The Company's own words for the quarter.
    release_text: str | None = None


@dataclass(frozen=True)
class Verdict:
    held: HoldReason | None
    # What speaks against one that is not held, but not clearly enough.
    doubt: HoldReason | Doubt | None = None


def judge(texts: Sequence[StoredText], stored: Sequence[StoredText]) -> list[Verdict]:
    """The verdict on each of `texts`, compared with those `stored` for other calls now."""
    # One held by its own words says nothing against the call it was taken from.
    others = [(other, _sequences(other)) for other in stored if _by_itself(other).held is None]
    verdicts = []
    for text in texts:
        verdict = _by_itself(text)
        if verdict.held is None and _is_stored_elsewhere(text, others):
            verdict = Verdict(HoldReason.STORED_ELSEWHERE)
        verdicts.append(verdict)
    return verdicts


def _by_itself(text: StoredText) -> Verdict:
    turns = text.turns
    if any(_calls_itself_follow_up(turn.text) for turn in turns[:OPENING_TURNS]):
        return Verdict(HoldReason.FOLLOW_UP_CALL)
    contradicts = _names_another_quarter(text)
    # A Company may count its years in another way than the label, and says so in its release too.
    if contradicts and _release_names_the_label(text):
        return Verdict(HoldReason.OTHER_QUARTER)
    if (incomplete := _incomplete(turns)) is not None:
        return Verdict(incomplete)
    return Verdict(None, HoldReason.OTHER_QUARTER if contradicts else _doubt(text))


def _doubt(text: StoredText) -> Doubt | None:
    # The first word is enough here: "Boltworks" for "Boltworks Advanced Machines".
    short_name = re.split(r"[\s,]", text.company.strip())[0]
    if not _names_company(text, text) and not _contains_word(_words(text), short_name):
        return Doubt.COMPANY_NOT_NAMED
    return None if _closes(text.turns) else Doubt.NO_CLOSING_WORDS


# --- What the text is of -------------------------------------------------------------------------

# "post-earnings analyst call", but neither "one follow-up during the call" nor "a follow-up
# question".
_KIND = r"""
    (?: \b(?: post[-\s]?earnings | follow[-\s]?(?:up|on) )
        (?: \s+(?!(?:questions?|during|on|in|per|for|at|of|this|the|and|or)\b)[\w-]+ ){0,4}?
        \s+(?: call(?:[-\s]?back)? | conference | webcast )
      | \bcall[-\s]?back )\b
"""
# Not of a call that only announces one: "welcome to our call; a follow-up call will be held at 5".
_ANNOUNCES = r"\b(?:call|conference|webcast|will|that|which|before|after|ahead|host\w*|hold\w*)\b"
_WELCOME = re.compile(
    rf"""
    \b(?: welcome\b,?(?:\s+[\w,]+){{0,4}}?\s+to | this\s+is | thank(?:s|\s+you)[ ]for\s+joining
        | operator\s+for )\b
    (?: (?!{_ANNOUNCES}) (?: \b(?:Inc|Corp|Co|Ltd)\. | [^.?!] | \.(?=\S) ) )*?
    {_KIND}
    """,
    re.IGNORECASE | re.VERBOSE,
)
# The sentence is nothing but a title.
_TITLE = re.compile(
    rf"(?:^|[.?!]\s+)(?:(?!{_ANNOUNCES}|\b(?:an?|our|we|you|join)\b)[\w'’,&-]+\s+){{0,6}}"
    rf"{_KIND}\s*(?:[.!]|$)",
    re.IGNORECASE | re.VERBOSE,
)


def _calls_itself_follow_up(words: str) -> bool:
    return _WELCOME.search(words) is not None or _TITLE.search(words) is not None


_NUMBERS = {"first": 1, "second": 2, "third": 3, "fourth": 4}
_NUMBERS |= {"1st": 1, "2nd": 2, "3rd": 3, "4th": 4}
_QUARTER = re.compile(
    rf"""
    (?: \b(?P<before>20\d\d)\s+(?:fiscal\s+)? )?
    \b(?: (?P<word>{"|".join(_NUMBERS)})[-\s]+(?:fiscal[-\s]+)?quarter\b
        | (?: Q\s?(?P<after_q>[1-4]) | (?P<before_q>[1-4])Q )(?= \b | FY | \d\d ) )
    (?: ['’]s )?
    # "third quarter and full year 2026", "Q3 of fiscal 2026", "Q3 FY26".
    (?: ,?[-\s]+
        (?: of | the | and | its | our | full | year | full-year | fiscal | calendar | FY )\b )*
    (?: ,?\s*(?P<year>20\d\d)\b | \s*(?: FY\s? | ['’] | (?<=[1-4]Q) )(?P<short>\d\d)\b )?
    """,
    re.IGNORECASE | re.VERBOSE,
)


_ABOUT_THE_CALL = re.compile(r"\b(?:earnings|results|call|conference|webcast)\b", re.IGNORECASE)


def _quarters_named(words: str) -> list[tuple[int, int | None]]:
    """Each fiscal quarter in the order it is named, with its year where one stands beside it."""
    named = []
    for found in _QUARTER.finditer(words):
        word, digit = found["word"], found["after_q"] or found["before_q"]
        year, short = found["year"] or found["before"], found["short"]
        named.append(
            (
                _NUMBERS[word.lower()] if word else int(digit),
                int(year) if year else 2000 + int(short) if short else None,
            )
        )
    return named


def _label(text: StoredText) -> tuple[int, int]:
    year, number = text.fiscal_quarter.split("Q")
    return int(number), int(year)


def _names_another_quarter(text: StoredText) -> bool:
    """Whether the opening says that the call is about another quarter. It can name others too, such
    as the next one, for which the outlook is given: the first one named is that of the call."""
    sentences = [
        sentence
        for turn in text.turns[:NAMING_TURNS]
        for sentence in re.split(r"(?<=[.?!])\s+", turn.text)
    ]
    named = [(name, sentence) for sentence in sentences for name in _quarters_named(sentence)]
    if not named:
        return False
    label = _label(text)
    (first, _), sentence = named[0]
    if first != label[0]:
        return _ABOUT_THE_CALL.search(sentence) is not None or all(
            number != label[0] for (number, _), _ in named
        )
    dated = [name for name, _ in named if name[1] is not None]
    return bool(dated) and dated[0][0] == label[0] and label not in dated


def _release_names_the_label(text: StoredText) -> bool:
    dated = (name for name in _quarters_named(text.release_text or "") if name[1] is not None)
    return next(dated, None) == _label(text)


# --- Whether it is all there ---------------------------------------------------------------------

_ANALYST = re.compile(r"\banalyst\b", re.IGNORECASE)
_INVESTOR_RELATIONS = re.compile(r"\binvestor relations\b|\bIR\b", re.IGNORECASE)


def _incomplete(turns: Sequence[Turn]) -> HoldReason | None:
    if _length(turns) < MIN_CHARACTERS:
        return HoldReason.TOO_SHORT
    start = _start_of_questions(turns)
    if start is None:
        return HoldReason.NO_PREPARED_REMARKS
    return HoldReason.NO_QUESTIONS if _length(turns[start:]) < MIN_QUESTIONS else None


def _start_of_questions(turns: Sequence[Turn]) -> int | None:
    """The turn at which the questions begin, the number of turns when nobody asks any; None without
    prepared remarks before them. Titles can be wrong or missing, so none decides by itself."""
    # One with another title elsewhere may be management with a wrong title.
    analysts = {turn.speaker for turn in turns} - {
        turn.speaker for turn in turns if not _is_analyst(turn.title)
    }
    first = next((i for i, turn in enumerate(turns) if turn.speaker in analysts), None)
    if first is not None and _length(turns[:first]) >= MIN_REMARKS:
        return first
    # The analyst only introduces the call, or nobody is called one: then somebody speaks at length
    # before another one asks.
    speech = next((i for i, turn in enumerate(turns) if len(turn.text) >= MIN_REMARKS), None)
    asked = next(
        (i for i, turn in enumerate(turns) if turn.speaker in analysts and "?" in turn.text), None
    )
    if speech is None or (asked is not None and asked < speech):
        return None
    after = (
        i
        for i, turn in enumerate(turns)
        if i > speech and turn.speaker != turns[speech].speaker and "?" in turn.text
    )
    return next(after, len(turns))


# The last three turns are at most the closing remarks, the operator's words and an answer.
CLOSING_TURNS = 3
CLOSING_CHARACTERS = 1_500
_CLOSING = re.compile(
    r"""
    \bconclud\w+ | \bthat\s+ends\b | \bend\s+of\s+(?:the|our|today)\b | \badjourn\w*
    | \bdisconnect\w* | \bhang\s+up\b | \bgood[-\s]?bye\b | \bbye\b
    | \bthank(?:s|\s+you)(?:\s+\w+){0,4}?\s+for\s+(?:\w+\s+){0,3}?
        (?:join|participat|attend|time|interest|support|listen|be)\w*
    | \bhave\s+a\s+(?:\w+\s+){0,2}(?:day|evening|afternoon|morning|night|weekend|rest)\b
    """,
    re.IGNORECASE | re.VERBOSE,
)


def _closes(turns: Sequence[Turn]) -> bool:
    end = " ".join(turn.text for turn in turns[-CLOSING_TURNS:])[-CLOSING_CHARACTERS:]
    return _CLOSING.search(end) is not None


def _is_analyst(title: str) -> bool:
    return bool(_ANALYST.search(title)) and not _INVESTOR_RELATIONS.search(title)


def _length(turns: Sequence[Turn]) -> int:
    return sum(len(turn.text) for turn in turns)


# --- Whether it is stored for another call -------------------------------------------------------


def _sequences(text: StoredText) -> set[int]:
    words = re.findall(r"\w+", " ".join(turn.text for turn in text.turns).lower())
    return {hash(tuple(words[i : i + SEQUENCE])) for i in range(len(words) - SEQUENCE + 1)}


def _is_stored_elsewhere(text: StoredText, others: Sequence[tuple[StoredText, set[int]]]) -> bool:
    """Whether another call has the same text or nearly so, and it is not clearly this one's.
    Without a sign of whose it is, both are held."""
    own = _sequences(text)
    return any(
        other.item != text.item
        and own
        and sequences
        and len(own & sequences) >= SAME_TEXT * min(len(own), len(sequences))
        and not (_names_company(text, text) and not _names_company(text, other))
        for other, sequences in others
    )


_LEGAL_FORM = re.compile(
    r"[\s,]+(?:Inc|Corp|Corporation|Co|Company|Ltd|Limited|PLC|N\.?V|S\.?A|Holdings?|Group)\b.*$",
    re.IGNORECASE,
)


def _names_company(text: StoredText, of: StoredText) -> bool:
    words = _words(text)
    if _LEGAL_FORM.sub("", of.company).lower() in words.lower():
        return True
    # A shorter ticker is also a letter or a word.
    return len(of.ticker) > 2 and re.search(rf"\b{re.escape(of.ticker)}\b", words) is not None


def _contains_word(words: str, word: str) -> bool:
    return re.search(rf"\b{re.escape(word)}\b", words, re.IGNORECASE) is not None


def _words(text: StoredText) -> str:
    return " ".join(turn.text for turn in text.turns)
