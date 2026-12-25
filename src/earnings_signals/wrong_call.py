"""Whether a transcript is of another call than the Company's Earnings Call, such as the one that
analysts have with management some hours later (ADR 0008). Decided by its text alone: never by a
price, a score or the time.

The rule rests on ONE bad case, seen on 2026-12-26 among 43 stored transcripts. The margin is
thin: management said nothing before the first analyst there, and the next shortest call has only
about 4,200 characters. A real call held wrongly shows as such on the pages."""

import re
from collections.abc import Sequence
from enum import StrEnum

from earnings_signals.calls import Turn

# Raise it with every change to the rule: stored transcripts are then judged again.
RULE = 1
MIN_REMARKS = 3_000
# A call says what it is right at its start: the operator, then investor relations.
OPENING_TURNS = 3


class HoldReason(StrEnum):
    FOLLOW_UP_CALL = "follow_up_call"
    NO_PREPARED_REMARKS = "no_prepared_remarks"


IN_WORDS = {
    HoldReason.FOLLOW_UP_CALL: "it calls itself a post-earnings or follow-up call",
    HoldReason.NO_PREPARED_REMARKS: f"management says under {MIN_REMARKS:,} characters in it "
    "before the first analyst",
}

# "Welcome to Chipco's third quarter post-earnings analyst call", but not a call that only
# announces one: "welcome to our call; a follow-up call will be held at 5".
_CALLS_ITSELF = re.compile(
    r"""
    \b(?: welcome\b,?(?:\s+[\w,]+){0,4}?\s+to | this\s+is | thank(?:s|\s+you)[ ]for\s+joining )\b
    (?: (?!\b(?:call|conference|webcast|will|that|which|before|after|ahead|host\w*|hold\w*)\b)
        (?: \b(?:Inc|Corp|Co|Ltd)\. | [^.?!] | \.(?=\S) ) )*?
    \b(?: post[-\s]?earnings | follow[-\s]?up )
    (?: \s+[\w-]+ ){0,4}? \s+(?:call|conference|webcast)\b
    """,
    re.IGNORECASE | re.VERBOSE,
)
_ANALYST = re.compile(r"\banalyst\b", re.IGNORECASE)
_OPERATOR = re.compile(r"\boperator\b", re.IGNORECASE)
_INVESTOR_RELATIONS = re.compile(r"\binvestor relations\b|\bIR\b", re.IGNORECASE)
_OFFICER = re.compile(r"\b(?:chief|C[EFO]O)\b", re.IGNORECASE)


def why_held(turns: Sequence[Turn]) -> HoldReason | None:
    """Why the transcript is held, or None for one to use, and for one without turns.

    A speaker whose role is unclear counts as management, and without a clear analyst nothing is
    measured, so that a missing or wrong title holds nothing by itself."""
    # One with another title elsewhere may be management with a wrong title.
    analysts = {turn.speaker for turn in turns} - {
        turn.speaker for turn in turns if not _ANALYST.search(turn.title)
    }
    first = next((i for i, turn in enumerate(turns) if turn.speaker in analysts), None)
    before = turns if first is None else turns[:first]
    if any(_CALLS_ITSELF.search(turn.text) for turn in before[:OPENING_TURNS]):
        return HoldReason.FOLLOW_UP_CALL
    if first is None:
        return None
    remarks = sum(len(turn.text) for turn in before if _is_management(turn.title))
    return HoldReason.NO_PREPARED_REMARKS if remarks < MIN_REMARKS else None


def _is_management(title: str) -> bool:
    """Not the operator, nor investor relations, who only introduce the call. An officer who also
    looks after investor relations is."""
    if _INVESTOR_RELATIONS.search(title):
        return _OFFICER.search(title) is not None
    return not _OPERATOR.search(title)
