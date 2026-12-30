"""How long the source takes to have a transcript, from what is already stored. It asks no source,
and the database refuses it every write.

    uv run python scripts/transcript_delay.py --since 2027-01-01
"""

import argparse
import math
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from statistics import median

import psycopg

from earnings_signals import store
from earnings_signals.call_ingestion import UNREACHED
from earnings_signals.calls import EASTERN, FiscalQuarter, eastern_date
from earnings_signals.groups import Group, group_of
from earnings_signals.reading_log import NONE_STORED, LoggedReading, was_in_time
from earnings_signals.readings import can_be_validated, from_database, require_verdicts
from earnings_signals.signals import CallReading
from earnings_signals.trading_calendar import counting_deadline, entry_day, in_time_deadline
from earnings_signals.update import announced_calls
from stock_agent.passing import Failure

COMMAND = "transcript_delay"
DEFAULT_SINCE = date(2027, 1, 1)
AN_HOUR = timedelta(hours=1)
LIMITS = """\
A look is a request that the source answered, made after the announcement. Times are US Eastern.
What limits these figures:
- A look is stored with the start of its run, so it can really have been some minutes later. An
  upper bound, and a find just before a deadline, can be off by that much.
- The announcement is the moment the SEC accepted the release, not the end of the call, which
  comes later. The announcement's time is the one stored now.
- Whether a transcript is usable is the verdict stored now. One that was held at first and released
  later counts as found when it was fetched.
- A reading from before the log of readings (2026-12-25) is never In Time or before the counting
  deadline, as nothing kept its time from being changed."""


@dataclass(frozen=True)
class Delay:
    """One call: what the looks for its transcript found, and when it was first read."""

    ticker: str
    fiscal_quarter: FiscalQuarter
    group: Group
    announced_at: datetime
    # The last look without a usable transcript, before the find if there is one.
    missing_at: datetime | None
    found_at: datetime | None
    # Requests without an answer. They are no looks.
    has_failures: bool
    first_read_at: datetime | None
    read_in_time: bool
    read_before_counting_deadline: bool

    @property
    def is_measured(self) -> bool:
        """False also for a find from before the announcement, whose time was then corrected or is
        wrong: the delay is not known."""
        return self.found_at is not None and self.found_at >= self.announced_at

    @property
    def upper_bound(self) -> timedelta | None:
        if self.found_at is None or not self.is_measured:
            return None
        return self.found_at - self.announced_at

    @property
    def could_be_in_time(self) -> bool:
        return (
            self.found_at is not None
            and self.is_measured
            and self.found_at < in_time_deadline(self.announced_at)
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=COMMAND,
        description="Print the Transcript Delay of each call of the Validation Group and the Watch "
        "Group: how long after its announcement the source had a usable transcript, as an interval "
        "of hours, and whether the call was read before its deadlines. It only reads the database. "
        "The Companies added to the Validation Group count from their calls of 2027 on.",
    )
    parser.add_argument(
        "--since",
        type=date.fromisoformat,
        default=DEFAULT_SINCE,
        metavar="YYYY-MM-DD",
        help="only calls announced on or after this day in New York (default: %(default)s)",
    )
    since: date = parser.parse_args(argv).since
    try:
        delays = from_database(
            lambda conn: find_delays(conn, since), "list the calls", read_only=True
        )
        lines = [*_table(delays), "", *_summary(delays), "", LIMITS]
    except Failure as error:
        print(f"{COMMAND}: {error}", file=sys.stderr)
        return 2 if error.setup else 1
    print(f"Calls announced since {since}: {len(delays)}\n")
    print("\n".join(lines))
    return 0


def find_delays(conn: psycopg.Connection, since: date) -> list[Delay]:
    """Those of the calls announced on or after `since`, the first announced first. Raises
    Failure."""
    require_verdicts(conn)
    asked = _find_looks(conn)
    log, versions = store.call_reading_log(conn), store.transcript_versions(conn)
    delays = []
    for call, announced_at in announced_calls(conn, datetime.combine(since, time(), EASTERN)):
        group, key = group_of(call.ticker), (call.ticker, call.fiscal_quarter)
        if group is None or not can_be_validated(call):
            continue
        found_at, looks, failures = asked.get(key, (None, [], []))
        looks = [at for at in looks if at > announced_at]
        if found_at is not None:
            # The last of these is the find itself, whose own time can be the earlier one.
            looks = [at for at in looks if at <= found_at][:-1]
        transcripts = versions.get(key, NONE_STORED)
        # One made from a Held Transcript is a reading of another text, not of this call.
        readings = [one for one in log.get(key, []) if not transcripts.held_at(one.read_at)]
        first = min(readings, key=lambda one: one.read_at, default=None)
        delays.append(
            Delay(
                call.ticker,
                call.fiscal_quarter,
                group,
                announced_at,
                max(looks, default=None),
                found_at,
                any(at > announced_at for at in failures),
                None if first is None else first.read_at,
                _is_read_by(first, announced_at, entry_day(announced_at)),
                _is_read_by(first, announced_at, eastern_date(counting_deadline(announced_at))),
            )
        )
    return sorted(delays, key=lambda one: (one.announced_at, one.ticker))


