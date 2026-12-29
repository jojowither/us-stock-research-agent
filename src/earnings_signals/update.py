"""signals-update: the daily backup, then one run of the three steps that turn a new Earnings
Release into a Call Reading and a Release Reading: store the announcements, fetch transcripts and
EPS results, read the calls that are ready, their releases, and the newest release of each Company
expected to announce soon."""

import argparse
import asyncio
import math
import sys
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import httpx
import psycopg
from pydantic import ValidationError

from earnings_signals import call_ingestion, eps_pairs, store
from earnings_signals.announcement_ingestion import ingest_announcements
from earnings_signals.call_ingestion import (
    UNREACHED,
    count_argument,
    print_result,
)
from earnings_signals.call_turn import ingest_calls_in_turn
from earnings_signals.calls import StoredCall, previous_quarter
from earnings_signals.estimates import EXPECTED_DAYS_AHEAD
from earnings_signals.freshness import clocks, describe, find_freshness
from earnings_signals.groups import Group, companies, group_of
from earnings_signals.held_transcript import in_words
from earnings_signals.reading import (
    Clock,
    Sleep,
    TracedReadingSettings,
    incomplete_calls,
    read_stored_calls,
)
from earnings_signals.reading_log import Standing
from earnings_signals.readings import (
    chosen_call_readings,
    find_announcements,
    find_release,
    stored_calls,
)
from earnings_signals.settings import CallIngestSettings
from earnings_signals.source_changes import WAIT_FOR_WRITERS, changes_to_list
from earnings_signals.trading_calendar import entry_day, in_time_deadline, is_new_call
from stock_agent import answering, backup, db
from stock_agent.error_text import first_line
from stock_agent.ingestion import SEC_REQUEST_GAP
from stock_agent.passing import Failure
from stock_agent.settings import SecSettings, explain

COMMAND = "signals-update"
DEFAULT_READINGS = 15
# How old a call can be for its late transcript to have a line of its own.
LATE_FOR = timedelta(days=60)


class UpdateSettings(SecSettings, CallIngestSettings, TracedReadingSettings):
    """What the three steps need together, so that all of it is checked before any of them."""


def main(
    argv: list[str] | None = None,
    *,
    sec_transport: httpx.BaseTransport | None = None,
    sec_gap: float = SEC_REQUEST_GAP,
    calls_transport: httpx.BaseTransport | None = None,
    calls_gap: float = call_ingestion.REQUEST_GAP,
    sleep: Sleep = asyncio.sleep,
    clock: Clock = lambda: datetime.now(UTC),
) -> int:
    """Run every step. Tests replace the outside services and the clock."""
    parser = argparse.ArgumentParser(
        prog=COMMAND,
        description="Back up the database when the newest backup is more than 20 hours old, store "
        "new earnings announcements, fetch missing transcripts and EPS results, and read the calls "
        "that are ready, the one with the first deadline first, and their releases. A call has a "
        "deadline while it can still be read in time or, in the validation group, while it would "
        "still count for the stopping rule. The "
        "newest release of a Company expected to announce within "
        f"{EXPECTED_DAYS_AHEAD} days is read even when its call is not: it holds the outlook for "
        "the coming quarter. So is the release one quarter before it, whose outlook its results "
        "are compared with. Last comes the release one quarter before each call the validation can "
        "measure, whose outlook the baseline compares its EPS with. "
        "Prices have a command of their own, stock-ingest-prices.",
    )
    parser.add_argument(
        "--limit",
        type=count_argument,
        default=DEFAULT_READINGS,
        metavar="N",
        help="read at most N calls, each with its release, which costs money. A release read "
        "alone counts as one too; the output says how many the limit leaves for a later run. "
        "Up to a third of N is kept for the releases of Companies "
        "expected soon, the first ones first; only calls with a deadline ahead go "
        "before them (default: %(default)s)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="say what each step would do with what is stored; asks no source and no model",
    )
    args = parser.parse_args(argv)
    dry_run: bool = args.dry_run
    started = clock()

    try:
        settings = UpdateSettings()
        # Reads the service account's key file, if that is how the model is reached.
        answering.google_provider(settings)
    except ValidationError as error:
        for problem in error.errors():
            _complain(COMMAND, explain(problem))
        return 2
    except ValueError as error:
        _complain(COMMAND, error)
        return 2
    backed_up, is_ready = prepare(settings, started, dry_run=dry_run, command=COMMAND)
    if not is_ready:
        return backed_up
    done = run_steps(
        settings,
        started,
        limit=args.limit,
        dry_run=dry_run,
        command=COMMAND,
        sec_transport=sec_transport,
        sec_gap=sec_gap,
        calls_transport=calls_transport,
        calls_gap=calls_gap,
        sleep=sleep,
        clock=clock,
    )
    # 2, a setup problem, wins over 1, a failed run.
    return max(backed_up, done)


