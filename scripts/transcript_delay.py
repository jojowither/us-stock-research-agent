"""How long the source takes to have a transcript, from what is already stored. It asks no source,
and the database refuses it every write.

    uv run python scripts/transcript_delay.py --since 2027-01-01
"""

import argparse
import math
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from statistics import median

import psycopg

from earnings_signals import store
from earnings_signals.call_ingestion import UNREACHED
from earnings_signals.calls import EASTERN, FiscalQuarter, StoredCall, eastern_date
from earnings_signals.groups import Group, group_of
from earnings_signals.reading import Clock
from earnings_signals.reading_log import ChosenReading
from earnings_signals.readings import (
    can_be_validated,
    chosen_call_readings,
    from_database,
    require_verdicts,
    stored_calls,
)
from earnings_signals.signals import CallReading
from earnings_signals.trading_calendar import counting_deadline, entry_day, in_time_deadline
from earnings_signals.update import announced_calls, waits_for
from earnings_signals.validation import NOT_COUNTED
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
  comes later. The announcement's time is the one stored now. Where it was corrected to a later one,
  a transcript found before it counts as found before both deadlines.
- An announcement that was never found is not in this report at all.
- Found before a deadline means seen by a look before it. The source had at least that many: it may
  have had others between two looks.
- The median leaves out the calls not found yet, so it can look faster than the source is.
- Whether a transcript is usable is the verdict stored now. One that was held at first and released
  later counts as found when it was fetched.
- The reading is the one the page counts, as of now. One from before the log of readings
  (2026-12-25) is before no deadline, as nothing kept its time from being changed.