def _is_read_by(
    first: LoggedReading[CallReading] | None, announced_at: datetime, close_of: date
) -> bool:
    return first is not None and was_in_time(
        first.read_at, announced_at=announced_at, entry=close_of, migrated=first.migrated
    )


def _find_looks(
    conn: psycopg.Connection,
) -> dict[store.CallKey, tuple[datetime | None, list[datetime], list[datetime]]]:
    """For each announced quarter: when its first usable transcript was fetched, and all requests
    for it, those answered and those not. In one statement, so that a run that stores a find
    meanwhile is seen whole or not at all."""
    rows = conn.execute(
        """
        SELECT c.ticker, a.fiscal_quarter,
               (SELECT min(v.since) FROM earnings.transcript_versions v
                WHERE v.cik = a.cik AND v.fiscal_quarter = a.fiscal_quarter
                    AND v.turns <> '[]' AND v.held IS NULL),
               ARRAY(SELECT s.asked_at FROM earnings.source_requests s
                     WHERE s.cik = a.cik AND s.item = a.fiscal_quarter AND s.answered),
               ARRAY(SELECT s.asked_at FROM earnings.source_requests s
                     WHERE s.cik = a.cik AND NOT s.answered
                         AND s.item IN (a.fiscal_quarter, a.fiscal_quarter || %s))
        FROM earnings.announcements a JOIN companies c USING (cik)
        """,
        (UNREACHED,),
    ).fetchall()
    return {
        (ticker, quarter): (found_at, looks, failures)
        for ticker, quarter, found_at, looks, failures in rows
    }


def _interval(delay: Delay) -> str:
    """In whole hours, rounded outwards so that the interval stays true."""
    over = (
        None
        if delay.missing_at is None
        else f"over {(delay.missing_at - delay.announced_at) // AN_HOUR}"
    )
    if delay.upper_bound is not None:
        up_to = f"up to {_hours_up(delay.upper_bound)}"
        return up_to if over is None else f"{over}, {up_to}"
    if delay.found_at is not None:
        return "not known: found before the announcement"
    if over is not None:
        return over
    return "asked, never answered" if delay.has_failures else "never asked"


def _hours_up(delay: timedelta) -> int:
    return max(1, math.ceil(delay / AN_HOUR))


def _table(delays: Sequence[Delay]) -> list[str]:
    head = [
        "Call",
        "Group",
        "Announced",
        "Last look without",
        "First look with",
        "Delay in hours",
        "Found by In Time deadline",
        "First reading",
        "In Time",
        "Before counting deadline",
    ]
    rows = [
        [
            f"{one.ticker} {one.fiscal_quarter}",
            one.group,
            _clock(one.announced_at),
            _clock(one.missing_at),
            _clock(one.found_at),
            _interval(one),
            _yes(one.could_be_in_time) if one.is_measured else "-",
            _clock(one.first_read_at),
            "-" if one.first_read_at is None else _yes(one.read_in_time),
            "-" if one.first_read_at is None else _yes(one.read_before_counting_deadline),
        ]
        for one in delays
    ]
    return _aligned([head, *rows])


def _summary(delays: Sequence[Delay]) -> list[str]:
    groups = [
        [one for one in delays if one.group is Group.VALIDATION],
        [one for one in delays if one.group is Group.WATCH],
        delays,
    ]
    counted: list[tuple[str, Callable[[Delay], bool]]] = [
        ("Calls", lambda one: True),
        ("Found on the first look", lambda one: one.is_measured and one.missing_at is None),
        ("Found later", lambda one: one.is_measured and one.missing_at is not None),
        ("Not found yet", lambda one: one.found_at is None and one.missing_at is not None),
        (
            "Never asked",
            lambda one: one.found_at is None and one.missing_at is None and not one.has_failures,
        ),
        (
            "Asked, never answered",
            lambda one: one.found_at is None and one.missing_at is None and one.has_failures,
        ),
        (
            "Found before the announcement",
            lambda one: one.found_at is not None and not one.is_measured,
        ),
        ("Could have been In Time", lambda one: one.could_be_in_time),
        ("Read In Time", lambda one: one.read_in_time),
        ("Read before the counting deadline", lambda one: one.read_before_counting_deadline),
    ]
    rows = [[name, *(str(sum(map(is_one, group))) for group in groups)] for name, is_one in counted]
    return _aligned(
        [
            ["Summary", "Validation", "Watch", "Both"],
            *rows,
            ["Median of the upper bounds, in hours", *map(_median, groups)],
        ]
    )


def _median(delays: Sequence[Delay]) -> str:
    hours = [one.upper_bound / AN_HOUR for one in delays if one.upper_bound is not None]
    return f"up to {_hours_up(median(hours) * AN_HOUR)}" if hours else "-"


def _clock(moment: datetime | None) -> str:
    return "none" if moment is None else f"{moment.astimezone(EASTERN):%Y-%m-%d %H:%M}"


def _yes(value: bool) -> str:
    return "yes" if value else "no"


def _aligned(rows: Sequence[Sequence[str]]) -> list[str]:
    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    return [
        "  ".join(f"{cell:<{width}}" for cell, width in zip(row, widths, strict=True)).rstrip()
        for row in rows
    ]


if __name__ == "__main__":
    sys.exit(main())
