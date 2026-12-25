"""Which of the readings of one call, or of one Earnings Release, counts. Every reading ever made
stays stored, so this rule alone decides it, for the page, the validation and the commands."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

from earnings_signals.held_transcript import HoldReason
from earnings_signals.release_reading import ReleaseReading
from earnings_signals.returns import is_in_time
from earnings_signals.signals import CallReading


class Standing(StrEnum):
    COUNTS = "counts"
    # Why it does not:
    OLDER_FORMAT = "older_format"
    OTHER_MODEL = "other_model"
    OTHER_INSTRUCTIONS = "other_instructions"
    RELEASE_REPLACED = "release_replaced"
    # Made without the previous call or the release, which is stored by now.
    MISSED_A_TEXT = "missed_a_text"
    # Made from a Held Transcript; see held_transcript.py.
    HELD_TRANSCRIPT = "held_transcript"
    # Made with one as the previous call.
    HELD_PREVIOUS_TRANSCRIPT = "held_previous_transcript"


# Such a reading is never shown: its score rests on a text that is not what it was taken for.
RESTS_ON_A_HELD_ONE = frozenset({Standing.HELD_TRANSCRIPT, Standing.HELD_PREVIOUS_TRANSCRIPT})
# The reading says nothing against the call's own texts, so the call is read again unasked.
READ_AGAIN = RESTS_ON_A_HELD_ONE | {Standing.MISSED_A_TEXT}


@dataclass(frozen=True)
class TranscriptVersions:
    """The transcripts stored of one call one after the other, the oldest first: since when, and
    why it is held, if it is."""

    versions: Sequence[tuple[datetime, HoldReason | None]] = ()

    def held_at(self, moment: datetime) -> HoldReason | None:
        """Why the one a reading made then used is held. The first known one is taken for those
        before it, whose texts were not kept."""
        if not self.versions:
            return None
        there = [held for since, held in self.versions if since <= moment]
        return there[-1] if there else self.versions[0][1]


NONE_STORED = TranscriptVersions()


@dataclass(frozen=True)
class LoggedReading[Reading: (CallReading, ReleaseReading)]:
    """One row of a log."""

    # None for one in an older format.
    reading: Reading | None
    read_at: datetime
    # Made by a version that kept only one reading of each call.
    migrated: bool = False
    # The instructions of an earlier reading it is known to have overwritten then.
    overwrote_instructions: str | None = None


@dataclass(frozen=True)
class ChosenReading[Reading: (CallReading, ReleaseReading)]:
    """The reading that counts or, when none does, the one to show until there is one."""

    logged: LoggedReading[Reading]
    standing: Standing
    # Readings stored of the same call or release, this one included.
    made: int
    # Why the transcript it rests on is held; see RESTS_ON_A_HELD_ONE.
    held: HoldReason | None = None

    @property
    def reading(self) -> Reading | None:
        return self.logged.reading

    @property
    def read_at(self) -> datetime:
        return self.logged.read_at

    @property
    def counts(self) -> bool:
        return self.standing is Standing.COUNTS

    def in_time(self, announced_at: datetime, entry: date) -> bool:
        return was_in_time(
            self.read_at, announced_at=announced_at, entry=entry, migrated=self.logged.migrated
        )


def was_in_time(read_at: datetime, *, announced_at: datetime, entry: date, migrated: bool) -> bool:
    """Whether a reading was In Time. One taken over from the tables before the logs never is:
    nothing there kept its time from being changed."""
    return not migrated and is_in_time(read_at, announced_at, entry)


def choose_reading[Reading: (CallReading, ReleaseReading)](
    readings: Sequence[LoggedReading[Reading]],
    *,
    model: str,
    instructions: str,
    release_accession: str | None,
    previous_call_stored: bool = False,
    transcripts: TranscriptVersions = NONE_STORED,
    previous_transcripts: TranscriptVersions = NONE_STORED,
) -> ChosenReading[Reading] | None:
    """The earliest reading made by `model` under `instructions`, unless its release was replaced
    or a text it was made without is stored now. `release_accession` names the release stored now,
    None when there is none with a text; `previous_call_stored` is about a transcript with turns
    that is not held. `transcripts` are those of the call itself, `previous_transcripts` those of
    the call before it: a reading that used a held one does not count. None without any reading.

    No deadline is needed: the earliest reading made before it, or else the earliest made after
    it, is the earliest of all. A later one takes its place only when the texts stored of the call
    changed or one of them is held, never because of what either reading says. One made with the
    previous call goes before those made without it, which can count again when that call's
    good transcript is replaced by a held one or by none."""

    def standing(logged: LoggedReading[Reading]) -> Standing:
        reading = logged.reading
        if transcripts.held_at(logged.read_at):
            return Standing.HELD_TRANSCRIPT
        if (
            isinstance(reading, CallReading)
            and reading.had_previous_call
            and previous_transcripts.held_at(logged.read_at)
        ):
            return Standing.HELD_PREVIOUS_TRANSCRIPT
        if reading is None:
            return Standing.OLDER_FORMAT
        if reading.model != model:
            return Standing.OTHER_MODEL
        if reading.instructions_hash != instructions:
            return Standing.OTHER_INSTRUCTIONS
        if not _is_of_release(reading, release_accession):
            return Standing.RELEASE_REPLACED
        if isinstance(reading, CallReading) and (
            (not reading.had_release and release_accession is not None)
            or (not reading.had_previous_call and previous_call_stored)
        ):
            return Standing.MISSED_A_TEXT
        return Standing.COUNTS

    def worth_showing(logged: LoggedReading[Reading]) -> tuple[bool, bool, bool, bool, datetime]:
        reading = logged.reading
        of_the_call = standing(logged) is not Standing.HELD_TRANSCRIPT
        read_again = standing(logged) in READ_AGAIN
        of_stored = reading is not None and _is_of_release(reading, release_accession)
        return of_the_call, read_again, reading is not None, of_stored, logged.read_at

    if not readings:
        return None
    counting = [logged for logged in readings if standing(logged) is Standing.COUNTS]
    if counting:
        complete = [
            logged
            for logged in counting
            if previous_transcripts.versions
            and isinstance(logged.reading, CallReading)
            and logged.reading.had_previous_call
        ]
        chosen = min(complete or counting, key=lambda logged: logged.read_at)
    else:
        chosen = max(readings, key=worth_showing)
    found = standing(chosen)
    held = {
        Standing.HELD_TRANSCRIPT: transcripts,
        Standing.HELD_PREVIOUS_TRANSCRIPT: previous_transcripts,
    }.get(found, NONE_STORED)
    return ChosenReading(chosen, found, len(readings), held.held_at(chosen.read_at))


def _is_of_release(reading: CallReading | ReleaseReading, accession: str | None) -> bool:
    """Also true of a call read without a release: one that came later replaced nothing."""
    if isinstance(reading, CallReading) and not reading.had_release:
        return True
    return reading.release_accession == accession
