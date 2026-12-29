"""What the API says an unread call waits for."""

import os
from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest
from signals_api_fixtures import READ_AT, ask_for, get
from signals_fixtures import OTHER_CALL, as_before_the_logs, call

from earnings_signals import store
from earnings_signals.call_ingestion import UNREACHED
from earnings_signals.listed_calls import find_readings, listed_calls
from earnings_signals.signals import SignalKind
from earnings_signals.trading_cost import POSITION_USD


def state_of(ticker: str) -> str:
    group = "watch" if ticker == "OKLO" else "validation"
    calls = get(f"/signals/calls?group={group}").json()["calls"]
    return next(c["state"] for c in calls if c["ticker"] == ticker)


def states_of(ticker: str) -> dict[str, str]:
    """Of every announced call, as the Expectations show an older one."""
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        found = find_readings(conn, [ticker])
        return {
            call.fiscal_quarter: call.state
            for call in listed_calls(conn, found, found.rows, POSITION_USD)
        }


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


def test_an_added_companys_call_before_2027_waits_for_its_transcript_alone(announce):
    announce("MTSI", 6, {"2026Q3": datetime(2026, 11, 4, 21, tzinfo=UTC)})
    assert state_of("MTSI") == "not_asked_yet"

    ask_for(6, "2026Q3", found=True)
    assert state_of("MTSI") == "left_out"


def test_a_call_that_ingestion_never_asks_for_is_left_out(announce):
    # Of an added Company's calls before 2027 only the newest is asked for.
    announce(
        "MTSI",
        6,
        {
            "2026Q2": datetime(2026, 8, 4, 21, tzinfo=UTC),
            "2026Q3": datetime(2026, 11, 4, 21, tzinfo=UTC),
        },
    )
    # Of the Watch Group only the newest two.
    announce(
        "OKLO",
        5,
        {f"2026Q{n}": datetime(2026, 3 * n + 2, 5, tzinfo=UTC) for n in (1, 2, 3)},
    )

    assert states_of("MTSI") == {"2026Q3": "not_asked_yet", "2026Q2": "left_out"}
    assert states_of("OKLO") == {
        "2026Q3": "not_asked_yet",
        "2026Q2": "not_asked_yet",
        "2026Q1": "left_out",
    }

    ask_for(6, "2026Q2", found=False)
    assert states_of("MTSI")["2026Q2"] == "left_out"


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


HOLD = {
    "fiscal_quarter": "2026Q3",
    "reason": "follow_up_call",
    "what": "the source sent another call's transcript",
    "why": "it calls itself a post-earnings or follow-up call",
}


def save_text(quarter: str, words: str, at: datetime) -> None:
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_transcript(conn, 2, call(quarter, words, ticker="AMD"), at)


def calls_in(quarters: str) -> list[dict]:
    return get(f"/signals/calls?group=validation&quarters={quarters}").json()["calls"]


def test_a_held_call_says_so_until_the_source_is_given_up_on(announce):
    announced_at = READ_AT - timedelta(days=60)
    announce("AMD", 2, {"2026Q3": announced_at})
    save_text("2026Q3", OTHER_CALL, READ_AT)

    log("2026Q3", (READ_AT, True))
    assert state_of("AMD") == "held_transcript"
    log("2026Q3", (READ_AT + timedelta(days=3), True))
    assert state_of("AMD") == "held_for_good"
    assert [each["hold"] for each in calls_in("newest")] == [HOLD]


