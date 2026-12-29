"""signals-ingest-calls: copy transcripts and EPS results from Alpha Vantage into Postgres, a
few requests a day: each run fetches the most useful missing items and stores each at once."""

import argparse
import json
import logging
import math
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import Enum, IntEnum, auto

import httpx
import psycopg
from pydantic import BaseModel, ValidationError

from earnings_signals import store
from earnings_signals.calls import (
    EASTERN,
    Announcement,
    EpsResult,
    FiscalQuarter,
    Transcript,
    Turn,
    eastern_date,
    matching_result,
    previous_quarter,
)
from earnings_signals.estimates import estimate_next
from earnings_signals.groups import Group, companies, counts_from, group_of
from earnings_signals.held_transcript import in_words
from earnings_signals.readings import require_verdicts
from earnings_signals.settings import CallIngestSettings
from earnings_signals.trading_calendar import (
    counting_deadline,
    in_time_deadline,
    is_counted_call,
    is_new_call,
)
from stock_agent import db
from stock_agent.db import Company
from stock_agent.error_text import first_line
from stock_agent.passing import Failure, database_passes, status_passes
from stock_agent.settings import explain

COMMAND = "signals-ingest-calls"
URL = "https://www.alphavantage.co/query"
TIMEOUT_SECONDS = 30.0
# The free plan allows one request a second. How many a day is a setting.
REQUEST_GAP = 1.2

# Airflow and a command that plan the same requests at once would spend the day's requests twice on
# the same calls, so one process at a time does it.
WORK = "transcripts"

QUARTERS = {Group.VALIDATION: 4, Group.WATCH: 2}
# A transcript can appear days after its call, and it is not coming once the source still had none
# a month later. One answer is not enough for that: a call may be asked for late.
TRANSCRIPT_RECHECK_DAYS = 3
# For a call whose reading helps only until a deadline.
NEW_CALL_RECHECK = timedelta(hours=3)
TRANSCRIPT_EXPECTED_DAYS = 30
EMPTY_ANSWERS_TO_GIVE_UP = 2
EPS_RECHECK_DAYS = 7
EPS_EXPECTED_DAYS = 60
# Days until an item is asked for again after its first, second, third and later failures.
BACK_OFF_DAYS = (1, 3, 7, 14)
# Two requests in a row without an answer mean the source is down, not that an item is bad.
UNREACHED_IN_A_ROW = 2
# Logged after the item's name when the source, not the item, was at fault: the request counts
# towards the day, but the item keeps its place and is not backed off from...
UNREACHED = " unreached"
# ...unless it happens this often, more than one bad day's run and its retries: then the item
# may be what breaks the source, and it must not stop every run at its start.
UNREACHED_SUSPECT = 5


class _DailyLimit(Exception):
    """Alpha Vantage answers no more requests today: a normal end of a run."""


class _RunStopped(Failure):
    """A failure every later request would share, so the run ends with it."""


@dataclass(frozen=True)
class _Item:
    """One request's worth of work: a quarter's transcript, or every EPS result."""

    company: Company
    # None: the Company's EPS results.
    quarter: FiscalQuarter | None
    # Whether a call needs it that has to be read before a deadline ahead.
    has_deadline: bool

    @property
    def name(self) -> str:
        """The name its requests are logged under."""
        return self.quarter or store.EPS_ITEM

    def __str__(self) -> str:
        what = "EPS results" if self.quarter is None else f"{self.quarter} transcript"
        return f"{self.company.ticker}: {what}"


@dataclass
class _Work:
    """What is missing."""

    # The most useful first.
    items: list[_Item] = field(default_factory=list)
    # The New Calls whose transcript may have to be asked for again later today, so older work
    # leaves a request for each.
    awaited: set[tuple[str, FiscalQuarter]] = field(default_factory=set)


@dataclass
class CallIngestion:
    """What one run did: a line to print, and the failures that did not stop it."""

    summary: str = ""
    # Companies of the groups left out for want of a stored announcement.
    unannounced: int = 0
    failures: list[Failure] = field(default_factory=list)


