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
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import Enum, auto
from zoneinfo import ZoneInfo

import httpx
import psycopg
from pydantic import BaseModel, ValidationError

from earnings_signals import store
from earnings_signals.calls import Announcement, EpsResult, FiscalQuarter, Transcript, Turn
from earnings_signals.settings import CallIngestSettings
from earnings_signals.universe import Group, companies, group_of
from stock_agent import db
from stock_agent.db import Company
from stock_agent.error_text import first_line
from stock_agent.passing import Failure, database_passes, status_passes
from stock_agent.settings import explain

URL = "https://www.alphavantage.co/query"
TIMEOUT_SECONDS = 30.0
# The free plan's limits: 25 requests a day, and one a second.
DAILY_REQUESTS = 25
REQUEST_GAP = 1.2

QUARTERS = {Group.VALIDATION: 4, Group.WATCH: 2}
EASTERN = ZoneInfo("America/New_York")
# A transcript can appear days after its call; a month later it is not coming.
TRANSCRIPT_RECHECK_DAYS = 3
TRANSCRIPT_EXPECTED_DAYS = 30
# The first announcements the validation measures (ADR 0008).
EPS_NEEDED_FROM = date(2026, 4, 1)
EPS_MATCH_DAYS = 3
EPS_RECHECK_DAYS = 7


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

    def __str__(self) -> str:
        what = "EPS results" if self.quarter is None else f"{self.quarter} transcript"
        return f"{self.company.ticker}: {what}"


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
        prog="signals-ingest-calls",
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
        type=_request_count,
        default=DAILY_REQUESTS,
        metavar="N",
        help="most requests to make (default: %(default)s, the free plan's daily limit)",
    )
    args = parser.parse_args(argv)
    try:
        result = ingest_calls(
            args.tickers, limit=args.limit, transport=transport, request_gap=request_gap, now=now
        )
    except Failure as error:
        print(f"signals-ingest-calls: {error}", file=sys.stderr)
        return 2 if error.setup else 1
    if result.summary:
        print(result.summary)
    for failure in result.failures:
        print(f"signals-ingest-calls: {failure}", file=sys.stderr)
    if any(failure.setup for failure in result.failures):
        return 2
    return 1 if result.failures else 0


def _request_count(text: str) -> int:
    count = int(text)
    if count < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return count


def ingest_calls(
    tickers: list[str] | None = None,
    *,
    limit: int = DAILY_REQUESTS,
    transport: httpx.BaseTransport | None = None,
    request_gap: float = REQUEST_GAP,
    now: datetime | None = None,
) -> CallIngestion:
    """Fetch and store up to `limit` missing items, the most useful first. Raises Failure when
    nothing could be tried; what fails later is in the result."""
    # httpx logs each request's URL, which holds the API key.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    now = now or datetime.now(UTC)
    try:
        settings = CallIngestSettings()
    except ValidationError as error:
        problems = "; ".join(explain(problem) for problem in error.errors())
        raise Failure(problems, setup=True) from None
    try:
        conn = db.connect(settings.database_url)
    except db.DatabaseUnreachable as error:
        raise Failure(str(error), passing=True, setup=True) from error

    result = CallIngestion()
    with conn:
        try:
            store.apply_schema(conn)
            # Each stored item is committed at once: a request spent is never repeated.
            conn.autocommit = True
            work = _plan(conn, tickers or [], now, result)
        except psycopg.Error as error:
            raise Failure(
                f"the database could not list the missing calls ({first_line(error)})",
                passing=database_passes(error),
                setup=True,
            ) from error
        key = settings.alpha_vantage_key.get_secret_value().strip()
        with httpx.Client(transport=transport, timeout=TIMEOUT_SECONDS) as http:
            source = _AlphaVantage(http, key, request_gap)
            # Without any usable Company there is nothing to sum up, only the failures.
            if work is not None:
                result.summary = _work_through(conn, source, work, limit, now, result.failures)
                if result.unannounced:
                    result.summary += (
                        f"; {result.unannounced} Companies have no announcement stored"
                    )
    return result


