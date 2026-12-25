"""signals-update: one run of the three steps that turn a new Earnings Release into a Call Reading:
store the announcements, fetch transcripts and EPS results, read the calls that are ready."""

import argparse
import asyncio
import math
import sys
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import psycopg
from pydantic import ValidationError

from earnings_signals import call_ingestion, store
from earnings_signals.announcement_ingestion import ingest_announcements
from earnings_signals.call_ingestion import count_argument, ingest_calls, print_result
from earnings_signals.calls import EASTERN, StoredCall, previous_quarter
from earnings_signals.groups import Group, companies, group_of
from earnings_signals.reading import (
    Clock,
    Sleep,
    TracedReadingSettings,
    incomplete_calls,
    read_stored_calls,
)
from earnings_signals.readings import stored_calls
from earnings_signals.settings import CallIngestSettings
from earnings_signals.trading_calendar import in_time_deadline, is_new_call
from stock_agent import answering, db
from stock_agent.error_text import first_line
from stock_agent.ingestion import SEC_REQUEST_GAP
from stock_agent.passing import Failure
from stock_agent.settings import SecSettings, explain

COMMAND = "signals-update"
DEFAULT_READINGS = 15
# Where the developer who runs the command lives.
TAIWAN = ZoneInfo("Asia/Taipei")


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
        description="Store new earnings announcements, fetch missing transcripts and EPS results, "
        "and read the calls that are ready, the calls that can still be read in time first. "
        "Prices have a command of their own, stock-ingest-prices.",
    )
    parser.add_argument(
        "--limit",
        type=count_argument,
        default=DEFAULT_READINGS,
        metavar="N",
        help="read at most N calls, which costs money (default: %(default)s)",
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
            _complain(explain(problem))
        return 2
    except ValueError as error:
        _complain(error)
        return 2
    try:
        with db.connect(settings.database_url) as conn:
            if not dry_run:
                store.apply_schema(conn)
            elif not store.is_ready(conn):
                print("Nothing is stored yet: a run would start with the announcements.")
                return 0
    except db.DatabaseUnreachable as error:
        _complain(error)
        return 2
    except psycopg.Error as error:
        _complain(f"the database refused the schema ({first_line(error)})")
        return 2

    if dry_run:
        count = sum(len(companies(group)) for group in Group)
        print(f"Would ask the SEC for new announcements of {count} Companies.")
        announced = 0
    else:
        announced = ingest_announcements(
            [], settings, command=COMMAND, transport=sec_transport, request_gap=sec_gap
        )
    fetched = print_result(
        lambda: ingest_calls(
            transport=calls_transport,
            request_gap=calls_gap,
            now=clock(),
            settings=settings,
            dry_run=dry_run,
        ),
        COMMAND,
    )
    read = read_stored_calls(
        settings,
        limit=args.limit,
        dry_run=dry_run,
        estimate_first=True,
        command=COMMAND,
        sleep=sleep,
        clock=clock,
    )
    # 2, a setup problem, wins over 1, a failed run.
    return max(announced, fetched, read, _print_new_calls(settings, started, clock()))


def _print_new_calls(settings: UpdateSettings, started: datetime, now: datetime) -> int:
    """A line for each New Call, the first deadline first. Returns the exit code."""
    try:
        with db.connect(settings.database_url) as conn:
            lines = _new_calls(conn, started, now)
    except (db.DatabaseUnreachable, Failure) as error:
        _complain(error)
        return 1
    except psycopg.Error as error:
        _complain(f"the database could not list the new calls ({first_line(error)})")
        return 1
    print("\n".join(lines) or "No new calls: none that was announced can still be read in time.")
    return 0


def _new_calls(conn: psycopg.Connection, started: datetime, now: datetime) -> list[str]:
    """Raises Failure."""
    new = []
    for call in stored_calls(conn, None):
        announced_at = call.announced_at
        if announced_at is None or group_of(call.ticker) is None:
            continue
        # Also a call announced since the run started, or whose deadline passed meanwhile.
        if is_new_call(announced_at, max(announced_at, started)):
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
    read_at = store.reading_times(conn, call.ticker).get(call.fiscal_quarter)
    check = store.transcript_checks(conn, call.ticker).get(call.fiscal_quarter)
    if read_at is not None:
        state = "read in time" if announced_at <= read_at < deadline else "read, but not in time"
    else:
        until = "in time until" if now < deadline else "too late since"
        state = f"{_waits_for(conn, call, asked=check is not None)}; {until} {_clocks(deadline)}"
    found = ""
    if check is not None and call.has_transcript:
        # Never less than an hour: "within" must stay true.
        hours = max(1, math.ceil((check[1] - announced_at) / timedelta(hours=1)))
        found = f"; transcript found within {hours} {'hour' if hours == 1 else 'hours'}"
    return f"{call.ticker} {call.fiscal_quarter}: {state}{found}"


def _waits_for(conn: psycopg.Connection, call: StoredCall, *, asked: bool) -> str:
    if not call.has_transcript:
        return f"waits for its transcript, {'not there yet' if asked else 'not asked for yet'}"
    if any(incomplete_calls(conn, [call])):
        return f"waits for the {previous_quarter(call.fiscal_quarter)} transcript"
    return "ready to read"


def _clocks(moment: datetime) -> str:
    eastern, taiwan = moment.astimezone(EASTERN), moment.astimezone(TAIWAN)
    return f"{eastern:%Y-%m-%d %H:%M} US Eastern ({taiwan:%Y-%m-%d %H:%M} Taiwan)"


def _complain(problem: object) -> None:
    print(f"{COMMAND}: {problem}", file=sys.stderr)