- Read in time does not mean measured: the validation also leaves out a call that was read without
  its previous call, for one, so such a call is in the share here but not in the stopping rule."""


@dataclass(frozen=True)
class Delay:
    """One call: what the looks for its transcript found, and the reading of it that counts."""

    ticker: str
    fiscal_quarter: FiscalQuarter
    group: Group
    announced_at: datetime
    # The last look without a usable transcript, before the find if there is one.
    missing_at: datetime | None
    found_at: datetime | None
    # Requests without an answer. They are no looks.
    has_failures: bool
    # The reading that counts or, when none does, the one that says why.
    chosen: ChosenReading[CallReading] | None
    # Whether its counting deadline is still ahead.
    is_open: bool
    # What it waits for, when it has no reading at all.
    waits_for: str | None

    def __str__(self) -> str:
        return f"{self.ticker} {self.fiscal_quarter}"

    @property
    def upper_bound(self) -> timedelta | None:
        """None also for a find from before the announcement, whose time was then corrected or is
        wrong: the delay is not known."""
        if self.found_at is None or self.found_at < self.announced_at:
            return None
        return self.found_at - self.announced_at

    @property
    def found_in_time(self) -> bool:
        return self.found_at is not None and self.found_at < in_time_deadline(self.announced_at)

    @property
    def found_before_counting_deadline(self) -> bool:
        return self.found_at is not None and self.found_at < counting_deadline(self.announced_at)

    @property
    def read_in_time(self) -> bool:
        return self._is_read_by(entry_day(self.announced_at))

    @property
    def read_before_counting_deadline(self) -> bool:
        return self._is_read_by(eastern_date(counting_deadline(self.announced_at)))

    def _is_read_by(self, close_of: date) -> bool:
        return (
            self.chosen is not None
            and self.chosen.counts
            and self.chosen.in_time(self.announced_at, close_of)
        )

    @property
    def why_not_read(self) -> str:
        """Why no reading that counts was made before the counting deadline."""
        if self.chosen is None:
            return self.waits_for or ""
        if not self.chosen.counts:
            standing = self.chosen.standing
            return NOT_COUNTED.get(standing, f"its reading does not count ({standing})")
        if self.chosen.logged.migrated:
            return "read before there was a log that keeps the time"
        if self.chosen.read_at < self.announced_at:
            return "read before the announcement as it is stored now"
        return f"read too late, {_clock(self.chosen.read_at)}"


def main(argv: list[str] | None = None, *, clock: Clock = lambda: datetime.now(UTC)) -> int:
    parser = argparse.ArgumentParser(
        prog=COMMAND,
        description="Print the Transcript Delay of each call of the Validation Group and the Watch "
        "Group: how long after its announcement the source had a usable transcript, as an interval "
        "of hours, and whether the call was read before its deadlines. A call counts for the "
        "Stopping Rule only when it is read before its counting deadline, the close at which its "
        "five Trading Days end; the share of the Validation Group's calls read by then is shown. "
        "It only reads the database. The Companies added to the Validation Group count from their "
        "calls of 2027 on.",
    )
    parser.add_argument(
        "--since",
        type=date.fromisoformat,
        default=DEFAULT_SINCE,
        metavar="YYYY-MM-DD",
        help="only calls announced on or after this day in New York (default: %(default)s)",
    )
    parser.add_argument(
        "--until",
        type=date.fromisoformat,
        default=date.max,
        metavar="YYYY-MM-DD",
        help="only calls announced on or before this day in New York (default: no last day)",
    )
    args = parser.parse_args(argv)
    try:
        delays, without_release = from_database(
            lambda conn: find_delays(conn, args.since, args.until, clock()),
            "list the calls",
            read_only=True,
        )
        lines = [
            *_table(delays),
            "",
            *_summary(delays),
            "",
            *_completeness([one for one in delays if one.group is Group.VALIDATION]),
            "",
            _left_out(without_release),
            "",
            LIMITS,
        ]
    except Failure as error:
        print(f"{COMMAND}: {error}", file=sys.stderr)
        return 2 if error.setup else 1
    until = "" if args.until == date.max else f" until {args.until}"
    print(f"Calls announced from {args.since}{until}: {len(delays)}\n")
    print("\n".join(lines))
    return 0


def find_delays(
    conn: psycopg.Connection, since: date, until: date, now: datetime
) -> tuple[list[Delay], list[StoredCall]]:
    """The calls announced on these days, the first announced first, and those left out because
    they have no release. Raises Failure."""
    require_verdicts(conn)
    asked, chosen = _find_looks(conn), chosen_call_readings(conn)
    with_release = {
        (call.ticker, call.fiscal_quarter)
        for call, _ in announced_calls(conn, datetime.combine(since, time(), EASTERN))
    }
    delays, without_release = [], []
    for call in stored_calls(conn, None):
        group, key = group_of(call.ticker), (call.ticker, call.fiscal_quarter)
        announced_at = call.announced_at
        if (
            group is None
            or announced_at is None
            or not since <= eastern_date(announced_at) <= until
            or not can_be_validated(call)
        ):
            continue
        if key not in with_release:
            without_release.append(call)
            continue
        found_at, looks, failures = asked.get(key, (None, [], []))
        looks = [at for at in looks if at > announced_at]
        if found_at is not None:
            # The last of these is the find itself, whose own time can be the earlier one.
            looks = [at for at in looks if at <= found_at][:-1]
        delays.append(
            Delay(
                call.ticker,
                call.fiscal_quarter,
                group,
                announced_at,
                max(looks, default=None),
                found_at,
                any(at > announced_at for at in failures),
                chosen.get(key),
                now < counting_deadline(announced_at),
                None if key in chosen else waits_for(conn, call),
            )
        )
    return sorted(delays, key=lambda one: (one.announced_at, one.ticker)), without_release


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
        "Found before In Time deadline",
        "Found before counting deadline",
        "Reading that counts",
        "Read In Time",
        "Read before counting deadline",
    ]
    rows = [
        [
            str(one),
            one.group,
            _clock(one.announced_at),
            _clock(one.missing_at),
            _clock(one.found_at),
            _interval(one),
            "-" if one.found_at is None else _yes(one.found_in_time),
            "-" if one.found_at is None else _yes(one.found_before_counting_deadline),
            *_reading(one),
        ]
        for one in delays
    ]
    return _aligned([head, *rows])


def _reading(delay: Delay) -> list[str]:
    """The reading that counts, or why there is none, and whether it was before each deadline."""
    if delay.chosen is not None and delay.chosen.counts:
        return [
            _clock(delay.chosen.read_at),
            _yes(delay.read_in_time),
            _yes(delay.read_before_counting_deadline),
        ]
    why = "none" if delay.chosen is None else delay.why_not_read
    return [why, "-", "still open" if delay.is_open else "-"]


def _summary(delays: Sequence[Delay]) -> list[str]:
    groups = [
        [one for one in delays if one.group is Group.VALIDATION],
        [one for one in delays if one.group is Group.WATCH],
        delays,
    ]
    counted: list[tuple[str, Callable[[Delay], bool]]] = [
        ("Calls", lambda one: True),
        (
            "Found on the first look",
            lambda one: one.upper_bound is not None and one.missing_at is None,
        ),
        ("Found later", lambda one: one.upper_bound is not None and one.missing_at is not None),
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
            lambda one: one.found_at is not None and one.upper_bound is None,
        ),
        ("Found before the In Time deadline", lambda one: one.found_in_time),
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


def _completeness(delays: Sequence[Delay]) -> list[str]:
    """How many of the found calls were read before the counting deadline, and why the others were
    not."""
    closed = [one for one in delays if not one.is_open]
    found = [one for one in closed if one.found_before_counting_deadline]
    missed = [one for one in found if not one.read_before_counting_deadline]
    read = len(found) - len(missed)
    # Rounded down, so that a share just below a target never looks like it.
    share = f"{1000 * read // len(found) / 10}%" if found else "-"
    return [
        "Validation Group, by the counting deadline",
        *_aligned(
            [
                ["Still open, so not counted below", str(len(delays) - len(closed))],
                ["Not found before it", str(len(closed) - len(found))],
                ["Found before it", str(len(found))],
                ["Of these, read before it", str(read)],
                ["Share", share],
            ]
        ),
        *(["Found before it, but not read before it:"] if missed else []),
        *(f"{one}: {one.why_not_read}" for one in missed),
    ]


def _left_out(calls: Sequence[StoredCall]) -> str:
    parts = []
    for group in Group:
        names = [f"{c.ticker} {c.fiscal_quarter}" for c in calls if group_of(c.ticker) is group]
        named = f" ({', '.join(names)})" if names else ""
        parts.append(f"{group.capitalize()} Group {len(names)}{named}")
    return f"Left out, without a release and dated by a 10-Q or 10-K alone: {'; '.join(parts)}"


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