def _plan(
    conn: psycopg.Connection, tickers: list[str], now: datetime, result: CallIngestion
) -> list[_Item] | None:
    """The missing items, the most useful first; None when no Company could be planned."""
    wanted = list(dict.fromkeys(ticker.strip().upper() for ticker in tickers))
    ranked: list[tuple[int, _Item]] = []
    planned = False
    for ticker in wanted or [ticker for group in Group for ticker in companies(group)]:
        group = group_of(ticker)
        if group is None:
            result.failures.append(Failure(f"{ticker}: not in the Validation or Watch Group"))
            continue
        company = db.find_company(conn, ticker)
        announcements = store.find_announcements(conn, ticker)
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
        ranked += _missing_from(conn, company, group, announcements, now)
    if not planned and not wanted:
        raise Failure(
            "no announcements are stored yet; run `uv run signals-ingest-announcements` first"
        )
    # Stable, so Companies keep the universe's order within a rank.
    ranked.sort(key=lambda entry: entry[0])
    return [item for _, item in ranked] if planned else None


# The order of work. A newest call is read against its previous one, so both come before
# anything older.
_TRANSCRIPT_RANKS = {Group.VALIDATION: (0, 1, 5, 6), Group.WATCH: (2, 3)}
_EPS_RANK = 4


def _missing_from(
    conn: psycopg.Connection,
    company: Company,
    group: Group,
    announcements: list[Announcement],
    now: datetime,
) -> list[tuple[int, _Item]]:
    checks = store.transcript_checks(conn, company.ticker)
    newest_first = announcements[::-1][: QUARTERS[group]]
    items = [
        (rank, _Item(company, announcement.fiscal_quarter))
        for rank, announcement in zip(_TRANSCRIPT_RANKS[group], newest_first, strict=False)
        if _transcript_is_due(checks.get(announcement.fiscal_quarter), announcement, now)
    ]
    if group is Group.VALIDATION:
        results = store.find_eps_results(conn, company.ticker)
        last_check = store.last_eps_check(conn, company.ticker)
        if _eps_is_due(results, last_check, announcements, now):
            items.append((_EPS_RANK, _Item(company, None)))
    return items


def _transcript_is_due(
    check: tuple[bool, datetime] | None, announcement: Announcement, now: datetime
) -> bool:
    if check is None:
        return True
    found, asked_at = check
    if found or now - announcement.announced_at >= timedelta(days=TRANSCRIPT_EXPECTED_DAYS):
        return False
    # In dates, not hours: a daily run that starts a second earlier must not wait a day more.
    return (_eastern_date(now) - _eastern_date(asked_at)).days >= TRANSCRIPT_RECHECK_DAYS


def _eps_is_due(
    results: list[EpsResult],
    last_check: datetime | None,
    announcements: list[Announcement],
    now: datetime,
) -> bool:
    """Whether to ask for the Company's EPS results: a measured announcement has none, and it
    is newer than the last check or that check is a week old."""
    without = [
        announcement.announced_at
        for announcement in announcements
        if (announced_on := _eastern_date(announcement.announced_at)) >= EPS_NEEDED_FROM
        and all(abs((r.reported_on - announced_on).days) > EPS_MATCH_DAYS for r in results)
    ]
    if not without:
        return False
    if last_check is None or max(without) > last_check:
        return True
    return (_eastern_date(now) - _eastern_date(last_check)).days >= EPS_RECHECK_DAYS


def _eastern_date(moment: datetime) -> date:
    return moment.astimezone(EASTERN).date()


class _Outcome(Enum):
    TRANSCRIPT = auto()
    NO_TRANSCRIPT = auto()
    EPS_RESULTS = auto()
    NO_EPS_RESULTS = auto()


