"""signals-ingest-announcements: copy each Company's latest Earnings Releases from the SEC."""

import argparse
import re
import sys
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from enum import IntEnum
from html.parser import HTMLParser

import httpx
import psycopg
from pydantic import BaseModel, ValidationError, field_validator

from earnings_signals import store
from earnings_signals.calls import EASTERN, Announcement, FiscalQuarter
from earnings_signals.groups import Group, companies, group_of
from stock_agent import db
from stock_agent.db import Company
from stock_agent.error_text import first_line
from stock_agent.filings import FILING_DOCUMENT_URL, SUBMISSIONS_URL, TEN_K, RecentFilings
from stock_agent.ingestion import (
    SEC_REQUEST_GAP,
    IngestionFailure,
    companies_by_ticker,
    find_company,
    get_json,
    get_text,
    sec_client,
)
from stock_agent.passing import database_passes
from stock_agent.settings import SecSettings, explain

OLDER_FILINGS_URL = "https://data.sec.gov/submissions/{name}"
RESULTS_ITEM = "2.02"  # Results of Operations and Financial Condition.
QUARTERS = 5
# Five quarters of releases reach back at most about 15 months.
LISTING_DAYS = 500
QUARTER_DAYS = 91
# No Company closes its books within a week of the quarter's end, so an 8-K that early
# speaks of the quarter before, or is an estimate.
MIN_LAG = timedelta(days=7)
# How far apart a Company files its results and the 10-Q or 10-K they belong to, at most, when
# nothing else ties the two together.
SAME_REPORT = timedelta(days=4)
# Between a 14-week quarter (98 days) and two quarters.
MAX_QUARTER_DAYS = 120
# A 53rd week moves a quarter's end by up to a week from 13 weeks after the last one.
PERIOD_END_MARGIN = 8

COMMAND = "signals-ingest-announcements"


