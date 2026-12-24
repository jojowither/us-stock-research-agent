"""signals-ingest-announcements: copy each Company's latest Earnings Releases from the SEC."""

import argparse
import re
import sys
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

import httpx
import psycopg
from pydantic import BaseModel, ValidationError, field_validator

from earnings_signals import store
from earnings_signals.calls import Announcement, FiscalQuarter
from earnings_signals.settings import AnnouncementIngestSettings
from earnings_signals.universe import Group, companies, group_of
from stock_agent import db
from stock_agent.db import Company
from stock_agent.error_text import first_line
from stock_agent.filings import FILING_DOCUMENT_URL, SUBMISSIONS_URL, TEN_K, RecentFilings
from stock_agent.ingestion import (
    SEC_REQUEST_GAP,
    IngestionFailure,
    _companies_by_ticker,
    _find,
    _get_json,
    _get_text,
    _Spacer,
)
from stock_agent.passing import database_passes
from stock_agent.settings import explain

OLDER_FILINGS_URL = "https://data.sec.gov/submissions/{name}"
RESULTS_ITEM = "2.02"  # Results of Operations and Financial Condition.
QUARTERS = 5
# Five quarters of releases reach back at most about 15 months.
LISTING_DAYS = 500
QUARTER_DAYS = 91
# No Company closes its books within a week of the quarter's end, so an 8-K that early
# speaks of the quarter before, or is an estimate.
MIN_LAG = timedelta(days=7)
# Between a 14-week quarter (98 days) and two quarters.
MAX_QUARTER_DAYS = 120
# A 53rd week moves a quarter's end by up to a week from 13 weeks after the last one.
PERIOD_END_MARGIN = 8

EASTERN = ZoneInfo("America/New_York")