def _work_through(
    conn: psycopg.Connection,
    source: _AlphaVantage,
    work: list[_Item],
    limit: int,
    now: datetime,
    failures: list[Failure],
) -> str:
    """Fetch and store the first `limit` items, adding to `failures`. Returns the summary."""
    if not work:
        return "nothing to fetch: every transcript and EPS result due by now was asked for"
    done: Counter[_Outcome] = Counter()
    stopped = ""
    without_eps: list[str] = []
    # Items not due again on the next run: stored, or answered without anything to store.
    settled = 0
    for item in work[:limit]:
        try:
            outcome = _fetch(conn, source, item, now)
            done[outcome] += 1
            settled += 1
            if outcome is _Outcome.NO_EPS_RESULTS:
                without_eps.append(item.company.ticker)
        except _DailyLimit:
            stopped = "Alpha Vantage's daily limit is reached; "
            break
        except _RunStopped as error:
            failures.append(error)
            break
        except Failure as error:
            failures.append(Failure(f"{item}: {error}", passing=error.passing))
            # _fetch recorded the check, so the Company waits a week like any other.
            settled += item.quarter is None and not error.passing
    remaining = len(work) - settled
    days = math.ceil(remaining / DAILY_REQUESTS)
    absent_eps = (
        f"; Alpha Vantage has no EPS results for {', '.join(without_eps)}" if without_eps else ""
    )
    return (
        f"{stopped}stored {done[_Outcome.TRANSCRIPT]} transcripts and the EPS results of "
        f"{done[_Outcome.EPS_RESULTS]} Companies; {done[_Outcome.NO_TRANSCRIPT]} transcripts "
        f"were not available; {remaining} requests remain, about {days} days at "
        f"{DAILY_REQUESTS} a day{absent_eps}"
    )


def _fetch(conn: psycopg.Connection, source: _AlphaVantage, item: _Item, now: datetime) -> _Outcome:
    """Make the item's request and store its answer. Raises Failure or _DailyLimit."""
    ticker, cik = item.company.ticker, item.company.cik
    if item.quarter is not None:
        transcript = source.transcript(ticker, item.quarter)
        with _storing():
            store.save_transcript(conn, cik, transcript, now)
        return _Outcome.TRANSCRIPT if transcript.turns else _Outcome.NO_TRANSCRIPT
    try:
        results = source.eps_results(ticker)
        # An answer without any must not erase the stored ones.
        if results:
            with _storing():
                store.save_eps_results(conn, cik, results)
    except _RunStopped:
        raise
    except Failure as error:
        # An answer that cannot be used would be the same tomorrow, so it counts as a check.
        if not error.passing:
            with _storing():
                store.save_eps_check(conn, cik, now)
        raise
    with _storing():
        store.save_eps_check(conn, cik, now)
    return _Outcome.EPS_RESULTS if results else _Outcome.NO_EPS_RESULTS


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
                setup=True,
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

    def eps_results(self, ticker: str) -> list[EpsResult]:
        """The Company's EPS results; empty when the source has none."""
        body = self._get(function="EARNINGS", symbol=ticker)
        # An unknown symbol's answer is an empty object.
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
            raise Failure("Alpha Vantage sent EPS results Ingestion cannot read") from None
        if answer.symbol != ticker:
            raise Failure("Alpha Vantage answered with another Company's EPS results")
        return results

    def _get(self, **params: str) -> object:
        if self.last is not None:
            time.sleep(max(0.0, self.last + self.gap - time.monotonic()))
        self.last = time.monotonic()
        try:
            response = self.http.get(URL, params={**params, "apikey": self.key})
            response.raise_for_status()
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            raise Failure(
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
            raise Failure("Alpha Vantage answered with something other than JSON") from None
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
        raise Failure(f"Alpha Vantage refused the request ({self._quote(message)})")

    def _quote(self, text: object) -> str:
        return first_line(text).replace(self.key, "***")[:200]


def _present(text: str | None) -> str | None:
    return None if text is None or text.strip() in ("", "None", "-") else text.strip()


def _number(text: str | None) -> Decimal | None:
    present = _present(text)
    return None if present is None else Decimal(present)


def _report_time(text: str | None):
    return text if text in ("pre-market", "post-market") else None