def main(
    argv: list[str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    request_gap: float = REQUEST_GAP,
    now: datetime | None = None,
) -> int:
    """Run one day's Ingestion. Tests replace the source and the clock."""
    parser = argparse.ArgumentParser(
        prog=COMMAND,
        description="Copy earnings call transcripts and EPS results from Alpha Vantage, for "
        "the quarters signals-ingest-announcements has stored.",
    )
    parser.add_argument(
        "tickers",
        nargs="*",
        metavar="TICKER",
        help="Companies to ingest (default: both groups)",
    )
    parser.add_argument(
        "--limit",
        type=count_argument,
        metavar="N",
        help="most requests to make today, earlier runs' included (default: "
        "ALPHA_VANTAGE_DAILY_REQUESTS, or 25, the free plan's daily limit)",
    )
    args = parser.parse_args(argv)
    return print_result(
        lambda: ingest_calls(
            args.tickers, limit=args.limit, transport=transport, request_gap=request_gap, now=now
        ),
        COMMAND,
    )


def print_result(ingest: Callable[[], CallIngestion], command: str) -> int:
    """Run `ingest` and print what it did, its failures under `command`'s name. Returns the exit
    code."""
    try:
        result = ingest()
    except Failure as error:
        print(f"{command}: {error}", file=sys.stderr)
        return 2 if error.setup else 1
    if result.summary:
        print(result.summary)
    for failure in result.failures:
        print(f"{command}: {failure}", file=sys.stderr)
    if any(failure.setup for failure in result.failures):
        return 2
    return 1 if result.failures else 0


def count_argument(text: str) -> int:
    """A command's --limit."""
    count = int(text)
    if count < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return count


def ingest_calls(
    tickers: list[str] | None = None,
    *,
    limit: int | None = None,
    transport: httpx.BaseTransport | None = None,
    request_gap: float = REQUEST_GAP,
    now: datetime | None = None,
    settings: CallIngestSettings | None = None,
    dry_run: bool = False,
) -> CallIngestion:
    """Fetch and store missing items, the most useful first, until `limit` requests were made
    today (US Eastern), earlier runs' included; without a limit, the setting's. It first waits for
    any other process that does the same. A dry run only sums up which items those are, and needs
    the tables to exist. Raises Failure when nothing could be tried; what fails later is in the
    result."""
    # httpx logs each request's URL, which holds the API key.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        settings = settings or CallIngestSettings()
    except ValidationError as error:
        problems = "; ".join(explain(problem) for problem in error.errors())
        raise Failure(problems, setup=True) from None
    try:
        # A dry run spends nothing, so it need not wait.
        with nullcontext() if dry_run else db.only_one(settings.database_url, WORK, wait=True):
            return _ingest(
                tickers or [],
                limit=limit,
                transport=transport,
                request_gap=request_gap,
                now=now or datetime.now(UTC),
                settings=settings,
                dry_run=dry_run,
            )
    except db.DatabaseUnreachable as error:
        raise Failure(str(error), passing=True, setup=True) from error


def _ingest(
    tickers: list[str],
    *,
    limit: int | None,
    transport: httpx.BaseTransport | None,
    request_gap: float,
    now: datetime,
    settings: CallIngestSettings,
    dry_run: bool,
) -> CallIngestion:
    daily = settings.alpha_vantage_daily_requests
    result = CallIngestion()
    with db.connect(settings.database_url) as conn:
        try:
            if not dry_run:
                store.apply_schema(conn)
        except psycopg.Error as error:
            raise Failure(
                f"the database refused the schema ({first_line(error)})",
                passing=database_passes(error),
                setup=True,
            ) from error
        try:
            # Each stored item is committed at once: a request spent is never repeated.
            conn.autocommit = True
            if dry_run:
                require_verdicts(conn)
            work = _plan(conn, tickers, now, result)
            allowance = max(0, (limit or daily) - requests_today(conn, now))
        except psycopg.Error as error:
            raise Failure(
                f"the database could not list the missing calls ({first_line(error)})",
                passing=database_passes(error),
            ) from error
        if dry_run:
            result.summary = "" if work is None else _planned(work, allowance)
            return result
        key = settings.alpha_vantage_key.get_secret_value().strip()
        with httpx.Client(transport=transport, timeout=TIMEOUT_SECONDS) as http:
            source = _AlphaVantage(http, key, request_gap)
            # Without any usable Company there is nothing to sum up, only the failures.
            if work is not None:
                result.summary = _work_through(
                    conn, source, work, allowance, daily, now, result.failures
                )
                if result.unannounced:
                    result.summary += (
                        f"; {result.unannounced} Companies have no announcement stored"
                    )
    return result


def requests_today(conn: psycopg.Connection, now: datetime) -> int:
    """How many requests were made on this day in New York, as Alpha Vantage counts them."""
    midnight = datetime.combine(eastern_date(now), datetime.min.time(), EASTERN)
    return store.requests_since(conn, midnight)


def count_missing(conn: psycopg.Connection, now: datetime) -> int:
    """How many transcripts and EPS results of both groups are due, whatever the day's limit.
    Raises Failure and psycopg.Error."""
    work = _plan(conn, [], now, CallIngestion())
    return 0 if work is None else len(work.items)


def _plan(
    conn: psycopg.Connection, tickers: list[str], now: datetime, result: CallIngestion
) -> _Work | None:
    """The missing items; None when no Company could be planned."""
    wanted = list(dict.fromkeys(ticker.strip().upper() for ticker in tickers))
    ranked: list[tuple[_Place, _Item]] = []
    awaited: set[tuple[str, FiscalQuarter]] = set()
    planned = False
    everyone = [ticker for group in Group for ticker in companies(group)]
    for ticker in wanted or everyone:
        group = group_of(ticker)
        if group is None:
            result.failures.append(Failure(f"{ticker}: not in the Validation or Watch Group"))
            continue
        company = db.find_company(conn, ticker)
        try:
            announcements = store.find_announcements(conn, ticker)
            due, unstored = (
                _missing_from(conn, company, everyone.index(ticker), group, announcements, now)
                if company
                else ([], set())
            )
        except ValidationError as error:
            # Its text quotes the row, and a row can hold a release's words.
            result.failures.append(
                Failure(
                    f"{ticker}: a stored {error.title} does not have the expected form; "
                    "store it again"
                )
            )
            planned = True
            continue
        except Failure as error:
            result.failures.append(Failure(f"{ticker}: {error}"))
            planned = True
            continue
        if company is None or not announcements:
            if not wanted:
                result.unannounced += 1
            else:
                result.failures.append(
                    Failure(
                        f"{ticker}: no announcements stored; run "
                        f"`uv run signals-ingest-announcements {ticker}` first"
                    )
                )
            continue
        planned = True
        ranked += due
        awaited |= unstored
    if not planned and not wanted:
        raise Failure(
            "no announcements are stored yet; run `uv run signals-ingest-announcements` first"
        )
    # Stable, so a call stays before the one it is read against, which has the same place.
    ranked.sort(key=lambda entry: entry[0])
    return _Work([item for _, item in ranked], awaited) if planned else None


_NEVER = datetime.min.replace(tzinfo=UTC)


class _Tier(IntEnum):
    """What is asked for first, by dates alone: never by how a share moved (ADR 0008)."""

    # New Calls and the measured calls that still count if read now, with the previous call each
    # needs. The first deadline first.
    DEADLINE = auto()
    # The newest call of each measured Company, which the next one is read against; the Company
    # expected first comes first.
    NEXT_PREVIOUS = auto()
    # The same of the Watch Group, each with the one before it.
    WATCH = auto()
    OLDER = auto()
    # The baseline does not use them, and one request brings a Company's whole series.
    EPS_RESULTS = auto()
    # Those that may be what breaks the source: two in a row end a run, so they must not stand
    # before the rest of the work.
    UNREACHED = auto()


@dataclass(frozen=True, order=True)
class _Place:
    """An item's place in the order of work: the fields are compared one after the other."""

    tier: _Tier
    # When it was last asked for if it failed before; _NEVER, which comes first, if not.
    failed_at: datetime
    # The shortest first: until the deadline, until the next announcement is expected, or since the
    # announcement it goes by.
    distance: timedelta
    # The Company's position in the groups' order.
    company: int


# When the next quarter is announced, for want of a better estimate.
_A_QUARTER = timedelta(days=91)


def is_asked_for(call: Announcement, announcements: Sequence[Announcement]) -> bool:
    """Whether the call's transcript is of any use: of the calls from before the day on which the
    Company's calls start to count, only the newest is, as the previous call of the first one."""
    since = counts_from(call.ticker)
    earlier = [a.fiscal_quarter for a in announcements if eastern_date(a.announced_at) < since]
    return call.fiscal_quarter not in earlier or call.fiscal_quarter == max(earlier)


def calls_asked_for(announcements: Sequence[Announcement], group: Group) -> list[Announcement]:
    """The Company's calls whose transcripts are ever asked for, the newest first; `announcements`
    are all of its, the oldest first."""
    newest = announcements[::-1][: QUARTERS[group]]
    return [call for call in newest if is_asked_for(call, announcements)]


def _missing_from(
    conn: psycopg.Connection,
    company: Company,
    position: int,
    group: Group,
    announcements: list[Announcement],
    now: datetime,
) -> tuple[list[tuple[_Place, _Item]], set[tuple[str, FiscalQuarter]]]:
    """The Company's due items, each with its place in the order of work, and its New Calls
    whose transcript a later run today may still have to ask for."""
    history = store.request_history(conn, company.ticker)
    checks = store.transcript_checks(conn, company.ticker)
    newest_first = calls_asked_for(announcements, group)
    # Without a release, the date is that of the 10-Q or 10-K, and the deadline is not known.
    released = [call for call in newest_first if call.release_text.strip()]
    new = [call for call in released if is_new_call(call.announced_at, now)]
    deadlines = {
        call.fiscal_quarter: deadline
        for call in released
        if (deadline := reading_deadline(call.ticker, call.announced_at, now)) is not None
    }
    # Such a call is read only once its previous call was asked for.
    for quarter, deadline in list(deadlines.items()):
        if (previous := previous_quarter(quarter)) not in checks:
            deadlines.setdefault(previous, deadline)
    stored = {quarter for quarter, (found, _) in checks.items() if found}
    due: list[tuple[_Place, _Item]] = []

    def add(item: _Item, tier: _Tier, distance: timedelta) -> None:
        unreached = history.get(item.name + UNREACHED)
        if not item.has_deadline and _is_suspect(unreached):
            tier = _Tier.UNREACHED
        if _back_off_is_over(history.get(item.name), now, item.has_deadline):
            due.append((_Place(tier, _failed_at(history, item), distance, position), item))

    for index, call in enumerate(newest_first):
        quarter = call.fiscal_quarter
        deadline = deadlines.get(quarter)
        if not _transcript_is_due(
            call, checks.get(quarter), history.get(quarter), now, has_deadline=deadline is not None
        ):
            continue
        item = _Item(company, quarter, has_deadline=deadline is not None)
        if deadline is not None:
            add(item, _Tier.DEADLINE, deadline - now)
        elif group is Group.WATCH:
            add(item, _Tier.WATCH, _next_expected(announcements) - now)
        elif index == 0:
            add(item, _Tier.NEXT_PREVIOUS, _next_expected(announcements) - now)
        else:
            add(item, _Tier.OLDER, now - call.announced_at)
    if group is Group.VALIDATION:
        results = store.find_eps_results(conn, company.ticker)
        asked = history.get(store.EPS_ITEM)
        lacking = _without_eps(results, announcements)
        if _eps_is_due(lacking, asked.last_answered if asked else None, now):
            item = _Item(company, None, has_deadline=False)
            add(item, _Tier.EPS_RESULTS, now - max(lacking))
    due_quarters = {item.quarter for _, item in due}
    awaited = set()
    for call in new:
        quarter = call.fiscal_quarter
        if quarter in stored:
            continue
        check, past = checks.get(quarter), history.get(quarter)
        asked = [moment for moment in (check and check[1], past and past.last_asked) if moment]
        # One that is due is asked for in this run.
        last_asked = now if quarter in due_quarters else max(asked, default=now)
        last_use = min(_next_midnight(now), in_time_deadline(call.announced_at))
        if last_asked + NEW_CALL_RECHECK < last_use:
            awaited.add((company.ticker, quarter))
    return due, awaited


def reading_deadline(ticker: str, announced_at: datetime, now: datetime) -> datetime | None:
    """Until when reading the call helps most: In Time, and after that, for a measured one, until
    it no longer counts for the Stopping Rule. None once both are over."""
    if is_new_call(announced_at, now):
        return in_time_deadline(announced_at)
    if group_of(ticker) is Group.VALIDATION and is_counted_call(announced_at, now):
        return counting_deadline(announced_at)
    return None


def _next_expected(announcements: Sequence[Announcement]) -> datetime:
    """When the Company will probably announce its next quarter."""
    estimate = estimate_next(announcements)
    if estimate is None:
        return announcements[-1].announced_at + _A_QUARTER
    return datetime.combine(estimate.expected_on, datetime.min.time(), EASTERN)


def _next_midnight(now: datetime) -> datetime:
    """When Alpha Vantage counts a new day's requests."""
    return datetime.combine(eastern_date(now) + timedelta(days=1), datetime.min.time(), EASTERN)


def _failed_at(history: dict[str, store.RequestHistory], item: _Item) -> datetime:
    """When the item was last asked for if it failed before, else _NEVER. Items that failed go
    after every other of their tier, so they cannot use up each day, and the one asked for longest
    ago goes first, so that none of them stops every run before the rest."""
    asked, unreached = history.get(item.name), history.get(item.name + UNREACHED)
    if not ((asked is not None and asked.failures_since > 0) or _is_suspect(unreached)):
        return _NEVER
    return max(past.last_asked for past in (asked, unreached) if past is not None)


def _is_suspect(unreached: store.RequestHistory | None) -> bool:
    return unreached is not None and unreached.failures_since >= UNREACHED_SUSPECT


def _back_off_is_over(
    asked: store.RequestHistory | None, now: datetime, has_deadline: bool
) -> bool:
    if asked is None or asked.failures_since == 0:
        return True
    if has_deadline:
        return now - asked.last_asked >= NEW_CALL_RECHECK
    wait = BACK_OFF_DAYS[min(asked.failures_since, len(BACK_OFF_DAYS)) - 1]
    return _days_since(asked.last_asked, now) >= wait


def is_given_up(call: Announcement, asked: store.RequestHistory | None) -> bool:
    """Whether Ingestion no longer asks for the transcript of a call that has none stored, or a
    held one, as the source has no other. `asked` is what `store.request_history` finds for its
    quarter: its answers were all empty or held, and a failure is not one."""
    if asked is None or asked.last_answered is None:
        return False
    return (
        asked.answers >= EMPTY_ANSWERS_TO_GIVE_UP
        and asked.last_answered - call.announced_at >= timedelta(days=TRANSCRIPT_EXPECTED_DAYS)
    )


def _transcript_is_due(
    call: Announcement,
    check: tuple[bool, datetime] | None,
    asked: store.RequestHistory | None,
    now: datetime,
    *,
    has_deadline: bool,
) -> bool:
    if check is None:
        return True
    found, asked_at = check
    if found or is_given_up(call, asked):
        return False
    if has_deadline:
        return now - asked_at >= NEW_CALL_RECHECK
    return _days_since(asked_at, now) >= TRANSCRIPT_RECHECK_DAYS


def _without_eps(results: list[EpsResult], announcements: Sequence[Announcement]) -> list[datetime]:
    """When the measured announcements that lack a complete EPS result were made."""
    return [
        announcement.announced_at
        for announcement in announcements
        if (announced_on := eastern_date(announcement.announced_at))
        >= counts_from(announcement.ticker)
        and matching_result(results, announced_on) is None
    ]


def _eps_is_due(lacking: list[datetime], last_answered: datetime | None, now: datetime) -> bool:
    """Whether to ask for the Company's EPS results: `lacking` holds the announcements without a
    complete one. Once the source has answered, it is asked again at once for a newer announcement,
    and weekly for one that may still be completed."""
    if last_answered is None or not lacking:
        return bool(lacking)
    newest = max(lacking)
    return newest > last_answered or (
        _days_since(newest, now) < EPS_EXPECTED_DAYS
        and _days_since(last_answered, now) >= EPS_RECHECK_DAYS
    )


def _days_since(moment: datetime, now: datetime) -> int:
    """Days by date, not by hours: a daily run that starts a second early must not wait one
    day more."""
    return (eastern_date(now) - eastern_date(moment)).days


def _planned(work: _Work, allowance: int) -> str:
    """What a run would ask for now, if the source still had no transcript of a New Call."""
    chosen: list[_Item] = []
    kept = ""
    for item in work.items[:allowance]:
        left = allowance - len(chosen)
        if _is_kept(item, left, work):
            kept = f"; {_kept(left, work)}"
            break
        chosen.append(item)
    items = f": {', '.join(map(str, chosen))}" if chosen else ""
    return (
        f"Would ask Alpha Vantage for {len(chosen)} of {len(work.items)} missing items, with "
        f"{allowance} of today's requests left{items}{kept}"
    )


def _is_kept(item: _Item, left: int, work: _Work) -> bool:
    """Whether the `left` requests of today are kept from the item."""
    return not item.has_deadline and left <= len(work.awaited)


def _kept(left: int, work: _Work) -> str:
    calls = len(work.awaited)
    return (
        f"kept {left} request{'' if left == 1 else 's'} for {calls} new "
        f"call{'' if calls == 1 else 's'} whose transcript is still missing"
    )


class _Outcome(Enum):
    TRANSCRIPT = auto()
    NO_TRANSCRIPT = auto()
    HELD = auto()
    EPS_RESULTS = auto()
    NO_EPS_RESULTS = auto()


def _work_through(
    conn: psycopg.Connection,
    source: _AlphaVantage,
    work: _Work,
    allowance: int,
    daily: int,
    now: datetime,
    failures: list[Failure],
) -> str:
    """Fetch and store the first items, at most `allowance`, adding to `failures`. Returns the
    summary."""
    if not work.items:
        return "nothing to fetch: every transcript and EPS result due by now was asked for"
    done: Counter[_Outcome] = Counter()
    stopped = "" if allowance else "today's requests are already made; "
    without_eps: list[str] = []
    held: list[str] = []
    used: set[store.CallKey] = set()
    unreached = 0
    for made, item in enumerate(work.items[:allowance]):
        if _is_kept(item, allowance - made, work):
            stopped = f"{_kept(allowance - made, work)}; "
            break
        try:
            outcome = _fetch(conn, source, item, now)
        except _DailyLimit:
            stopped = "Alpha Vantage's daily limit is reached; "
            break
        except _RunStopped as error:
            failures.append(error)
            break
        except Failure as error:
            failures.append(Failure(f"{item}: {error}", passing=error.passing))
            unreached = unreached + 1 if error.passing else 0
            if unreached == UNREACHED_IN_A_ROW:
                stopped = f"stopped after {unreached} requests in a row without an answer; "
                break
            continue
        unreached = 0
        done[outcome] += 1
        if item.quarter is not None and outcome is _Outcome.TRANSCRIPT:
            work.awaited.discard((item.company.ticker, item.quarter))
            used.add((item.company.ticker, item.quarter))
        if outcome is _Outcome.NO_EPS_RESULTS:
            without_eps.append(item.company.ticker)
        if item.quarter is not None and outcome is _Outcome.HELD:
            ticker = item.company.ticker
            reason = store.held_transcripts(conn, [ticker])[ticker, item.quarter]
            held.append(f"{ticker} {item.quarter} ({in_words(reason)})")
    remaining = len(work.items) - done.total()
    days = math.ceil(remaining / daily)
    absent_eps = (
        f"; Alpha Vantage has no EPS results for {', '.join(without_eps)}" if without_eps else ""
    )
    held_ones = f"; held and not used: {'; '.join(held)}" if held else ""
    # A run that lost the database still sums up what it did.
    found = store.doubted_transcripts(conn) if used and not conn.closed else {}
    doubted = "; ".join(
        f"{ticker} {quarter} ({in_words(reason)})"
        for (ticker, quarter), reason in found.items()
        if (ticker, quarter) in used
    )
    doubted_ones = f"; used, but look at the transcript: {doubted}" if doubted else ""
    return (
        f"{stopped}stored {done[_Outcome.TRANSCRIPT]} transcripts and the EPS results of "
        f"{done[_Outcome.EPS_RESULTS]} Companies; {done[_Outcome.NO_TRANSCRIPT]} transcripts "
        f"were not available; {remaining} requests remain, about {days} days at "
        f"{daily} a day{absent_eps}{held_ones}{doubted_ones}"
    )


def _fetch(conn: psycopg.Connection, source: _AlphaVantage, item: _Item, now: datetime) -> _Outcome:
    """Make the item's request, store its answer and log the request. Raises Failure or
    _DailyLimit."""
    ticker, cik = item.company.ticker, item.company.cik
    try:
        if item.quarter is not None:
            transcript = source.transcript(ticker, item.quarter)
            with _storing(), conn.transaction():
                held = store.save_transcript(conn, cik, transcript, now)
                store.log_request(conn, cik, item.name, now, answered=True)
            if held is not None:
                return _Outcome.HELD
            return _Outcome.TRANSCRIPT if transcript.turns else _Outcome.NO_TRANSCRIPT
        answer = source.eps_answer(ticker)
        # On its own and first: an answer in a changed format must leave a trace.
        with _storing():
            store.keep_eps_answer(conn, cik, answer, now)
        results = _eps_results(ticker, answer)
        with _storing(), conn.transaction():
            # An answer without any must not erase the stored ones.
            if results:
                store.save_eps_results(conn, cik, results, now)
            store.log_request(conn, cik, item.name, now, answered=True)
        return _Outcome.EPS_RESULTS if results else _Outcome.NO_EPS_RESULTS
    except (_DailyLimit, Failure) as error:
        items_fault = (
            isinstance(error, Failure) and not isinstance(error, _RunStopped) and not error.passing
        )
        name = item.name if items_fault else item.name + UNREACHED
        with _storing():
            store.log_request(conn, cik, name, now, answered=False)
        raise


@contextmanager
def _storing() -> Iterator[None]:
    """Turn a database error into a Failure, or into the run's end when the database is gone."""
    try:
        yield
    except psycopg.Error as error:
        if database_passes(error):
            # Going on would spend the day's requests on answers that cannot be kept.
            raise _RunStopped(
                f"the database could not store an answer ({first_line(error)})",
                passing=True,
            ) from error
        raise Failure(f"the database refused it ({first_line(error)})") from error


class _SourceTurn(BaseModel):
    speaker: str
    title: str | None
    content: str


class _SourceTranscript(BaseModel):
    symbol: str
    quarter: str
    transcript: list[_SourceTurn]


class _SourceQuarter(BaseModel):
    fiscalDateEnding: date
    # Text, since a missing one may be written "None" or "-".
    reportedDate: str | None
    reportedEPS: str | None
    estimatedEPS: str | None
    reportTime: str | None = None


class _SourceEarnings(BaseModel):
    symbol: str
    quarterlyEarnings: list[_SourceQuarter]


UNREADABLE_EPS = "Alpha Vantage sent EPS results Ingestion cannot read"


class _AlphaVantage:
    """Alpha Vantage's API. Its failures never show the key, which is part of every URL."""

    def __init__(self, http: httpx.Client, key: str, gap: float) -> None:
        self.http = http
        self.key = key
        self.gap = gap
        self.last: float | None = None

    def transcript(self, ticker: str, quarter: FiscalQuarter) -> Transcript:
        """The call's transcript, without turns when the source has none."""
        body = self._get(function="EARNINGS_CALL_TRANSCRIPT", symbol=ticker, quarter=quarter)
        try:
            answer = _SourceTranscript.model_validate(body)
        except ValidationError:
            raise Failure("Alpha Vantage sent a transcript Ingestion cannot read") from None
        if (answer.symbol, answer.quarter) != (ticker, quarter):
            raise Failure("Alpha Vantage answered with another call's transcript")
        turns = [
            Turn(speaker=turn.speaker, title=turn.title or "", text=turn.content)
            for turn in answer.transcript
        ]
        return Transcript(ticker=ticker, fiscal_quarter=quarter, turns=turns)

    def eps_answer(self, ticker: str) -> object:
        """The whole answer to a request for the Company's EPS results, read by nobody yet, without
        the key, should it ever repeat it. A notice in place of data is a Failure."""
        body = self._get(function="EARNINGS", symbol=ticker)
        if _is_notice(body):
            raise Failure(UNREADABLE_EPS)
        return self._without_key(body)

    def _without_key(self, value: object) -> object:
        match value:
            case str():
                return re.sub(re.escape(self.key), "***", value, flags=re.IGNORECASE)
            case list():
                return [self._without_key(one) for one in value]
            case dict():
                return {self._without_key(k): self._without_key(v) for k, v in value.items()}
            case _:
                return value

    def _get(self, **params: str) -> object:
        if self.last is not None:
            time.sleep(max(0.0, self.last + self.gap - time.monotonic()))
        self.last = time.monotonic()
        try:
            response = self.http.get(URL, params={**params, "apikey": self.key})
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            # Every request has the same URL, and an item is refused with HTTP 200, so any
            # status but a server fault would meet the next request too.
            failure = Failure if status >= 500 else _RunStopped
            raise failure(
                f"Alpha Vantage answered {status} {error.response.reason_phrase}",
                passing=status_passes(status),
            ) from None
        except httpx.RequestError as error:
            raise Failure(
                f"could not reach Alpha Vantage ({self._quote(error)})", passing=True
            ) from None
        try:
            body = json.loads(response.content)
        except ValueError:
            # A page for people, as during maintenance: it says nothing about the item.
            raise Failure(
                "Alpha Vantage answered with something other than JSON", passing=True
            ) from None
        if isinstance(body, dict):
            for name in ("Error Message", "Information", "Note"):
                if name in body:
                    self._refuse(str(body[name]))
        return body

    def _refuse(self, message: str) -> None:
        """Raise what a message in place of data means; the API sends it with HTTP 200."""
        text = message.lower()
        if "per second" in text and "sparingly" in text:
            raise _RunStopped("Alpha Vantage asks for slower requests; try again", passing=True)
        if "rate limit" in text or "per day" in text:
            raise _DailyLimit
        # Only a blank or malformed key gets this: the API answers a mistyped one as if valid.
        if re.search(r"api ?key\b.*\b(invalid|missing|demo)|demo\W+api ?key", text):
            raise _RunStopped(
                "Alpha Vantage rejected the API key; check ALPHA_VANTAGE_KEY", setup=True
            )
        # "Invalid API call" is about this item's parameters. Anything else, such as a premium
        # endpoint, would answer every request.
        failure = Failure if "invalid api call" in text else _RunStopped
        raise failure(f"Alpha Vantage refused the request ({self._quote(message)})")

    def _quote(self, text: object) -> str:
        return first_line(text).replace(self.key, "***")[:200]


def _is_notice(body: object) -> bool:
    """Whether an answer holds text alone, as the source's limit and error messages do under
    whatever name; an empty object is its answer for an unknown symbol."""
    if isinstance(body, dict):
        return bool(body) and all(isinstance(value, str) for value in body.values())
    return not isinstance(body, list)


def _eps_results(ticker: str, body: object) -> list[EpsResult]:
    """The Company's EPS results in the source's answer, empty when it has none."""
    if body == {}:
        return []
    try:
        answer = _SourceEarnings.model_validate(body)
        results = [
            EpsResult(
                ticker=ticker,
                period_end=quarter.fiscalDateEnding,
                reported_on=date.fromisoformat(reported_on),
                report_time=_report_time(quarter.reportTime),
                reported_eps=_number(quarter.reportedEPS),
                estimated_eps=_number(quarter.estimatedEPS),
            )
            for quarter in answer.quarterlyEarnings
            # A quarter without a report date has not been reported.
            if (reported_on := _present(quarter.reportedDate)) is not None
        ]
    except ValueError, InvalidOperation:  # pydantic's ValidationError is a ValueError.
        raise Failure(UNREADABLE_EPS) from None
    if answer.symbol != ticker:
        raise Failure("Alpha Vantage answered with another Company's EPS results")
    return results


def _present(text: str | None) -> str | None:
    return None if text is None or text.strip() in ("", "None", "-") else text.strip()


def _number(text: str | None) -> Decimal | None:
    present = _present(text)
    return None if present is None else Decimal(present)


def _report_time(text: str | None):
    return text if text in ("pre-market", "post-market") else None
