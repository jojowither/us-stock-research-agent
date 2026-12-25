"""Seam: which entry of the developer's log counts, given what is stored of the announcement. All
Companies, dates and numbers are made up."""

from datetime import UTC, date, datetime, timedelta

import pytest

from earnings_signals.calls import EASTERN
from earnings_signals.expectations import (
    Confidence,
    EntryStanding,
    NextOutlook,
    ResultsExpected,
    WrittenExpectation,
    judge,
)

ACCEPTED = datetime(2026, 11, 17, 21, 20, tzinfo=UTC)  # 16:20 in New York.
SECOND = timedelta(seconds=1)


def written(at: datetime) -> WrittenExpectation:
    return WrittenExpectation(
        results=ResultsExpected.ABOVE,
        next_outlook=NextOutlook.SAME,
        confidence=Confidence.LOW,
        written_at=at,
    )


def standings(times: list[datetime], *stored) -> list[EntryStanding]:
    """Of entries written at `times`, in the same order."""
    judged = {e.written_at: e.standing for e in judge([written(at) for at in times], *stored)}
    return [judged[at] for at in times]


def new_york(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=EASTERN)


def test_an_entry_counts_until_the_second_before_the_acceptance(announcement):
    before, at, after = ACCEPTED - SECOND, ACCEPTED, ACCEPTED + SECOND

    assert standings([before], announcement, None) == [EntryStanding.COUNTS]
    assert standings([at], announcement, None) == [EntryStanding.LATE]
    assert standings([after], announcement, None) == [EntryStanding.LATE]


def test_the_last_entry_before_the_announcement_counts(announcement):
    times = [ACCEPTED - 3 * SECOND, ACCEPTED - 2 * SECOND, ACCEPTED + SECOND]

    assert standings(times, announcement, None) == [
        EntryStanding.REPLACED,
        EntryStanding.COUNTS,
        EntryStanding.LATE,
    ]


def test_of_two_entries_at_the_same_moment_the_one_stored_later_counts(announcement):
    at = ACCEPTED - SECOND
    first, second = written(at), written(at).model_copy(update={"note": "Changed."})

    judged = judge([first, second], announcement, None)

    assert [(e.note, e.standing) for e in judged] == [
        ("Changed.", EntryStanding.COUNTS),
        ("", EntryStanding.REPLACED),
    ]


def test_without_anything_stored_of_the_announcement_the_last_entry_counts():
    assert standings([ACCEPTED, ACCEPTED + SECOND], None, None) == [
        EntryStanding.REPLACED,
        EntryStanding.COUNTS,
    ]


@pytest.mark.parametrize(
    ("report_time", "reported_on", "last_that_counts"),
    [
        # Only the day is known, or that it was before the open: the whole day is too late.
        (None, 17, new_york(17, 0) - SECOND),
        ("pre-market", 17, new_york(17, 0) - SECOND),
        # Not before the close, but how long after it is not known.
        ("post-market", 17, new_york(17, 16) - SECOND),
        # The SEC accepted the release a day after the results were out.
        ("post-market", 16, new_york(16, 16) - SECOND),
        # A source whose clock runs ahead does not make the release later.
        (None, 18, ACCEPTED - SECOND),
    ],
)
def test_the_day_the_source_gives_is_taken_strictly(
    announcement, eps_result, report_time, reported_on, last_that_counts
):
    result = eps_result.model_copy(
        update={"report_time": report_time, "reported_on": date(2026, 11, reported_on)}
    )

    for stored in ((announcement, result), (None, result)):
        if stored[0] is None and reported_on == 18:
            continue
        assert standings([last_that_counts], *stored) == [EntryStanding.COUNTS]
        assert standings([last_that_counts + SECOND], *stored) == [EntryStanding.LATE]


def test_a_quarter_dated_only_by_its_10q_does_not_show_that_an_entry_came_first(
    announcement, eps_result
):
    ten_q = announcement.model_copy(update={"release_text": " \n"})
    times = [ACCEPTED - SECOND, ACCEPTED]

    assert standings(times, ten_q, None) == [EntryStanding.NOT_KNOWN, EntryStanding.LATE]
    # The source's day settles it.
    assert standings([new_york(17, 15)], ten_q, eps_result) == [EntryStanding.COUNTS]