def main(
    argv: list[str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    request_gap: float = SEC_REQUEST_GAP,
) -> int:
    """Ingest the given Companies' Earnings Releases. Tests serve the SEC's answers through
    `transport`."""
    parser = argparse.ArgumentParser(
        prog=COMMAND,
        description=f"Copy each Company's latest {QUARTERS} Earnings Releases from the SEC.",
    )
    parser.add_argument(
        "tickers",
        nargs="*",
        metavar="TICKER",
        help="Companies to ingest, from the Validation and Watch Groups (default: all of them)",
    )
    args = parser.parse_args(argv)

    try:
        settings = SecSettings()
    except ValidationError as error:
        for problem in error.errors():
            _complain(COMMAND, explain(problem))
        return 2
    return ingest_announcements(
        args.tickers, settings, transport=transport, request_gap=request_gap
    )


def ingest_announcements(
    tickers: list[str],
    settings: SecSettings,
    *,
    command: str = COMMAND,
    transport: httpx.BaseTransport | None = None,
    request_gap: float = SEC_REQUEST_GAP,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    """Store the latest Earnings Releases of `tickers`, or of both groups when it is empty, with a
    line for each Company. Failures are printed under `command`'s name. Returns the exit code."""
    try:
        conn = db.connect(settings.database_url)
    except db.DatabaseUnreachable as error:
        _complain(command, error)
        return 2
    # Each release is kept as it is stored: a run takes minutes, and may be interrupted.
    conn.autocommit = True

    with conn, sec_client(settings.sec_user_agent, transport, request_gap) as sec:
        try:
            store.apply_schema(conn)
        except psycopg.Error as error:
            _complain(command, f"the database refused the schema ({first_line(error)})")
            return 2
        try:
            listed = companies_by_ticker(sec)
        except IngestionFailure as error:
            _complain(command, f"{error} for its tickers file, so nothing was ingested")
            return 1
        failed = False
        for ticker in tickers or [t for group in Group for t in companies(group)]:
            try:
                company, asked_at = _company(listed, ticker), clock()
                outcome = _ingest(sec, conn, company)
                if not outcome.failures:
                    _save_look(conn, company.cik, asked_at)
            except IngestionFailure as error:
                _complain(command, f"{ticker}: {error}")
                failed = True
                continue
            print(f"{ticker}: {outcome.describe()}")
            for failure in outcome.failures:
                _complain(command, f"{ticker}: {failure}")
                failed = True
    return 1 if failed else 0


def _complain(command: str, problem: object) -> None:
    print(f"{command}: {problem}", file=sys.stderr)


@dataclass
class _Outcome:
    """What happened to each of one Company's latest quarters, described for its line."""

    stored: list[str] = field(default_factory=list)
    corrected: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    preliminary: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    @property
    def settled(self) -> int:
        return len(self.stored + self.corrected + self.kept + self.failures)

    def describe(self) -> str:
        parts = [f"stored {', '.join(self.stored) or 'nothing new'}"]
        if self.corrected:
            parts.append(f"corrected the Period End of {', '.join(self.corrected)}")
        if self.kept:
            parts.append(f"already had {', '.join(self.kept)}")
        if self.preliminary:
            parts.append(f"only preliminary results yet for {', '.join(self.preliminary)}")
        if self.removed:
            parts.append(f"removed {', '.join(self.removed)}, whose release was another quarter's")
        return "; ".join(parts)


def _company(listed: dict[str, Company], ticker: str) -> Company:
    company = find_company(listed, ticker)
    if group_of(company.ticker if company else ticker) is None:
        raise IngestionFailure("not in the Validation or Watch Group")
    if company is None:
        raise IngestionFailure("no SEC Company has this ticker")
    return company


def _ingest(sec: httpx.Client, conn: psycopg.Connection, company: Company) -> _Outcome:
    """Bring the announcements of the Company's latest quarters up to date. One quarter's
    failure leaves the others; raises IngestionFailure when none can be read."""
    try:
        store.add_company(conn, company)
        known = {a.fiscal_quarter: a for a in store.find_announcements(conn, company.ticker)}
    except psycopg.Error as error:
        raise _database_failure("could not look up its releases", error) from error
    except ValidationError as error:
        # Stored by another version. Its own text would quote the release.
        raise IngestionFailure(
            f"a stored {error.title} does not have the expected form; delete its rows from "
            "earnings.announcements to store them again"
        ) from None
    texts = {a.accession_number: a.release_text for a in known.values()}

    def read(filing: ListedFiling) -> str:
        if filing.accession_number in texts:
            return texts[filing.accession_number]
        try:
            return _release(sec, company.cik, filing).text
        except _NoRelease:
            return ""

    quarters = reported_quarters(_listing(sec, company.cik), read)
    if not quarters:
        raise IngestionFailure("the SEC lists no 10-Q, 10-K or 8-K with results for it")
    outcome = _Outcome()
    misplaced = _misplaced(known, quarters)
    written: set[FiscalQuarter] = set()
    failed: set[FiscalQuarter] = set()
    for quarter in quarters:
        if outcome.settled == QUARTERS:
            break
        before = None if quarter.name in misplaced else known.get(quarter.name)
        try:
            found = _best(sec, company, quarter, before)
            after = found.announcement
            if after is None:
                # Without one under Item 2.02, nothing says that there are any results yet.
                if quarter.candidates:
                    outcome.preliminary.append(quarter.name)
                continue
            if after != before:
                store.save_announcement(conn, company.cik, after)
                written.add(quarter.name)
        except IngestionFailure as error:
            outcome.failures.append(f"{quarter.name}: {error}")
            failed.add(quarter.name)
            continue
        except psycopg.Error as error:
            failure = _database_failure("refused its release", error)
            outcome.failures.append(f"{quarter.name}: {failure}")
            failed.add(quarter.name)
            continue
        label = quarter.describe(after, found.refused)
        if after == before:
            outcome.kept.append(label)
        elif before is not None and after.accession_number == before.accession_number:
            outcome.corrected.append(label)
        else:
            outcome.stored.append(label)
    for name, owner in misplaced.items():
        # Only once the release is stored where it belongs, so that a failure loses nothing.
        if name in written or owner in failed:
            continue
        try:
            _remove(conn, company.cik, name)
        except psycopg.Error as error:
            failure = _database_failure("could not remove its misplaced release", error)
            outcome.failures.append(f"{name}: {failure}")
        else:
            outcome.removed.append(name)
    return outcome


def _best(
    sec: httpx.Client, company: Company, quarter: ReportedQuarter, stored: Announcement | None
) -> _Found:
    """The stored announcement, unless the SEC now has a strictly better one."""
    if stored is None:
        return _announcement(sec, company, quarter)
    merit = quarter.merit(stored)
    refused: list[str] = []
    if merit[0] <= Rank.PERIODIC or (merit[0] < Rank.STATEMENTS and quarter.candidates):
        found = _announcement(sec, company, quarter)
        if found.announcement is not None and quarter.merit(found.announcement) > merit:
            return found
        refused = found.refused
    if quarter.periodic is None:
        return _Found(stored, refused)  # The release's own date is better than another estimate.
    return _Found(stored.model_copy(update={"period_end": quarter.period_end}), refused)


def _misplaced(
    known: dict[FiscalQuarter, Announcement], quarters: list[ReportedQuarter]
) -> dict[FiscalQuarter, FiscalQuarter]:
    """The stored quarters whose 8-K turned out to report another one, and which, as when a
    late release was stored before its 10-K showed which quarter it was for."""
    owner = {f.accession_number: quarter.name for quarter in quarters for f in quarter.candidates}
    owners = {name: owner.get(a.accession_number, name) for name, a in known.items()}
    return {name: owner for name, owner in owners.items() if owner != name}


def _remove(conn: psycopg.Connection, cik: int, quarter: FiscalQuarter) -> None:
    with conn.transaction():
        conn.execute(
            "DELETE FROM earnings.announcements WHERE cik = %s AND fiscal_quarter = %s",
            (cik, quarter),
        )


def _save_look(conn: psycopg.Connection, cik: int, asked_at: datetime) -> None:
    """Only for a Company without a failure: with one, a new release may still be missing."""
    try:
        store.save_look(conn, cik, asked_at)
    except psycopg.Error as error:
        raise _database_failure("could not record that it was looked at", error) from error


def _database_failure(what: str, error: psycopg.Error) -> IngestionFailure:
    return IngestionFailure(
        f"the database {what} ({first_line(error)})", passing=database_passes(error)
    )


# --- The SEC's list of a Company's Filings


class FilingColumns(RecentFilings):
    """The SEC's columns of Filings, with the Items each 8-K reports under."""

    items: list[str]


class _OlderFilings(BaseModel):
    """One more file of the listing, for a Company with many Filings."""

    name: str
    filingTo: date


class _Filings(BaseModel):
    recent: FilingColumns
    files: list[_OlderFilings] = []


class _Submissions(BaseModel):
    filings: _Filings
    fiscalYearEnd: str | None = None

    @field_validator("fiscalYearEnd")
    @classmethod
    def must_be_a_day(cls, value: str | None) -> str | None:
        if not value:
            return None
        datetime.strptime(f"2024{value}", "%Y%m%d")  # A leap year, so 0229 passes.
        return value


@dataclass(frozen=True)
class ListedFiling:
    accession_number: str
    form: str
    items: frozenset[str]
    filed_on: date
    # The Period End for a 10-Q or 10-K; for an 8-K only the day of the event.
    report_date: date | None


@dataclass(frozen=True)
class Listing:
    """A Company's Filings of the last LISTING_DAYS or more, oldest first."""

    filings: list[ListedFiling]
    fiscal_year_end: str | None  # MMDD


def _listing(sec: httpx.Client, cik: int) -> Listing:
    submissions = get_json(sec, SUBMISSIONS_URL.format(cik=cik))
    try:
        parsed = _Submissions.model_validate(submissions)
        filings = _rows(parsed.filings.recent)
        since = max((f.filed_on for f in filings), default=date.max) - timedelta(days=LISTING_DAYS)
        # The main file holds a year or 1,000 Filings, whichever is more: too short for a
        # Company whose insiders file often.
        for older in sorted(parsed.filings.files, key=lambda f: f.filingTo, reverse=True):
            if older.filingTo < since or min(f.filed_on for f in filings) <= since:
                break
            page = get_json(sec, OLDER_FILINGS_URL.format(name=older.name))
            filings += _rows(FilingColumns.model_validate(page))
    except ValueError as error:  # Includes ValidationError, and columns of unequal length.
        raise IngestionFailure(
            "the SEC's list of its Filings has an entry Ingestion cannot read"
        ) from error
    # Reversed first: the SEC lists the newest first, also within a day.
    return Listing(sorted(reversed(filings), key=lambda f: f.filed_on), parsed.fiscalYearEnd)


def _rows(columns: FilingColumns) -> list[ListedFiling]:
    return [
        ListedFiling(accession, form, frozenset(items.split(",")), filed_on, report_date)
        for accession, form, items, filed_on, report_date in zip(
            columns.accessionNumber,
            columns.form,
            columns.items,
            columns.filingDate,
            columns.reportDate,
            strict=True,
        )
    ]


# --- Which quarter each 8-K reports


class Rank(IntEnum):
    """How well a Filing tells when and how a quarter's results were announced."""

    UNSUPPORTED = 0  # No longer what the SEC's listing suggests.
    PERIODIC = 1  # The 10-Q or 10-K, for a quarter without a release.
    OTHER = 2  # A release filed without Item 2.02, or as an amendment.
    WORDS = 3  # A short release without financial statements, next to the 10-Q or 10-K.
    LONG = 4  # One as long as a full release, but without the headings of statements.
    STATEMENTS = 5


@dataclass(frozen=True)
class ReportedQuarter:
    """One Fiscal Quarter, with the 8-Ks that may hold its Earnings Release, its 10-Q or 10-K,
    or both."""

    name: FiscalQuarter
    period_end: date
    # The 10-Q or 10-K for the quarter, once filed. Until then period_end is an estimate.
    periodic: ListedFiling | None
    candidates: list[ListedFiling]  # Oldest first.
    # The amendments and the 8-Ks without Item 2.02 filed from the quarter's end until just
    # after its 10-Q or 10-K, oldest first: looked at only when no candidate is the release.
    others: list[ListedFiling]

    def merit(self, announcement: Announcement) -> tuple[Rank, int]:
        """The announcement's rank, and what decides between two of the same: more is better."""
        accession = announcement.accession_number
        filing = next((f for f in self.candidates if f.accession_number == accession), None)
        if filing is not None:
            return self.merit_of(filing, announcement.release_text)
        if self.periodic is not None and self.periodic.accession_number == accession:
            return Rank.PERIODIC, 0
        if any(f.accession_number == accession for f in self.others):
            return Rank.OTHER, 0
        # A full release stays even when the SEC's listing no longer reaches back to it.
        full = has_statements(announcement.release_text)
        return (Rank.STATEMENTS if full else Rank.UNSUPPORTED), 0

    def merit_of(self, filing: ListedFiling, text: str) -> tuple[Rank, int]:
        """The same for one of the candidates and its text. A full one filed long after the 10-Q
        or 10-K is a recast or an outlook, not the release."""
        periodic = self.periodic
        days_after = (filing.filed_on - periodic.filed_on).days if periodic else None
        in_time = days_after is None or days_after <= SAME_REPORT.days
        if in_time and has_statements(text):
            return Rank.STATEMENTS, 0
        if in_time and is_full_length(text):
            closeness = filing.filed_on.toordinal() if days_after is None else -abs(days_after)
            return Rank.LONG, closeness
        if self.vouches_for(filing):
            return Rank.WORDS, 0
        return Rank.UNSUPPORTED, 0

    def vouches_for(self, filing: ListedFiling) -> bool:
        """Whether an 8-K without statements is this quarter's release: only when the 10-Q or
        10-K followed at once. Earlier it may be an estimate, later an outlook."""
        return self.periodic is not None and (
            timedelta(0) <= self.periodic.filed_on - filing.filed_on <= SAME_REPORT
        )

    def describe(self, announcement: Announcement, refused: list[str]) -> str:
        """The quarter's name; for one without a release also the Filings `refused` as such, and
        for a release from another Filing than usual that one, for a person to look at."""
        accession = announcement.accession_number
        other = next((f for f in self.others if f.accession_number == accession), None)
        if other is not None:
            at = announcement.announced_at.astimezone(EASTERN)
            return (
                f"{self.name} (from {other.form} {accession} of {other.filed_on}, "
                f"announced {at:%Y-%m-%d %H:%M} ET)"
            )
        if announcement.release_text or self.periodic is None:
            return self.name
        looked = f"; looked at {', '.join(refused)}" if refused else ""
        return f"{self.name} (no release, dated by its {self.periodic.form}{looked})"


def reported_quarters(
    listing: Listing, read: Callable[[ListedFiling], str]
) -> list[ReportedQuarter]:
    """The quarters the Company's 8-Ks, 10-Qs and 10-Ks report, newest first. `read`
    gives an 8-K's release, for one that may speak of either of two quarters. Raises
    IngestionFailure when no 10-Q or 10-K tells when its quarters end."""
    results = [f for f in listing.filings if f.form == "8-K" and RESULTS_ITEM in f.items]
    others = [f for f in listing.filings if f.form in ("8-K", "8-K/A") and f not in results]
    periodic: dict[date, ListedFiling] = {}
    for filing in listing.filings:
        if filing.form in ("10-Q", TEN_K) and filing.report_date is not None:
            periodic.setdefault(filing.report_date, filing)
    if not results and not periodic:
        return []
    if not periodic:
        raise IngestionFailure("the SEC lists no 10-Q or 10-K to tell when its quarters end")
    year_ends = [end for end, filing in periodic.items() if filing.form == TEN_K]
    if not year_ends:
        if listing.fiscal_year_end is None:
            raise IngestionFailure("the SEC does not say when its Fiscal Year ends")
        year_ends = [_year_end_before(min(periodic), listing.fiscal_year_end)]
    ends = _quarter_ends(sorted(periodic), until=listing.filings[-1].filed_on)
    candidates: dict[date, list[ListedFiling]] = {}
    for filing in results:
        end = _quarter_of(filing, periodic, ends, read)
        if end is not None:
            candidates.setdefault(end, []).append(filing)
    # Quarters that only another 8-K may report so far, while their 10-Q or 10-K is awaited.
    awaited = {
        ends[position - 1]
        for f in others
        if (position := bisect_right(ends, f.filed_on - MIN_LAG))
        and ends[position - 1] > max(periodic)
    }
    return [
        ReportedQuarter(
            name_quarter(end, year_ends),
            end,
            periodic.get(end),
            candidates.get(end, []),
            [f for f in others if _is_near(f, end, periodic.get(end))],
        )
        for end in sorted({*candidates, *periodic, *awaited}, reverse=True)
    ]


def _is_near(filing: ListedFiling, period_end: date, periodic: ListedFiling | None) -> bool:
    """Whether an 8-K was filed while a quarter's results were due."""
    until = periodic.filed_on + SAME_REPORT if periodic else date.max
    return period_end + MIN_LAG <= filing.filed_on <= until


def _quarter_of(
    results: ListedFiling,
    periodic: dict[date, ListedFiling],
    ends: list[date],
    read: Callable[[ListedFiling], str],
) -> date | None:
    """The end of the quarter an 8-K speaks of: the last one that had ended, unless a late 10-Q
    or 10-K for an earlier one was filed with it and the release names that one more often.
    None when it is before every known quarter."""
    position = bisect_right(ends, results.filed_on - MIN_LAG)
    if not position:
        return None
    latest = ends[position - 1]
    late = [
        end
        for end, report in periodic.items()
        if end < latest and abs(report.filed_on - results.filed_on) <= SAME_REPORT
    ]
    if not late:
        return latest
    text = read(results)
    return max([*late, latest], key=lambda end: (_stated_near(text, end).total(), end))


def _year_end_before(period_end: date, month_day: str) -> date:
    """The last day named `month_day` (MMDD) up to `period_end`. Good to a few days, enough to
    count quarters from: the 28th stands in for later days, which not every month has."""
    month, day = int(month_day[:2]), min(int(month_day[2:]), 28)
    end = date(period_end.year, month, day)
    return end if end <= period_end else end.replace(year=end.year - 1)


def _quarter_ends(known: list[date], *, until: date) -> list[date]:
    """`known`, with the quarters between and after them that have no 10-Q or 10-K."""
    # A year of 52 or 53 weeks ends on a weekday, not a date; it may still hit a month's end.
    by_month = all(_is_month_end(end) for end in known)
    ends = known[:1]
    for following in [*known[1:], None]:
        while True:
            expected = _next_end(ends[-1], by_month)
            if following is None:
                if expected > until:
                    break
            elif (following - ends[-1]).days <= MAX_QUARTER_DAYS:
                break
            ends.append(expected)
        if following is not None:
            ends.append(following)
    return ends


def _is_month_end(day: date) -> bool:
    return (day + timedelta(days=1)).day == 1


def _next_end(end: date, by_month: bool) -> date:
    if not by_month:
        return end + timedelta(days=QUARTER_DAYS)
    # The last day of the third month on: 100 days from a month's end are within the fourth.
    return (end + timedelta(days=100)).replace(day=1) - timedelta(days=1)


def name_quarter(period_end: date, year_ends: Iterable[date]) -> FiscalQuarter:
    """The Fiscal Quarter as the Company names it, counted in quarters from the nearest known
    end of a Fiscal Year. Counting keeps 52/53-week years right, whose ends move between
    months. Assumes a Fiscal Year is named after the year it ends in, as every Company in
    the groups do."""
    year_end = min(year_ends, key=lambda end: abs(period_end - end))
    count = round((period_end - year_end).days / QUARTER_DAYS)
    # One that ends in the first days of January is still the year before's.
    year = (year_end - timedelta(days=7)).year + (count - 1) // 4 + 1
    return f"{year}Q{(count - 1) % 4 + 1}"


# --- The release within its Filing


@dataclass(frozen=True)
class _Release:
    filing: ListedFiling
    announced_at: datetime
    text: str


@dataclass(frozen=True)
class _Found:
    announcement: Announcement | None
    refused: list[str]  # Each Filing near the 10-Q or 10-K that is not the release, and why.


def _announcement(sec: httpx.Client, company: Company, quarter: ReportedQuarter) -> _Found:
    """The quarter's Earnings Release, or None while there are only preliminary results. A
    quarter with a 10-Q or 10-K but no release is announced by that, with no release text.

    Preliminary results, a repeated outlook and a correction come under Item 2.02 too. The
    release is the first 8-K with financial statements: that is when the results became
    public, whatever was corrected later. Next best is one as long as a release: the closest
    to the 10-Q or 10-K, or the latest before that is filed. A short one must have the 10-Q
    or 10-K right behind it. Only when none of them is the release are the other 8-Ks and the
    amendments looked at, so that an amendment never replaces the original."""
    refused: list[str] = []
    releases: list[_Release] = []
    unreadable: list[ListedFiling] = []
    missing: _NoRelease | None = None
    for filing in quarter.candidates:
        try:
            release = _release(sec, company.cik, filing)
        except _NoRelease as error:
            missing = error
            unreadable.append(filing)
            continue
        releases.append(release)
        if quarter.merit_of(filing, release.text)[0] is Rank.STATEMENTS:
            break
    else:
        merits = [(quarter.merit_of(r.filing, r.text), r) for r in releases]
        best = max((merit for merit, _ in merits), default=(Rank.UNSUPPORTED, 0))
        periodic = quarter.periodic
        if best[0] > Rank.PERIODIC:
            equals = [release for merit, release in merits if merit == best]
            # The last short one before the 10-Q, but the first of two letters around it.
            release = equals[-1] if best[0] is Rank.WORDS else equals[0]
        else:
            dated = None
            if periodic is not None:
                dated = _Release(periodic, _index(sec, company.cik, periodic).accepted_at, "")
                read = {r.filing for r in releases}
                refused = [
                    _refusal(f, _NO_STATEMENTS if f in read else _NO_EXHIBIT)
                    for f in quarter.candidates
                    if _is_near(f, quarter.period_end, periodic)
                ]
            other, reasons = _other_release(sec, company, quarter, dated)
            refused += reasons
            if other is not None and other.filing.form == "8-K/A":
                # It brings the exhibit its original lacked, which announced the results.
                before = [f for f in unreadable if f.filed_on <= other.filing.filed_on]
                if before:
                    original = _index(sec, company.cik, before[-1]).accepted_at
                    other = replace(other, announced_at=min(original, other.announced_at))
            if other is None and dated is None and not releases and missing is not None:
                raise missing
            release = other or dated
            if release is None:
                return _Found(None, refused)
    period_end = quarter.period_end
    if quarter.periodic is None:
        period_end = stated_period_end(release.text, period_end)
    announcement = Announcement(
        ticker=company.ticker,
        fiscal_quarter=quarter.name,
        period_end=period_end,
        announced_at=release.announced_at,
        accession_number=release.filing.accession_number,
        release_text=release.text,
    )
    return _Found(announcement, refused)


_NO_EXHIBIT = "no readable Exhibit 99"
_NO_STATEMENTS = "Exhibit 99 holds no financial statements"
_NOT_ITS_REPORT = "Exhibit 99 does not open as a report of its results"


def _refusal(filing: ListedFiling, reason: str) -> str:
    return f"{filing.form} {filing.accession_number} of {filing.filed_on}: {reason}"


def _other_release(
    sec: httpx.Client, company: Company, quarter: ReportedQuarter, dated: _Release | None
) -> tuple[_Release | None, list[str]]:
    """The first of the quarter's other 8-Ks that is its Earnings Release after all, and why
    those before it are not. `dated` is its 10-Q or 10-K: results that came on a later day
    were public already."""
    refused: list[str] = []
    short_named: list[tuple[_Index, _Release]] = []
    for filing in quarter.others:
        index = _index(sec, company.cik, filing)
        if dated and index.accepted_at.date() > dated.announced_at.date():
            refused.append(_refusal(filing, f"filed after the {dated.filing.form}"))
            continue
        reason = _NO_EXHIBIT
        # Each exhibit by itself: a merger's 8-K has the news in one, and in another the
        # statements of the Company that was bought.
        for name in index.press_exhibits:
            text = release_text(_document(sec, company.cik, filing, name))
            problem = _not_the_results(text, company, quarter.period_end) if text else _NO_EXHIBIT
            if problem is None:
                return _Release(filing, index.accepted_at, text), refused
            if reason in (_NO_EXHIBIT, _NO_STATEMENTS):
                reason = problem
            if (
                problem == _NOT_ITS_REPORT
                and _reports_under_a_short_name(text[:OPENING_LENGTH], company)
                and _another_quarter(text, quarter.period_end) is None
            ):
                short_named.append((index, _Release(filing, index.accepted_at, text)))
        refused.append(_refusal(filing, reason))
    # Weaker evidence, so only when no Filing names the Company as the SEC does.
    without_results: set[ListedFiling] = set()
    for index, release in short_named:
        if release.filing in without_results:
            continue
        if _is_under_results_item(sec, company.cik, release.filing, index):
            return release, refused
        without_results.add(release.filing)
    return None, refused


def _not_the_results(text: str, company: Company, period_end: date) -> str | None:
    """Why the text of an 8-K that does not say it reports results is not the Earnings Release
    of the quarter, or None if it is. Statements alone prove little here: those of a Company
    that was bought, or of a merger's two sides together, come in an 8-K too."""
    if not (has_statements(text) or (_has_balance_sheet(text) and is_full_length(text))):
        return _NO_STATEMENTS
    opening = text[:OPENING_LENGTH]
    if _PRELIMINARY.search(opening) or _EXPECTED.search(opening):
        return "Exhibit 99 holds only preliminary results"
    if not _reports_results(opening, company):
        return _NOT_ITS_REPORT
    return _another_quarter(text, period_end)


def _another_quarter(text: str, period_end: date) -> str | None:
    named = _stated_near(text, period_end).total()
    quarter = timedelta(days=QUARTER_DAYS)
    # The quarter before may be a column of the same tables, as often as the quarter itself.
    if (
        named < _stated_near(text, period_end - quarter).total()
        or named <= _stated_near(text, period_end + quarter).total()
    ):
        return "Exhibit 99 is about another quarter"
    return None


_RESULTS_HEADING = re.compile(
    rf"^Item {re.escape(RESULTS_ITEM)}(?!\d)", re.IGNORECASE | re.MULTILINE
)


def _is_under_results_item(
    sec: httpx.Client, cik: int, filing: ListedFiling, index: _Index
) -> bool:
    """Whether the Filing reports the Company's own results. Its text decides when the SEC's
    listing has no Item 2.02: the listing left it out for Guidewire's 8-K of September 2026."""
    return RESULTS_ITEM in filing.items or any(
        _RESULTS_HEADING.search(release_text(_document(sec, cik, filing, name)))
        for name in index.main_documents
    )


# Words a Company uses for its own results and their period, and for nothing else.
_OWN_WORDS = (
    r"(?:(?:its|the|a|and|of|for|in|strong|solid|record|unaudited|consolidated|financial|fiscal"
    r"|operating|operations|business|first|second|third|fourth|full|half|quarter(?:ly)?|years?"
    r"|annual|months?|three|six|nine|twelve|ended|FY|Q[1-4]|\d+(?:st|nd|rd|th)?)\b[\s,-]*)*"
)
# "Reports Third Quarter Fiscal 2026 Financial Results", "announced results for the quarter".
_REPORTS = r"\b(?:reports|reported|announces|announced|releases|released)\b"
_ANY_REPORT = re.compile(rf"{_REPORTS}(?=.{{0,200}}?\bresults\b)", re.IGNORECASE | re.DOTALL)
_OWN_REPORT = re.compile(
    rf"{_REPORTS}\s+(?P<before>{_OWN_WORDS})results\b\s*+(?P<after>(?>{_OWN_WORDS}))(?!from\b|at\b|by\b)",
    re.IGNORECASE,
)
_PERIOD = re.compile(r"\b(?:quarter|year|half|annual|months|Q[1-4])\b", re.IGNORECASE)
# "results of" and "results for its" go on with someone else's name.
_UNFINISHED = re.compile(r"\b(?:of|for|in|its|the|a)[\s,-]*$", re.IGNORECASE)
_EXPECTED = re.compile(
    rf"\b(?:expected|anticipated|projected|estimated)\s+{_OWN_WORDS}results\b", re.IGNORECASE
)
_LEGAL_ENDING = (
    r"(?:inc|incorporated|corp|corporation|company|co|ltd|limited|plc|pbc|llc|ag|n\.?v"
    r"|holdings?|group)\b\.?"
)


# Up to this many letters a name may be a word in small letters: "ON", but not "on".
SHORT_WORD = 3


def _reports_results(opening: str, company: Company) -> bool:
    """Whether the first who "reports third quarter results" in the opening is the Company
    itself. A Company that was bought names its owner there too, so anything unclear is a no."""
    start = _own_report_start(opening)
    if start is None:
        return False
    # "INTEL CORP", "QUALCOMM INC/DE", "Credo Technology Group Holding Ltd".
    name = re.sub(r"\s*(?:/\w+/?|\(.*\))$", "", company.name)
    name = re.sub(rf"(?:[\s,]+{_LEGAL_ENDING})+$", "", name, flags=re.IGNORECASE)
    names = rf"(?i:{re.escape(name)})|{re.escape(company.ticker)}"
    subject = re.compile(
        # At the start of its line, or after "San Jose, Calif. (December 1, 2025) - ".
        rf"^(?:[^\n]{{0,200}}\b20\d\d\b[^\n]{{0,60}}?[-–—]\s*)?(?:{names})"
        rf"(?i:[\s,]+{_LEGAL_ENDING})*(?:\s*\([^)\n]*\))*"
        # The Company often describes itself: ", a maker of chips, today reported".
        r"(?:,\s+(?:an?|the)\b[^\n]*,)?(?:,?\s+today,?)?\s+$",
        re.MULTILINE,
    )
    return subject.search(opening[:start]) is not None


def _reports_under_a_short_name(opening: str, company: Company) -> bool:
    """The same with only the first word of the name, or the ticker as in "(NYSE: GWRE)",
    somewhere before the verb: "Guidewire Announces" for Guidewire Software, Inc. It takes a
    Filing under Item 2.02 to count, as a Company that was bought may mention its owner there."""
    start = _own_report_start(opening)
    first_word = company.name.split()[0].strip(",.")
    any_case = "(?i:" if len(first_word) > SHORT_WORD else "(?:"
    names = rf"\b{any_case}{re.escape(first_word)})\b|:\s*{re.escape(company.ticker)}\b"
    return start is not None and re.search(names, opening[:start]) is not None


def _own_report_start(opening: str) -> int | None:
    """Where the opening first "reports third quarter results", if those are someone's own."""
    first = _ANY_REPORT.search(opening)
    own = _OWN_REPORT.match(opening, first.start()) if first else None
    if (
        own is None
        or _PERIOD.search(own["before"] + own["after"]) is None
        or _UNFINISHED.search(own["after"])
    ):
        return None
    return own.start()


class _NoRelease(IngestionFailure):
    """An 8-K has no press release attached."""


def _document(sec: httpx.Client, cik: int, filing: ListedFiling, name: str) -> str:
    folder = filing.accession_number.replace("-", "")
    return get_text(sec, FILING_DOCUMENT_URL.format(cik=cik, folder=folder, document=name))


@dataclass(frozen=True)
class _Index:
    accepted_at: datetime
    press_exhibits: list[str]
    main_documents: list[str]  # The 8-K itself, without its exhibits.


def _index(sec: httpx.Client, cik: int, filing: ListedFiling) -> _Index:
    accession = filing.accession_number
    page = _FilingIndex.read(_document(sec, cik, filing, f"{accession}-index.htm"))
    # The time as this page shows it, in US Eastern time. The listing's acceptanceDateTime
    # should be the same moment in UTC, but was seen 4 or 5 hours late for some Companies in
    # October 2026, which moves an evening's release to the next day.
    if page.accepted is None:
        raise IngestionFailure(
            f"the SEC's index of {filing.form} {accession} has no acceptance time"
        )
    main = [name for kind, name in page.documents if kind == filing.form]
    return _Index(page.accepted, page.press_exhibits(), main)


def _release(sec: httpx.Client, cik: int, filing: ListedFiling) -> _Release:
    index = _index(sec, cik, filing)
    texts: list[str] = []
    for name in index.press_exhibits:
        texts.append(release_text(_document(sec, cik, filing, name)))
        if has_statements(texts[-1]) or is_full_length(texts[-1]):
            # A short 99.1 may only point to the shareholder letter or tables in 99.2.
            return _Release(filing, index.accepted_at, "\n\n".join(filter(None, texts)))
    text = next(filter(None, texts), None)
    if text is None:
        raise _NoRelease(f"8-K {filing.accession_number} has no readable Exhibit 99")
    return _Release(filing, index.accepted_at, text)


# A heading: capitalised wherever it stands in its line, or in small letters at the start.
_START = r"^(?i:(?:(?:condensed|consolidated|unaudited|interim) )*)"
_INCOME = r"(?i:tatements? of (?:\w+ ){0,3}(?:operations|income|earnings|loss))\b"
_POSITION = r"(?i:tatements? of (?:\w+ ){0,3}(?:position|condition))\b"
_BALANCE_SHEET = re.compile(rf"(?:\bB|{_START}b)(?i:alance sheets?)\b|(?:\bS|{_START}s){_POSITION}")
_INCOME_STATEMENT = re.compile(
    rf"(?:\bS|{_START}s){_INCOME}|(?:\bI|{_START}i)(?i:ncome statements?)\b"
)
# "Chipco Inc. and Subsidiaries Condensed Consolidated ... (in millions, except ...)".
HEADING_MAX_WORDS = 30
FULL_RELEASE_LENGTH = 10_000
FULL_RELEASE_RESULTS = 4
_RESULT = re.compile(
    r"\bnet (?:income|loss|earnings|\(loss\))|\b(?:loss|earnings|income) per (?:\w+ )?share",
    re.IGNORECASE,
)


def has_statements(text: str) -> bool:
    """Whether the text holds the financial statements, not only words about them."""
    return _has_balance_sheet(text) and any(map(_INCOME_STATEMENT.search, _headings(text)))


def _has_balance_sheet(text: str) -> bool:
    """Enough for a text that is_full_length: some Companies head their income statement
    "Summary of Results"."""
    return any(map(_BALANCE_SHEET.search, _headings(text)))


def _headings(text: str) -> list[str]:
    return [
        line
        for line in text.splitlines()
        if not line.endswith((".", ",", ";", "!", "?")) and len(line.split()) <= HEADING_MAX_WORDS
    ]


OPENING_LENGTH = 1_500
_RESULT_WORD = r"(?:results|revenues?|earnings|(?:income|loss)(?:es)?|financial)\b"
# "preliminary third quarter results", "our results for the quarter are preliminary".
_PRELIMINARY = re.compile(
    rf"\b(?:preliminary|estimated)\b[^.;\n]{{0,60}}?\b{_RESULT_WORD}"
    rf"|\b{_RESULT_WORD}[^.;\n]{{0,60}}?\b(?:is|are)\s(?:\w+\s)?(?:preliminary|estimate[sd]?)\b",
    re.IGNORECASE,
)


def is_full_length(text: str) -> bool:
    """Whether the text is as long and as full of results as an Earnings Release, such as a
    shareholder letter or one with unusual headings, and does not open as an estimate.

    Thirteen of the ninety Companies had no headings has_statements knows. All but one of 434
    real releases were 13,000 characters or longer and named their profit or loss at least
    four times. An 8-K about a financing may be long too, so this is weaker evidence."""
    return (
        len(text) >= FULL_RELEASE_LENGTH
        and len(_RESULT.findall(text)) >= FULL_RELEASE_RESULTS
        and not _PRELIMINARY.search(text[:OPENING_LENGTH])
    )


# On one line only: a header's second row, "2026 2025", does not belong to one date.
_DAY = re.compile(
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? (\d{1,2}),? (20\d\d)\b",
    re.IGNORECASE,
)


def stated_period_end(text: str, expected: date) -> date:
    """The day near `expected` the release names most often, or `expected` if it names none."""
    days = _stated_near(text, expected)
    return days.most_common(1)[0][0] if days else expected


def _stated_near(text: str, expected: date) -> Counter[date]:
    """The days near `expected` the text names, each with how often."""
    days: Counter[date] = Counter()
    for month, day, year in _DAY.findall(text):
        try:
            stated = datetime.strptime(f"{month} {day} {year}", "%b %d %Y").date()
        except ValueError:  # Such as June 31.
            continue
        if abs((stated - expected).days) <= PERIOD_END_MARGIN:
            days[stated] += 1
    return days


# --- Reading the SEC's HTML

_PRESS_EXHIBIT = re.compile(r"EX-99(?:\.0*(\d+))?", re.IGNORECASE)


class _FilingIndex(HTMLParser):
    """A Filing's index page: when the SEC accepted it, and its documents with their types.
    The folder's index.json has neither."""

    def __init__(self) -> None:
        super().__init__()
        self.accepted: datetime | None = None
        self.documents: list[tuple[str, str]] = []  # Type and file name.
        self._text = ""
        self._label = ""
        self._cells: list[str] = []
        self._link = ""

    @classmethod
    def read(cls, html: str) -> _FilingIndex:
        index = cls()
        index.feed(html)
        index.close()
        return index

    def press_exhibits(self) -> list[str]:
        """The file names of the Exhibits 99, 99.1 first."""
        found = [
            (int(match[1] or 1), name)
            for kind, name in self.documents
            if (match := _PRESS_EXHIBIT.fullmatch(kind))
            and name.lower().endswith((".htm", ".html"))
        ]
        return [name for _, name in sorted(found, key=lambda exhibit: exhibit[0])]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._cells, self._link = [], ""
        elif tag in ("td", "div"):
            self._text = ""
        elif tag == "a":
            self._link = dict(attrs).get("href") or ""

    def handle_data(self, data: str) -> None:
        self._text += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "td":
            self._cells.append(self._text.strip())
        elif tag == "div":
            self._read_field(self._text.strip())
            self._text = ""
        # Columns: Seq, Description, Document, Type, Size.
        elif tag == "tr" and len(self._cells) == 5 and self._link:
            self.documents.append((self._cells[3], self._link.rsplit("/", 1)[-1]))

    def _read_field(self, text: str) -> None:
        if self._label == "Accepted" and self.accepted is None:
            try:
                self.accepted = datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=EASTERN)
            except ValueError:
                pass
        self._label = text


def release_text(html: str) -> str:
    """The release's visible text: a blank line between paragraphs, a table row on one line."""
    parser = _ReleaseText()
    parser.feed(html)
    parser.close()
    return "".join(parser.parts).strip()


_BLOCKS = {"p", "div", "li", "br", "hr", "table", "h1", "h2", "h3", "h4", "h5", "h6"}
_VOID = {"br", "img", "hr", "meta", "link", "input", "col", "area", "base", "wbr"}
_BULLETS = {"•", "●", "▪", "◦", "·", "-", "–"}
_UNSEEN = {"head", "title", "script", "style"}


class _ReleaseText(HTMLParser):
    """Unlike the 10-K's reader (stock_agent.passages), keeps a table row together and its
    cells apart, skips the SEC's header before the HTML, and survives unclosed tags."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._text: list[str] = []
        self._open: list[tuple[str, bool]] = []  # Each open element, and whether it is hidden.
        self._in_row: list[bool] = []  # For each open table, whether a row of it is open.

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("html", "body"):
            # <DOCUMENT><TYPE>EX-99.1... comes before the exhibit itself.
            self._text, self._open = [], []
        self._close_implied(tag)
        self._break(tag)
        if tag == "table":
            self._in_row.append(False)
        elif tag == "tr" and self._in_row:
            self._in_row[-1] = True
        if tag not in _VOID:
            style = (dict(attrs).get("style") or "").replace(" ", "").lower()
            self._open.append((tag, tag in _UNSEEN or "display:none" in style))

    def handle_endtag(self, tag: str) -> None:
        if tag == "table" and self._in_row:
            self._in_row.pop()
        self._break(tag)
        if tag == "tr" and self._in_row:
            self._in_row[-1] = False
        if any(tag == name for name, _ in self._open):
            while self._open.pop()[0] != tag:
                pass

    def handle_data(self, data: str) -> None:
        if not any(hidden for _, hidden in self._open):
            self._text.append(data)

    def close(self) -> None:
        super().close()
        self._flush("\n\n")

    def _close_implied(self, tag: str) -> None:
        """End what `tag` ends without an end tag, as a browser does: a paragraph by the next
        block, a cell or row by the next one."""
        ended = {"td": {"td", "th"}, "th": {"td", "th"}, "tr": {"tr"}}.get(tag)
        if ended is None and tag in _BLOCKS - {"br"}:
            ended = {"p"}
        for position in range(len(self._open) - 1, -1, -1):
            name = self._open[position][0]
            if name in (ended or ()):
                del self._open[position:]
                return
            if name == "table" or (ended == {"p"} and name in ("td", "th")):
                return

    def _break(self, tag: str) -> None:
        if tag == "tr":
            self._flush("\n")
        elif tag == "table" and not any(self._in_row):
            self._flush("\n\n")
            if self.parts:
                self.parts.append("\n")
        elif tag in ("td", "th") or (tag in _BLOCKS and any(self._in_row)):
            self._text.append(" ")
        elif tag in _BLOCKS:
            self._flush("\n\n")

    def _flush(self, end: str) -> None:
        text = " ".join("".join(self._text).replace("\u200b", "").split())
        self._text = []
        if text:
            # "$ 1,234" and "(56 )" are one number spread over cells.
            text = re.sub(r"\$ (?=[\d(])", "$", text)
            # A bullet often sits in a block of its own, before the words it belongs to.
            end = " " if text in _BULLETS else end
            self.parts.append(re.sub(r"(?<=\d) (?=[)%])", "", text) + end)
