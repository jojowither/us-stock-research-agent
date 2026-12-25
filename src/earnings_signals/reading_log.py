"""Which of the readings of one call, or of one Earnings Release, counts. Every reading ever made
stays stored, so this rule alone decides it, for the page, the validation and the commands."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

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
) -> ChosenReading[Reading] | None:
    """The earliest reading made by `model` under `instructions`, unless its release was replaced
    or a text it was made without is stored now. `release_accession` names the release stored now,
    None when there is none with a text; `previous_call_stored` is about a transcript with turns.
    None without any reading.

    No deadline is needed: the earliest reading made before it, or else the earliest made after
    it, is the earliest of all. A later one takes its place only when the texts stored of the call
    changed, never because of what either reading says."""

    def standing(logged: LoggedReading[Reading]) -> Standing:
        reading = logged.reading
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

    def worth_showing(logged: LoggedReading[Reading]) -> tuple[bool, bool, bool, datetime]:
        reading = logged.reading
        only_missed_a_text = standing(logged) is Standing.MISSED_A_TEXT
        of_stored = reading is not None and _is_of_release(reading, release_accession)
        return only_missed_a_text, reading is not None, of_stored, logged.read_at

    if not readings:
        return None
    counting = [logged for logged in readings if standing(logged) is Standing.COUNTS]
    if counting:
        chosen = min(counting, key=lambda logged: logged.read_at)
    else:
        chosen = max(readings, key=worth_showing)
    return ChosenReading(chosen, standing(chosen), len(readings))


def _is_of_release(reading: CallReading | ReleaseReading, accession: str | None) -> bool:
    """Also true of a call read without a release: one that came later replaced nothing."""
    if isinstance(reading, CallReading) and not reading.had_release:
        return True
    return reading.release_accession == accession