def test_a_call_read_from_a_held_transcript_shows_no_score_and_is_none_for_its_neighbours(save):
    save("AMD", 2, "2026Q2", date(2026, 8, 4), SignalKind.CUSTOMER_DELAY)
    save("AMD", 2, "2026Q4", date(2026, 11, 30))
    save("AMD", 2, "2026Q1", None)
    for quarter in ("2026Q1", "2026Q2"):
        save_text(quarter, OTHER_CALL, READ_AT - timedelta(days=9))

    listing = get("/signals/calls?group=validation&quarters=read").json()
    # The one without an announcement has nothing left to show.
    assert [(each["fiscal_quarter"], each["state"]) for each in listing["calls"]] == [
        ("2026Q4", "read"),
        ("2026Q2", "held_transcript"),
    ]
    held = listing["calls"][1]
    empty = ("caution_score", "flagged", "signals", "read_at", "model", "record", "in_time")
    assert [held[name] for name in empty] == [None] * len(empty)
    hold = {**HOLD, "fiscal_quarter": "2026Q2"}
    assert held["hold"] == hold
    assert [(each["ticker"], each["hold"]) for each in listing["held"]] == [("AMD", hold)]
    assert calls_in("flagged") == []
    assert [each["fiscal_quarter"] for each in get("/signals/calls/AMD").json()] == ["2026Q4"]

    shape = get("/signals/calls/AMD/2026Q2/shape")
    assert (shape.status_code, shape.json()["detail"]) == (
        404,
        "the transcript of AMD's 2026Q2 call is held: the source sent another call's transcript, "
        "as it calls itself a post-earnings or follow-up call",
    )


def test_a_call_read_with_a_held_previous_transcript_shows_no_score_but_the_reason(save):
    save("AMD", 2, "2026Q4", date(2026, 11, 30), SignalKind.GUIDANCE_CUT)
    save("AMD", 2, "2026Q3", date(2026, 8, 30))
    save_text("2026Q4", "Hello.", READ_AT - timedelta(days=9))
    save_text("2026Q3", OTHER_CALL, READ_AT - timedelta(days=9))

    [newest] = calls_in("newest")
    assert (newest["state"], newest["caution_score"]) == ("held_previous_transcript", None)
    assert newest["hold"] == HOLD
    assert calls_in("flagged") == []
    assert [each["state"] for each in calls_in("read")] == [
        "held_previous_transcript",
        "held_transcript",
    ]
    assert get("/signals/calls/AMD").json() == []
    progress = get("/signals/calls?group=validation").json()["industries"]
    assert sum(industry["unread"] for industry in progress) == sum(
        industry["companies"] for industry in progress
    )

    # The right one came since, and the call is still to be read again.
    save_text("2026Q3", "Welcome.", READ_AT + timedelta(days=1))
    [newest] = calls_in("newest")
    assert (newest["state"], newest["hold"]) == ("held_previous_transcript", HOLD)


def test_a_transcript_without_a_verdict_names_the_command_that_checks_it(announce):
    announce("AMD", 2, {"2026Q3": READ_AT})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute(
            "INSERT INTO earnings.transcripts (cik, fiscal_quarter, turns, fetched_at)"
            """ VALUES (2, '2026Q3', '[{"speaker": "", "title": "", "text": "Hi."}]', now())"""
        )

    [newest] = calls_in("newest")
    assert (newest["state"], newest["hold"]["reason"]) == ("transcript_not_checked", "not_checked")
    assert newest["hold"]["why"] == "only `uv run signals-update` checks it"


def test_before_the_first_verdict_every_page_names_the_command_and_shows_no_score(save):
    save("AMD", 2, "2026Q3", date(2026, 11, 4))
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        as_before_the_logs(conn)

    for path in ("calls?group=validation", "calls/AMD", "calls/AMD/2026Q3/shape", "coming"):
        response = get(f"/signals/{path}")
        assert response.status_code == 503
        assert response.json()["detail"] == (
            "the stored transcripts have not been checked yet, so no score can be trusted; run "
            "`uv run signals-update`"
        )


def test_a_score_from_a_good_version_stays_when_a_held_one_replaces_it(save):
    save("AMD", 2, "2026Q4", date(2026, 11, 30), SignalKind.GUIDANCE_CUT)
    save_text("2026Q4", OTHER_CALL, READ_AT - timedelta(days=9))
    save_text("2026Q4", "Hello.", READ_AT - timedelta(days=8))
    save_text("2026Q4", OTHER_CALL, READ_AT + timedelta(days=1))

    listing = get("/signals/calls?group=validation&quarters=read").json()
    [listed] = listing["calls"]
    assert (listed["state"], listed["hold"], listed["caution_score"]) == ("read", None, 3)
    assert listing["held"] == []
    assert [each["caution_score"] for each in get("/signals/calls/AMD").json()] == [3]