def main(
    argv: list[str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    request_gap: float = SEC_REQUEST_GAP,
) -> int:
    """Ingest the given Companies' Earnings Releases. Tests serve the SEC's answers through
    `transport`."""
    parser = argparse.ArgumentParser(
        prog="signals-ingest-announcements",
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
        settings = AnnouncementIngestSettings()
    except ValidationError as error:
        for problem in error.errors():
            _complain(explain(problem))
        return 2
    try:
        conn = db.connect(settings.database_url)
    except db.DatabaseUnreachable as error:
        _complain(error)
        return 2
    # Each release is kept as it is stored: a run takes minutes, and may be interrupted.
    conn.autocommit = True

    headers = {"User-Agent": settings.sec_user_agent}
    hooks = {"request": [_Spacer(request_gap)]}
    with (
        conn,
        httpx.Client(headers=headers, transport=transport, timeout=30, event_hooks=hooks) as sec,
    ):
        try:
            store.apply_schema(conn)
        except psycopg.Error as error:
            _complain(f"the database refused the schema ({first_line(error)})")
            return 2
        try:
            listed = _companies_by_ticker(sec)
        except IngestionFailure as error:
            _complain(f"{error} for its tickers file, so nothing was ingested")
            return 1
        failed = False
        for ticker in args.tickers or [t for group in Group for t in companies(group)]:
            try:
                outcome = _ingest(sec, conn, _company(listed, ticker))
            except IngestionFailure as error:
                _complain(f"{ticker}: {error}")
                failed = True
                continue
            print(f"{ticker}: {outcome.describe()}")
            for failure in outcome.failures:
                _complain(f"{ticker}: {failure}")
                failed = True
    return 1 if failed else 0


def _complain(problem: object) -> None:
    print(f"signals-ingest-announcements: {problem}", file=sys.stderr)


@dataclass
class _Outcome:
    """What happened to each of one Company's latest quarters."""

    stored: list[FiscalQuarter]
    kept: list[FiscalQuarter]
    preliminary: list[FiscalQuarter]
    failures: list[str]

    def describe(self) -> str:
        parts = [f"stored {', '.join(self.stored) or 'nothing new'}"]
        if self.kept:
            parts.append(f"already had {', '.join(self.kept)}")
        if self.preliminary:
            parts.append(f"only preliminary results yet for {', '.join(self.preliminary)}")
        return "; ".join(parts)


def _company(listed: dict[str, Company], ticker: str) -> Company:
    company = _find(listed, ticker)
    if group_of(company.ticker if company else ticker) is None:
        raise IngestionFailure("not in the Validation or Watch Group")
    if company is None:
        raise IngestionFailure("no SEC Company has this ticker")
    return company


def _ingest(sec: httpx.Client, conn: psycopg.Connection, company: Company) -> _Outcome:
    """Store the releases of the Company's latest quarters that are not stored yet. One
    quarter's failure leaves the others; raises IngestionFailure when none can be read."""
    try:
        store.add_company(conn, company)
        known = {a.fiscal_quarter for a in store.find_announcements(conn, company.ticker)}
    except psycopg.Error as error:
        raise _database_failure("could not look up its releases", error) from error
    listing = _listing(sec, company.cik)
    quarters = reported_quarters(listing)
    if not quarters:
        raise IngestionFailure("the SEC lists no 8-K with quarterly results for it")
    outcome = _Outcome([], [], [], [])
    for quarter in quarters:
        if len(outcome.stored) + len(outcome.kept) + len(outcome.failures) == QUARTERS:
            break
        if quarter.name in known:
            outcome.kept.append(quarter.name)
            continue
        try:
            announcement = _announcement(sec, company, quarter)
            if announcement is None:
                outcome.preliminary.append(quarter.name)
                continue
            store.save_announcement(conn, company.cik, announcement)
        except IngestionFailure as error:
            outcome.failures.append(f"{quarter.name}: {error}")
        except psycopg.Error as error:
            failure = _database_failure("refused its release", error)
            outcome.failures.append(f"{quarter.name}: {failure}")
        else:
            outcome.stored.append(quarter.name)
    return outcome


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
    submissions = _get_json(sec, SUBMISSIONS_URL.format(cik=cik))
    try:
        parsed = _Submissions.model_validate(submissions)
        filings = _rows(parsed.filings.recent)
        since = max((f.filed_on for f in filings), default=date.max) - timedelta(days=LISTING_DAYS)
        # The main file holds a year or 1,000 Filings, whichever is more: too short for a
        # Company whose insiders file often.
        for older in sorted(parsed.filings.files, key=lambda f: f.filingTo, reverse=True):
            if older.filingTo < since or min(f.filed_on for f in filings) <= since:
                break
            page = _get_json(sec, OLDER_FILINGS_URL.format(name=older.name))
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


@dataclass(frozen=True)
class ReportedQuarter:
    """One Fiscal Quarter and the 8-Ks that may hold its Earnings Release."""

    name: FiscalQuarter
    period_end: date
    # The 10-Q or 10-K for the quarter, once filed. Until then period_end is an estimate.
    periodic: ListedFiling | None
    candidates: list[ListedFiling]  # Oldest first.


def reported_quarters(listing: Listing) -> list[ReportedQuarter]:
    """The quarters the Company's 8-Ks report results for, newest first. Raises
    IngestionFailure when no 10-Q or 10-K tells when its quarters end."""
    results = [f for f in listing.filings if f.form == "8-K" and RESULTS_ITEM in f.items]
    if not results:
        return []
    periodic: dict[date, ListedFiling] = {}
    for filing in listing.filings:
        if filing.form in ("10-Q", TEN_K) and filing.report_date is not None:
            periodic.setdefault(filing.report_date, filing)
    if not periodic:
        raise IngestionFailure("the SEC lists no 10-Q or 10-K to tell when its quarters end")
    year_ends = [end for end, filing in periodic.items() if filing.form == TEN_K]
    if not year_ends:
        if listing.fiscal_year_end is None:
            raise IngestionFailure("the SEC does not say when its Fiscal Year ends")
        year_ends = [_year_end_before(min(periodic), listing.fiscal_year_end)]
    ends = _quarter_ends(sorted(periodic), until=results[-1].filed_on)
    candidates: dict[date, list[ListedFiling]] = {}
    for filing in results:
        # A release speaks of the last quarter that had ended.
        position = bisect_right(ends, filing.filed_on - MIN_LAG)
        if position:
            candidates.setdefault(ends[position - 1], []).append(filing)
    return [
        ReportedQuarter(name_quarter(end, year_ends), end, periodic.get(end), candidates[end])
        for end in sorted(candidates, reverse=True)
    ]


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
    the universe does."""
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


def _announcement(
    sec: httpx.Client, company: Company, quarter: ReportedQuarter
) -> Announcement | None:
    """The quarter's Earnings Release, or None while there are only preliminary results.

    Preliminary results, a repeated outlook and a correction come under Item 2.02 too. The
    release is the first 8-K with financial statements: that is when the results became
    public, whatever was corrected later. A release that has none is recognised by its
    10-Q or 10-K, which is filed closest to it."""
    releases: list[_Release] = []
    missing: IngestionFailure | None = None
    for filing in quarter.candidates:
        try:
            release = _release(sec, company.cik, filing)
        except _NoRelease as error:
            missing = error
            continue
        releases.append(release)
        if _has_statements(release.text):
            break
    else:
        periodic = quarter.periodic
        if not releases and missing is not None:
            raise missing
        if periodic is None:
            return None
        release = min(releases, key=lambda r: abs(r.filing.filed_on - periodic.filed_on))
    period_end = quarter.period_end
    if quarter.periodic is None:
        period_end = stated_period_end(release.text, period_end)
    return Announcement(
        ticker=company.ticker,
        fiscal_quarter=quarter.name,
        period_end=period_end,
        announced_at=release.announced_at,
        accession_number=release.filing.accession_number,
        release_text=release.text,
    )


class _NoRelease(IngestionFailure):
    """An 8-K has no press release attached."""


def _release(sec: httpx.Client, cik: int, filing: ListedFiling) -> _Release:
    accession = filing.accession_number

    def document(name: str) -> str:
        folder = accession.replace("-", "")
        return _get_text(sec, FILING_DOCUMENT_URL.format(cik=cik, folder=folder, document=name))

    index = _FilingIndex.read(document(f"{accession}-index.htm"))
    # The time as this page shows it, in US Eastern time. The listing's acceptanceDateTime
    # should be the same moment in UTC, but was seen 4 or 5 hours late for some Companies in
    # October 2026, which moves an evening's release to the next day.
    if index.accepted is None:
        raise IngestionFailure(f"the SEC's index of 8-K {accession} has no acceptance time")
    texts: list[str] = []
    for name in index.press_exhibits():
        texts.append(release_text(document(name)))
        if _has_statements(texts[-1]):
            # A short 99.1 may only point to the shareholder letter or tables in 99.2.
            return _Release(filing, index.accepted, "\n\n".join(filter(None, texts)))
    text = next(filter(None, texts), None)
    if text is None:
        raise _NoRelease(f"8-K {accession} has no readable Exhibit 99")
    return _Release(filing, index.accepted, text)


_BALANCE_SHEET = re.compile(r"\bbalance\s+sheets?\b", re.IGNORECASE)
_INCOME_STATEMENT = re.compile(
    r"\bstatements?\s+of\s+(\w+\s+){0,3}(operations|income|earnings|loss)\b|\bincome\s+statements?\b",
    re.IGNORECASE,
)


def _has_statements(text: str) -> bool:
    return bool(_BALANCE_SHEET.search(text) and _INCOME_STATEMENT.search(text))


_DAY = re.compile(
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2}),?\s+(20\d\d)\b",
    re.IGNORECASE,
)


def stated_period_end(text: str, expected: date) -> date:
    """The day near `expected` the release names most often, or `expected` if it names none."""
    days: Counter[date] = Counter()
    for month, day, year in _DAY.findall(text):
        try:
            stated = datetime.strptime(f"{month} {day} {year}", "%b %d %Y").date()
        except ValueError:  # Such as June 31.
            continue
        if abs((stated - expected).days) <= PERIOD_END_MARGIN:
            days[stated] += 1
    return days.most_common(1)[0][0] if days else expected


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
        self._rows = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("html", "body"):
            # <DOCUMENT><TYPE>EX-99.1... comes before the exhibit itself.
            self._text, self._open = [], []
        self._break(tag)
        if tag == "tr":
            self._rows += 1
        if tag not in _VOID:
            style = (dict(attrs).get("style") or "").replace(" ", "").lower()
            self._open.append((tag, tag in _UNSEEN or "display:none" in style))

    def handle_endtag(self, tag: str) -> None:
        self._break(tag)
        if tag == "tr":
            self._rows = max(0, self._rows - 1)
        if any(tag == name for name, _ in self._open):
            while self._open.pop()[0] != tag:
                pass

    def handle_data(self, data: str) -> None:
        if not any(hidden for _, hidden in self._open):
            self._text.append(data)

    def close(self) -> None:
        super().close()
        self._flush("\n\n")

    def _break(self, tag: str) -> None:
        if tag == "tr":
            self._flush("\n")
        elif tag == "table" and not self._rows:
            self._flush("\n\n")
            if self.parts:
                self.parts.append("\n")
        elif tag in ("td", "th") or (tag in _BLOCKS and self._rows):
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
