"""How far each announced Earnings Call is on its way to a Call Reading."""

from collections.abc import Container, Mapping, Sequence
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from earnings_signals.call_ingestion import QUARTERS, UNREACHED, calls_asked_for, is_given_up
from earnings_signals.calls import Announcement, FiscalQuarter, eastern_date, previous_quarter
from earnings_signals.groups import Group, counts_from
from earnings_signals.held_transcript import HoldReason
from earnings_signals.store import RequestHistory


class CallState(StrEnum):
    READ = "read"
    # Read, but the stored reading is not in this version's format.
    OLDER_FORMAT = "older_format"
    READY = "ready_to_read"
    WAITS_FOR_PREVIOUS = "waiting_for_previous_transcript"
    # No request for its transcript was made yet; it waits for its place among the day's requests.
    NOT_ASKED = "not_asked_yet"
    # Asked for, and not there or not answered.
    WAITS_FOR_TRANSCRIPT = "waiting_for_transcript"
    NO_TRANSCRIPT_EXPECTED = "no_transcript_expected"
    # What the source sent is a Held Transcript, and it is asked again.
    HELD_TRANSCRIPT = "held_transcript"
    # It kept sending one, and is not asked again.
    HELD_FOR_GOOD = "held_for_good"
    # Its transcript is stored without a verdict, which the next run gives it.
    NOT_CHECKED = "transcript_not_checked"
    # Read, but with a Held Transcript as the previous call: read again.
    HELD_PREVIOUS_TRANSCRIPT = "held_previous_transcript"
    # No daily run asks for its transcript or reads it; `signals-read` reads it only when its
    # quarter is named and its transcript is there.
    LEFT_OUT = "left_out"


class TranscriptRequests(BaseModel):
    """What asking the source for one call's transcript has led to."""

    answered: int = Field(
        description="How often the source answered. While the call has no transcript, each of "
        'them was "it has none" or a Held Transcript.'
    )
    last_answered_at: datetime | None
    failed: int = Field(description="Requests without a usable answer, which say nothing.")
    last_failed_at: datetime | None = Field(
        description="Null also when the source has answered since."
    )


def transcript_requests(
    history: Mapping[str, RequestHistory], quarter: FiscalQuarter
) -> TranscriptRequests:
    """`history` is what `store.request_history` finds for the Company."""
    asked = [past for name in (quarter, quarter + UNREACHED) if (past := history.get(name))]
    answered_at = max((p.last_answered for p in asked if p.last_answered), default=None)
    # An item's own last request can be its answer; one that did not reach the source never is.
    failed_at = max((p.last_asked for p in asked if p.failures_since), default=None)
    if failed_at and answered_at and failed_at <= answered_at:
        failed_at = None
    return TranscriptRequests(
        answered=sum(past.answers for past in asked),
        last_answered_at=answered_at,
        failed=sum(past.failures for past in asked),
        last_failed_at=failed_at,
    )


def unread_state(
    call: Announcement,
    announcements: Sequence[Announcement],
    transcripts: Mapping[FiscalQuarter, tuple[bool, datetime]],
    history: Mapping[str, RequestHistory],
    group: Group,
    *,
    held: HoldReason | None,
) -> CallState:
    """What a call without a Call Reading waits for, by the rules of calls Ingestion and
    `signals-read`. `announcements` are all of the Company's, the oldest first,
    `transcripts` what `store.transcript_checks` finds, and `history` what
    `store.request_history` does. `held`: what `store.held_transcripts` says of the call."""
    asked = transcripts.get(call.fiscal_quarter)
    has_transcript = asked is not None and asked[0]
    if (
        not has_transcript
        # The next run gives the verdict whatever the call is.
        and held is not HoldReason.NOT_CHECKED
        and call not in calls_asked_for(announcements, group)
    ):
        return CallState.LEFT_OUT
    if asked is None:
        requests = transcript_requests(history, call.fiscal_quarter)
        return CallState.WAITS_FOR_TRANSCRIPT if requests.failed else CallState.NOT_ASKED
    found, _ = asked
    if not found:
        if held is HoldReason.NOT_CHECKED:
            return CallState.NOT_CHECKED
        over = is_given_up(call, history.get(call.fiscal_quarter))
        if held:
            return CallState.HELD_FOR_GOOD if over else CallState.HELD_TRANSCRIPT
        return CallState.NO_TRANSCRIPT_EXPECTED if over else CallState.WAITS_FOR_TRANSCRIPT
    if eastern_date(call.announced_at) < counts_from(call.ticker):
        return CallState.LEFT_OUT
    announced = [a.fiscal_quarter for a in announcements]
    return state_by_previous(call.fiscal_quarter, announced, transcripts, group)


def state_by_previous(
    quarter: FiscalQuarter,
    announced: Sequence[FiscalQuarter],
    asked: Container[FiscalQuarter],
    group: Group | None,
) -> CallState:
    """Whether a call with a transcript is ready, waits for its previous call, since what is new
    is judged once with everything there, or never gets it, as that one is older than what calls
    Ingestion fetches. `asked` holds the quarters whose transcript was asked for."""
    previous = previous_quarter(quarter)
    if previous in asked:
        return CallState.READY
    if previous not in announced:
        # Missing between stored ones: storing it must have failed, and the next run tries again.
        gap = any(other < previous for other in announced)
        return CallState.WAITS_FOR_PREVIOUS if gap else CallState.READY
    fetched = [] if group is None else announced[-QUARTERS[group] :]
    return CallState.WAITS_FOR_PREVIOUS if previous in fetched else CallState.LEFT_OUT