def prepare(
    settings: UpdateSettings, started: datetime, *, dry_run: bool, command: str
) -> tuple[int, bool]:
    """Make the daily backup and the tables. Returns the exit code so far, and whether the steps can
    run: a dry run needs what a first run makes."""
    try:
        with db.connect(settings.database_url) as conn:
            # Before the schema: a change to it is work a backup protects from too.
            backed_up = backup.back_up_if_due(started, dry_run=dry_run, command=command)
            if not dry_run:
                store.apply_schema(conn)
                if store.changes_listed_until(conn) is None:
                    # The first run lists what changes during it.
                    until = store.history_end(conn, wait=WAIT_FOR_WRITERS)
                    store.save_listed_changes(conn, until)
            elif not store.is_ready(conn):
                print("Nothing is stored yet: a run would start with the announcements.")
                return backed_up, False
            elif not store.are_transcripts_checked(conn):
                print(
                    "The stored transcripts have yet to be checked for ones to hold, which a run "
                    "does first; only then is it known what it would ask for and read."
                )
                return backed_up, False
    except db.DatabaseUnreachable as error:
        _complain(command, error)
        return 2, False
    except psycopg.Error as error:
        _complain(command, f"the database refused the schema ({first_line(error)})")
        return 2, False
    return backed_up, True


def run_steps(
    settings: UpdateSettings,
    started: datetime,
    *,
    limit: int,
    dry_run: bool,
    command: str,
    sec_transport: httpx.BaseTransport | None,
    sec_gap: float,
    calls_transport: httpx.BaseTransport | None,
    calls_gap: float,
    sleep: Sleep,
    clock: Clock,
) -> int:
    """Store the announcements, fetch transcripts, read what is ready and list the calls that were
    New Calls at `started`, each step whatever became of the one before. Returns the exit code."""
    alone = (
        nullcontext(True) if dry_run else db.only_one(settings.database_url, "readings", wait=False)
    )
    try:
        with alone as is_alone:
            if not is_alone:
                # Both would pay for a reading of the same calls.
                _complain(command, "another run is reading calls now; run again when it is done")
                return 1
            if dry_run:
                count = sum(len(companies(group)) for group in Group)
                print(f"Would ask the SEC for new announcements of {count} Companies.")
                announced = 0
            else:
                announced = ingest_announcements(
                    [],
                    settings,
                    command=command,
                    transport=sec_transport,
                    request_gap=sec_gap,
                    clock=clock,
                )
            fetched = print_result(
                lambda: ingest_calls_in_turn(
                    transport=calls_transport,
                    request_gap=calls_gap,
                    now=clock(),
                    settings=settings,
                    dry_run=dry_run,
                ),
                command,
            )
            read = read_stored_calls(
                settings,
                limit=limit,
                dry_run=dry_run,
                estimate_first=True,
                with_releases=True,
                command=command,
                sleep=sleep,
                clock=clock,
            )
            listed = _print_new_calls(settings, started, clock(), dry_run=dry_run, command=command)
            return max(announced, fetched, read, listed)
    except db.DatabaseUnreachable as error:
        _complain(command, error)
        return 2


def _print_new_calls(
    settings: UpdateSettings, started: datetime, now: datetime, *, dry_run: bool, command: str
) -> int:
    """How old the stored data is now, which EPS pairs are not on one basis, what the sources
    changed since the run before, a line for
    each transcript this run found after its deadline and one for each New Call, the first deadline
    first. Returns the exit code."""
    try:
        with db.connect(settings.database_url) as conn:
            fresh = describe(find_freshness(conn, now))
            pairs = eps_pairs.describe_recent(conn, now)
            changed, listed_until = changes_to_list(conn, will_save=not dry_run)
            late = _found_late(conn, started)
            lines = _new_calls(conn, started, now)
            if listed_until is not None:
                store.save_listed_changes(conn, listed_until)
    except (db.DatabaseUnreachable, Failure) as error:
        _complain(command, error)
        return 1
    except psycopg.Error as error:
        _complain(command, f"the database could not list the new calls ({first_line(error)})")
        return 1
    lines = lines or ["No new calls: none that was announced can still be read in time."]
    print("\n".join([*fresh, *pairs, *changed, *late, *lines]))
    return 0


def announced_calls(
    conn: psycopg.Connection, since: datetime | None = None
) -> list[tuple[StoredCall, datetime]]:
    """The groups' calls, or those announced `since`, and when that was. Without a quarter that has
    no release: it is dated by its 10-Q or 10-K, which can come weeks after the news. Raises
    Failure."""
    return [
        (call, call.announced_at)
        for call in stored_calls(conn, None)
        if call.announced_at is not None
        and (since is None or call.announced_at >= since)
        and group_of(call.ticker) is not None
        and find_release(conn, call.ticker, call.fiscal_quarter) is not None
    ]


def _was_new(announced_at: datetime, started: datetime) -> bool:
    """Whether a call was a New Call during the run, also one announced since it started."""
    return is_new_call(announced_at, max(announced_at, started))


