"""How far each announced Earnings Call is on its way to a Call Reading."""

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from enum import StrEnum

from earnings_signals.call_ingestion import QUARTERS, TRANSCRIPT_EXPECTED_DAYS
from earnings_signals.calls import Announcement, FiscalQuarter, eastern_date, previous_quarter
from earnings_signals.groups import Group
from earnings_signals.signals import VALIDATED_FROM


class CallState(StrEnum):
    READ = "read"
    # Read, but the stored reading is not in this version's format.
    OLDER_FORMAT = "older_format"
    READY = "ready_to_read"
    WAITS_FOR_PREVIOUS = "waiting_for_previous_transcript"
    WAITS_FOR_TRANSCRIPT = "waiting_for_transcript"
    NO_TRANSCRIPT_EXPECTED = "no_transcript_expected"
    # `signals-read` reads it only when its quarter is named.
    LEFT_OUT = "left_out"


def unread_state(
    call: Announcement,
    announced: Sequence[FiscalQuarter],
    transcripts: Mapping[FiscalQuarter, tuple[bool, datetime]],
    group: Group,
    now: datetime,
) -> CallState:
    """What a call without a Call Reading waits for, by the rules of calls Ingestion and
    `signals-read`. `announced` holds the Company's quarters in the order of their
    announcements, and `transcripts` what `store.transcript_checks` finds."""
    asked = transcripts.get(call.fiscal_quarter)
    if asked is None:
        # Ingestion asks once, however old the call is.
        return CallState.WAITS_FOR_TRANSCRIPT
    found, _ = asked
    if not found:
        over = now - call.announced_at >= timedelta(days=TRANSCRIPT_EXPECTED_DAYS)
        return CallState.NO_TRANSCRIPT_EXPECTED if over else CallState.WAITS_FOR_TRANSCRIPT
    if eastern_date(call.announced_at) < VALIDATED_FROM:
        return CallState.LEFT_OUT
    previous = previous_quarter(call.fiscal_quarter)
    if previous in transcripts or previous not in announced:
        return CallState.READY
    fetched = announced[-QUARTERS[group] :]
    return CallState.WAITS_FOR_PREVIOUS if previous in fetched else CallState.LEFT_OUT
