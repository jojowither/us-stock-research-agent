"""What the API says an unread call waits for."""

import os
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from signals_api_fixtures import READ_AT, ask_for, get

from earnings_signals import store
from earnings_signals.call_ingestion import UNREACHED


def state_of(ticker: str) -> str:
    group = "watch" if ticker == "OKLO" else "validation"
    calls = get(f"/signals/calls?group={group}").json()["calls"]
    return next(c["state"] for c in calls if c["ticker"] == ticker)


def test_an_unread_call_waits_for_the_transcripts_it_needs(announce):
    now = datetime.now(UTC)
    announce(
        "AMD",
        2,
        {"2026Q2": now - timedelta(days=95), "2026Q3": now - timedelta(days=2)},
    )
    assert state_of("AMD") == "not_asked_yet"
    ask_for(2, "2026Q3", found=False)
    assert state_of("AMD") == "waiting_for_transcript"
    ask_for(2, "2026Q3", found=True)
    assert state_of("AMD") == "waiting_for_previous_transcript"
    # The source has none, so nothing more will come.
    ask_for(2, "2026Q2", found=False)
    assert state_of("AMD") == "ready_to_read"


def test_a_call_waits_for_a_missing_announcement_only_between_stored_ones(announce):
    announce("AMD", 2, {"2026Q3": READ_AT})
    ask_for(2, "2026Q3", found=True)
    assert state_of("AMD") == "ready_to_read"

    # Now the one of 2026Q2 is missing in between, so storing it must have failed.
    announce("AMD", 2, {"2026Q1": datetime(2026, 5, 5, tzinfo=UTC)})
    assert state_of("AMD") == "waiting_for_previous_transcript"


def test_no_transcript_is_expected_after_two_empty_answers_a_month_after_the_announcement(
    announce,
):
    announced_at = READ_AT - timedelta(days=60)
    announce("AMD", 2, {"2026Q3": announced_at})
    month = announced_at + timedelta(days=30)
    ask_for(2, "2026Q3", found=False)

    # First asked for late: one answer settles nothing, nor does a failure after it.
    log("2026Q3", (month + timedelta(days=2), True))
    assert state_of("AMD") == "waiting_for_transcript"
    log("2026Q3", (month + timedelta(days=5), False))
    assert state_of("AMD") == "waiting_for_transcript"
    log("2026Q3", (month + timedelta(days=6), True))
    assert state_of("AMD") == "no_transcript_expected"


def test_answers_within_a_month_of_the_announcement_settle_nothing(announce):
    announced_at = READ_AT - timedelta(days=60)
    announce("AMD", 2, {"2026Q3": announced_at})
    month = announced_at + timedelta(days=30)
    ask_for(2, "2026Q3", found=False)

    log("2026Q3", (month - timedelta(days=3), True), (month - timedelta(seconds=1), True))
    assert state_of("AMD") == "waiting_for_transcript"
    log("2026Q3", (month, True))
    assert state_of("AMD") == "no_transcript_expected"


def test_a_transcript_found_late_is_not_given_up_on(announce):
    announce("AMD", 2, {"2026Q3": READ_AT - timedelta(days=60)})
    log("2026Q3", (READ_AT - timedelta(days=3), True), (READ_AT, True))
    ask_for(2, "2026Q3", found=True)

    assert state_of("AMD") == "ready_to_read"


def test_an_old_call_never_asked_for_is_still_asked_for(announce):
    announce("TXN", 4, {"2026Q3": datetime.now(UTC) - timedelta(days=45)})

    assert state_of("TXN") == "not_asked_yet"


def test_a_call_signals_read_leaves_out_is_not_ready(announce):
    # Announced before 2026-04-01 in New York, though not in UTC.
    announce("AMD", 2, {"2026Q1": datetime(2026, 4, 1, 1, tzinfo=UTC)})
    ask_for(2, "2026Q1", found=True)
    # Two quarters are fetched for the Watch Group, by announcement: here not the previous one.
    announce(
        "OKLO",
        5,
        {
            "2026Q2": datetime(2026, 8, 4, tzinfo=UTC),
            "2026Q1": datetime(2026, 8, 5, tzinfo=UTC),
            "2026Q3": datetime(2026, 11, 4, tzinfo=UTC),
        },
    )
    ask_for(5, "2026Q3", found=True)

    assert state_of("AMD") == "left_out"
    assert state_of("OKLO") == "left_out"


def requests_of(ticker: str) -> dict:
    calls = get("/signals/calls?group=validation").json()["calls"]
    return next(c["transcript_requests"] for c in calls if c["ticker"] == ticker)


def log(item: str, *asked: tuple[datetime, bool]) -> None:
    """AMD's requests for `item`: when, and whether the source answered."""
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        for at, answered in asked:
            store.log_request(conn, 2, item, at, answered=answered)


def test_a_call_never_asked_for_is_told_from_one_that_is_not_there(announce):
    announce("AMD", 2, {"2026Q3": datetime.now(UTC) - timedelta(days=2)})
    # Another item of the Company says nothing about this one.
    log("2026Q2", (READ_AT, True))

    assert state_of("AMD") == "not_asked_yet"
    assert requests_of("AMD") == {
        "answered": 0,
        "last_answered_at": None,
        "failed": 0,
        "last_failed_at": None,
    }


@pytest.mark.parametrize("item", ["2026Q3", f"2026Q3{UNREACHED}"])
def test_a_request_that_failed_was_made_all_the_same(announce, item):
    announce("AMD", 2, {"2026Q3": datetime.now(UTC) - timedelta(days=2)})
    log(item, (READ_AT, False))

    assert state_of("AMD") == "waiting_for_transcript"
    assert (requests_of("AMD")["answered"], requests_of("AMD")["failed"]) == (0, 1)
    assert datetime.fromisoformat(requests_of("AMD")["last_failed_at"]) == READ_AT


def test_requests_are_counted_with_the_last_answer_and_a_failure_after_it(announce):
    announce("AMD", 2, {"2026Q3": READ_AT - timedelta(days=9)})
    ask_for(2, "2026Q3", found=False)
    first, second, third = (READ_AT + timedelta(days=n) for n in range(3))
    log(f"2026Q3{UNREACHED}", (first, False))
    log("2026Q3", (first, True), (second, True))

    # Answered since the failure.
    asked = requests_of("AMD")
    assert (asked["answered"], asked["failed"], asked["last_failed_at"]) == (2, 1, None)
    assert datetime.fromisoformat(asked["last_answered_at"]) == second

    log(f"2026Q3{UNREACHED}", (third, False))
    asked = requests_of("AMD")
    assert (asked["answered"], asked["failed"]) == (2, 2)
    assert datetime.fromisoformat(asked["last_answered_at"]) == second
    assert datetime.fromisoformat(asked["last_failed_at"]) == third