def _found_late(conn: psycopg.Connection, started: datetime) -> list[str]:
    """The transcripts this run found of calls that were no longer New Calls, however old the call:
    without them the source would look faster than it is. Those of calls long past are only
    counted, as a Company's first backfill finds many. Raises Failure."""
    lines, long_past = [], 0
    for call, announced_at in announced_calls(conn):
        if not call.has_transcript or _was_new(announced_at, started):
            continue
        _, found_at = store.transcript_checks(conn, call.ticker)[call.fiscal_quarter]
        if found_at < started:
            continue
        if found_at - announced_at > LATE_FOR:
            long_past += 1
            continue
        found = _found(announced_at, found_at)
        lines.append(f"{call.ticker} {call.fiscal_quarter}: {found}, after its deadline")
    if long_past:
        transcripts = "1 transcript" if long_past == 1 else f"{long_past} transcripts"
        lines.append(f"{transcripts} found of calls announced over {LATE_FOR.days} days ago")
    return lines


def _new_calls(conn: psycopg.Connection, started: datetime, now: datetime) -> list[str]:
    """Raises Failure."""
    new = []
    for call, announced_at in announced_calls(conn):
        if _was_new(announced_at, started):
            deadline = in_time_deadline(announced_at)
            line = _describe(conn, call, announced_at, deadline, now)
            new.append((deadline, call.ticker, line))
    return [line for _, _, line in sorted(new)]


def _describe(
    conn: psycopg.Connection,
    call: StoredCall,
    announced_at: datetime,
    deadline: datetime,
    now: datetime,
) -> str:
    chosen = chosen_call_readings(conn, [call.ticker]).get((call.ticker, call.fiscal_quarter))
    check = store.transcript_checks(conn, call.ticker).get(call.fiscal_quarter)
    until = "in time until" if now < deadline else "too late since"
    if chosen is not None and chosen.standing is Standing.MISSED_A_TEXT:
        state = (
            f"read without a text that is stored now, so it is read again; {until} "
            f"{clocks(deadline)}"
        )
    elif chosen is not None and chosen.standing is Standing.HELD_PREVIOUS_TRANSCRIPT:
        state = (
            "read with a held transcript as the previous call, so it is read again; "
            f"{until} {clocks(deadline)}"
        )
    elif (
        chosen is not None and not chosen.counts and chosen.standing is not Standing.HELD_TRANSCRIPT
    ):
        state = (
            f"its reading does not count ({chosen.standing.replace('_', ' ')}); "
            f"`signals-read --redo` reads it again, {until} {clocks(deadline)}"
        )
    elif chosen is not None and chosen.counts:
        in_time = chosen.in_time(announced_at, entry_day(announced_at))
        state = "read in time" if in_time else "read, but not in time"
        if chosen.reading is not None and not chosen.reading.had_previous_call:
            state += ", without the previous call"
    else:
        state = f"{_waits_for(conn, call)}; {until} {clocks(deadline)}"
    found = ""
    if check is not None and call.has_transcript:
        found = f"; {_found(announced_at, check[1])}"
        doubt = store.doubted_transcripts(conn, [call.ticker]).get(
            (call.ticker, call.fiscal_quarter)
        )
        if doubt is not None:
            found += f"; used, but look at the transcript: {in_words(doubt)}"
    return f"{call.ticker} {call.fiscal_quarter}: {state}{found}"


def _found(announced_at: datetime, found_at: datetime) -> str:
    # Never less than an hour: "within" must stay true.
    hours = max(1, math.ceil((found_at - announced_at) / timedelta(hours=1)))
    return f"transcript found within {hours} {'hour' if hours == 1 else 'hours'}"


def _waits_for(conn: psycopg.Connection, call: StoredCall) -> str:
    if not call.has_transcript:
        held = store.held_transcripts(conn, [call.ticker]).get((call.ticker, call.fiscal_quarter))
        if held is not None:
            return f"held: {in_words(held)}; the source is asked again"
        return f"waits for its transcript, {_last_request(conn, call)}"
    if any(incomplete_calls(conn, [call])):
        previous = previous_quarter(call.fiscal_quarter)
        announced = {a.fiscal_quarter for a in find_announcements(conn, call.ticker)}
        what = "transcript" if previous in announced else "announcement"
        return f"waits for the {previous} {what}"
    return "ready to read"


def _last_request(conn: psycopg.Connection, call: StoredCall) -> str:
    """What the last request for the call's missing transcript led to."""
    history = store.request_history(conn, call.ticker)
    asked = history.get(call.fiscal_quarter)
    unreached = history.get(call.fiscal_quarter + UNREACHED)
    if unreached is not None and (asked is None or unreached.last_asked > asked.last_asked):
        return "the last request failed"
    if asked is None:
        return "not asked for yet"
    return "the last request failed" if asked.failures_since else "not there yet"


def _complain(command: str, problem: object) -> None:
    print(f"{command}: {problem}", file=sys.stderr)
