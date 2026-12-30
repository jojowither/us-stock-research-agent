"""Seam: the signals-ingest-announcements command, against an SEC of made-up Companies whose
answers have the shapes the real one uses."""

import json
import time
from datetime import UTC, date, datetime, timedelta

import httpx
import psycopg
import pytest
from conftest import TEST_SEC_USER_AGENT

from earnings_signals import announcement_ingestion, store
from earnings_signals.announcement_ingestion import (
    has_statements,
    is_full_length,
    name_quarter,
    release_text,
    stated_period_end,
)
from earnings_signals.calls import Announcement
from stock_agent import ingestion
from stock_agent.db import Company
from stock_agent.ingestion import COMPANY_TICKERS_URL

NVDA, AMD = 1045810, 2488
STATEMENTS = (
    "<table><tr><td>CONDENSED CONSOLIDATED STATEMENTS OF OPERATIONS</td></tr>"
    "<tr><td>Revenue</td><td>$</td><td>1,234</td></tr></table>"
    "<p>CONDENSED CONSOLIDATED BALANCE SHEETS</p>"
)


def exhibit(words: str, *, statements: bool = True) -> str:
    return (
        "<DOCUMENT>\n<TYPE>EX-99.1\n<SEQUENCE>2\n<FILENAME>ex991.htm\n<TEXT>\n"
        f"<html><head><title>Document</title></head><body><p>{words}</p>"
        f"{STATEMENTS if statements else ''}</body></html>"
    )


def index_page(accepted: str, documents: dict[str, str]) -> str:
    """The parts of an EDGAR -index.htm page Ingestion reads, `documents` as name: type."""
    rows = "".join(
        f'<tr><td scope="row">{seq}</td><td scope="row">PRESS RELEASE</td><td scope="row">'
        f'<a href="/Archives/edgar/data/1/2/{name}">{name}</a> &nbsp;</td>'
        f'<td scope="row">{kind}</td><td scope="row">100</td></tr>'
        for seq, (name, kind) in enumerate(documents.items(), 1)
    )
    return (
        '<div class="formGrouping"><div class="infoHead">Filing Date</div>'
        '<div class="info">2026-01-01</div>\n<div class="infoHead">Accepted</div>\n'
        f'<div class="info">{accepted}</div></div>'
        '<table class="tableFile" summary="Document Format Files"><tr><th>Seq</th>'
        f"<th>Description</th><th>Document</th><th>Type</th><th>Size</th></tr>{rows}</table>"
    )


class FakeSec:
    """The SEC's answers by URL; a test adds Filings and may replace any answer."""

    def __init__(self) -> None:
        self.companies: dict[int, tuple[str, list[dict]]] = {}
        self.year_ends: dict[int, str | None] = {}
        self.names: dict[int, str] = {}  # Where it is not made of the ticker.
        self.pages: dict[str, httpx.Response] = {}
        self.requests: list[str] = []

    def add_company(self, cik: int, ticker: str, year_end: str | None = "1231") -> None:
        self.companies[cik] = (ticker, [])
        self.year_ends[cik] = year_end

    def add_filing(
        self, cik: int, form: str, filed: str, *, report: str = "", items: str = ""
    ) -> str:
        rows = self.companies[cik][1]
        accession = f"{cik:010d}-26-{len(rows) + 1:06d}"
        rows.append(
            {
                "accessionNumber": accession,
                "form": form,
                "primaryDocument": "main.htm",
                "filingDate": filed,
                "reportDate": report,
                "acceptanceDateTime": f"{filed}T21:20:15.000Z",
                "items": items,
            }
        )
        if form in ("10-Q", "10-K"):
            page = index_page(f"{filed} 16:30:00", {"main.htm": form})
            self.serve(f"{self.folder(cik, accession)}{accession}-index.htm", page)
        return accession

    def add_release(
        self,
        cik: int,
        filed: str,
        words: str = "Chipco reports results.",
        *,
        accepted: str | None = None,
        documents: dict[str, tuple[str, str]] | None = None,
        statements: bool = True,
        body: str = "<p>Item 7.01 Regulation FD Disclosure.</p>",
    ) -> str:
        """An 8-K with results; `documents` as name: (type, HTML), one Exhibit 99.1 if None.
        `body` is the 8-K itself, which is read only when the listing gives no Item 2.02."""
        accession = self.add_filing(cik, "8-K", filed, report=filed, items="2.02,9.01")
        if documents is None:
            documents = {"ex991.htm": ("EX-99.1", exhibit(words, statements=statements))}
        folder = self.folder(cik, accession)
        kinds = {"main.htm": "8-K"} | {name: kind for name, (kind, _) in documents.items()}
        self.serve(f"{folder}main.htm", body)
        self.serve(
            f"{folder}{accession}-index.htm", index_page(accepted or f"{filed} 16:20:15", kinds)
        )
        for name, (_, html) in documents.items():
            self.serve(folder + name, html)
        return accession

    @staticmethod
    def folder(cik: int, accession: str) -> str:
        return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/"

    def serve(self, url: str, body: object, status: int = 200) -> None:
        text = body if isinstance(body, str) else json.dumps(body)
        self.pages[url] = httpx.Response(status, text=text)

    @staticmethod
    def columns(rows: list[dict]) -> dict:
        names = ["accessionNumber", "form", "primaryDocument", "filingDate", "reportDate"]
        names += ["acceptanceDateTime", "items"]
        newest_first = sorted(reversed(rows), key=lambda row: row["filingDate"], reverse=True)
        return {name: [row[name] for row in newest_first] for name in names}

    def submissions(self, cik: int) -> dict:
        recent = self.columns(self.companies[cik][1])
        return {
            "fiscalYearEnd": self.year_ends[cik],
            "filings": {"recent": recent, "files": []},
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["User-Agent"] == TEST_SEC_USER_AGENT
        url = str(request.url)
        self.requests.append(url)
        if url in self.pages:
            return self.pages[url]
        if url == COMPANY_TICKERS_URL:
            listed = {
                str(cik): {
                    "cik_str": cik,
                    "ticker": ticker,
                    "title": self.names.get(cik, f"{ticker} (made up)"),
                }
                for cik, (ticker, _) in self.companies.items()
            }
            return httpx.Response(200, json=listed)
        for cik in self.companies:
            if url == f"https://data.sec.gov/submissions/CIK{cik:010d}.json":
                return httpx.Response(200, json=self.submissions(cik))
        return httpx.Response(404)


@pytest.fixture
def sec(monkeypatch) -> FakeSec:
    """NVDA with two quarters: 2027Q2 with its 10-Q, and 2027Q3, whose 10-Q is not filed yet."""
    monkeypatch.setenv("SEC_USER_AGENT", TEST_SEC_USER_AGENT)
    fake = FakeSec()
    fake.add_company(NVDA, "NVDA", "0131")
    fake.add_release(NVDA, "2026-08-26", "Second quarter.")
    fake.add_filing(NVDA, "10-Q", "2026-08-26", report="2026-07-26")
    fake.add_release(NVDA, "2026-11-17", "Third quarter.")
    return fake


@pytest.fixture
def ingest(empty_database, sec):
    def run(*tickers: str, transport=None) -> int:
        return announcement_ingestion.main(
            list(tickers), transport=transport or httpx.MockTransport(sec), request_gap=0
        )

    return run


def stored(database: str, ticker: str = "NVDA"):
    """The Company's stored announcements by Fiscal Quarter."""
    with psycopg.connect(database) as conn:
        return {a.fiscal_quarter: a for a in store.find_announcements(conn, ticker)}


def test_the_latest_releases_are_stored_under_the_companys_own_quarters(
    ingest, empty_database, capsys
):
    assert ingest("nvda") == 0

    assert capsys.readouterr() == ("nvda: stored 2027Q3, 2027Q2\n", "")
    releases = stored(empty_database)
    assert list(releases) == ["2027Q2", "2027Q3"]
    second, third = releases.values()
    assert second.period_end == date(2026, 7, 26)
    # 13 weeks after the last 10-Q's, since its own 10-Q is not there yet.
    assert third.period_end == date(2026, 10, 25)
    assert third.release_text.startswith("Third quarter.\n\n")
    assert "Revenue $1,234" in third.release_text.splitlines()
    assert "EX-99.1" not in third.release_text


def test_the_acceptance_time_is_the_index_pages_eastern_time_not_the_listings(
    ingest, empty_database, sec
):
    # 2026-11-18T01:30Z in truth; the SEC has served some Companies' times 5 hours late.
    sec.add_filing(NVDA, "10-Q", "2026-11-18", report="2026-10-25")
    sec.companies[NVDA][1][2]["acceptanceDateTime"] = "2026-11-18T06:30:00.000Z"
    accession = sec.companies[NVDA][1][2]["accessionNumber"]
    page = f"{sec.folder(NVDA, accession)}{accession}-index.htm"
    sec.serve(page, index_page("2026-11-17 20:30:00", {"ex991.htm": "EX-99.1"}))

    assert ingest("NVDA") == 0

    releases = stored(empty_database)
    assert releases["2027Q3"].announced_at == datetime(2026, 11, 18, 1, 30, tzinfo=UTC)
    # In August, New York is 4 hours behind UTC, not 5.
    assert releases["2027Q2"].announced_at == datetime(2026, 8, 26, 20, 20, 15, tzinfo=UTC)


def test_a_stored_quarter_is_not_fetched_again(ingest, sec, capsys):
    ingest("NVDA")
    sec.requests.clear()
    capsys.readouterr()

    assert ingest("NVDA") == 0

    assert capsys.readouterr().out == "NVDA: stored nothing new; already had 2027Q3, 2027Q2\n"
    assert not [url for url in sec.requests if "/Archives/" in url]


def test_only_the_latest_five_quarters_are_read(ingest, empty_database, sec):
    sec.add_company(AMD, "AMD")
    ends = ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30"]
    for end in [*ends, "2026-09-30"]:
        filed = str(date.fromisoformat(end) + timedelta(days=30))
        sec.add_release(AMD, filed)
        sec.add_filing(AMD, "10-K" if end[5:] == "12-31" else "10-Q", filed, report=end)

    assert ingest("AMD") == 0

    quarters = stored(empty_database, "AMD")
    assert list(quarters) == ["2025Q3", "2025Q4", "2026Q1", "2026Q2", "2026Q3"]


@pytest.mark.parametrize(
    ("period_end", "year_end", "name"),
    [
        ("2026-10-25", "2026-01-25", "2027Q3"),  # NVDA
        ("2026-01-25", "2026-01-25", "2026Q4"),
        ("2026-09-30", "2026-06-30", "2027Q1"),  # MSFT
        ("2026-08-31", "2026-05-31", "2027Q1"),  # ORCL
        ("2026-10-31", "2026-01-31", "2027Q3"),  # CRM
        ("2025-11-02", "2025-11-02", "2025Q4"),  # AVGO: a year ending in early November
        ("2026-02-01", "2025-11-02", "2026Q1"),
        ("2026-11-01", "2025-11-02", "2026Q4"),
        ("2026-01-25", "2025-10-26", "2026Q1"),  # AMAT
        ("2025-10-31", "2025-11-01", "2025Q4"),  # SNPS
        ("2026-12-26", "2026-09-26", "2027Q1"),  # AAPL
        ("2026-06-27", "2025-09-27", "2026Q3"),
        ("2026-09-30", "2025-12-31", "2026Q3"),  # a calendar year
        ("2026-01-03", "2026-01-03", "2025Q4"),  # LSCC: a 53-week year ending in January
        ("2026-04-04", "2026-01-03", "2026Q1"),
        ("2025-10-04", "2026-01-03", "2025Q3"),
    ],
)
def test_a_quarter_is_named_as_the_company_names_it(period_end, year_end, name):
    assert name_quarter(date.fromisoformat(period_end), [date.fromisoformat(year_end)]) == name


def test_a_company_without_a_10_k_yet_is_named_from_its_listed_year_end(
    ingest, empty_database, sec
):
    sec.add_company(AMD, "AMD", "0131")
    sec.add_filing(AMD, "10-Q", "2026-09-10", report="2026-07-31")
    sec.add_release(AMD, "2026-12-08")

    assert ingest("AMD") == 0

    _, release = stored(empty_database, "AMD").values()
    # A month's end is followed by a month's end, not by 13 weeks.
    assert (release.fiscal_quarter, release.period_end) == ("2027Q3", date(2026, 10, 31))


def test_the_period_end_before_a_10_q_is_the_one_the_release_states(ingest, empty_database, sec):
    accession = sec.companies[NVDA][1][2]["accessionNumber"]
    words = "For the 14 weeks ended November 1, 2026. Dated November 17, 2026."
    sec.serve(sec.folder(NVDA, accession) + "ex991.htm", exhibit(words))

    assert ingest("NVDA") == 0

    assert stored(empty_database)["2027Q3"].period_end == date(2026, 11, 1)


def test_a_day_that_does_not_exist_is_no_period_end():
    assert stated_period_end("Ended Sept. 31, 2026", date(2026, 9, 30)) == date(2026, 9, 30)


def test_the_first_release_with_statements_wins_over_estimates_and_corrections(
    ingest, empty_database, sec
):
    sec.add_company(AMD, "AMD")
    sec.add_filing(AMD, "10-Q", "2026-08-05", report="2026-06-30")
    # Days after the quarter's end no one has its results: not even a candidate for Q3.
    sec.add_release(AMD, "2026-10-02", "Too early.")
    sec.add_release(AMD, "2026-10-09", "We expect about 9.", statements=False)
    real = sec.add_release(AMD, "2026-11-03", "We made 9.")
    sec.add_release(AMD, "2026-11-04", "A corrected table.")
    sec.add_filing(AMD, "10-Q", "2026-11-05", report="2026-09-30")

    assert ingest("AMD") == 0

    assert stored(empty_database, "AMD")["2026Q3"].accession_number == real


def test_without_statements_the_release_is_the_one_next_to_the_10_q(ingest, empty_database, sec):
    sec.add_company(AMD, "AMD")
    sec.add_filing(AMD, "10-K", "2026-02-05", report="2025-12-31")
    sec.add_release(AMD, "2026-04-10", "We expect about 9.", statements=False)
    real = sec.add_release(AMD, "2026-05-05", "We made 9.", statements=False)
    sec.add_filing(AMD, "10-Q", "2026-05-06", report="2026-03-31")

    assert ingest("AMD") == 0

    assert stored(empty_database, "AMD")["2026Q1"].accession_number == real


def test_preliminary_results_wait_for_the_release(ingest, empty_database, sec, capsys):
    sec.add_filing(NVDA, "10-Q", "2026-11-18", report="2026-10-25")
    sec.add_filing(NVDA, "10-K", "2027-02-24", report="2027-01-31")
    sec.companies[NVDA][1].pop()  # Not filed yet.
    sec.add_release(NVDA, "2027-02-08", "We expect about 9.", statements=False)

    assert ingest("NVDA") == 0

    expected = "NVDA: stored 2027Q3, 2027Q2; only preliminary results yet for 2027Q4\n"
    assert capsys.readouterr().out == expected
    assert "2027Q4" not in stored(empty_database)

    sec.add_release(NVDA, "2027-02-24", "We made 9.")
    ingest("NVDA")

    assert stored(empty_database)["2027Q4"].release_text.startswith("We made 9.")


@pytest.mark.parametrize(
    ("documents", "text"),
    [
        # The commentary in 99.2 is not the release.
        ({"b.htm": ("EX-99.2", "Commentary"), "a.htm": ("EX-99.1", "Release")}, "Release"),
        ({"a.htm": ("EX-99.01", "Release")}, "Release"),
        ({"a.htm": ("EX-99", "Release")}, "Release"),
        ({"c.htm": ("EX-10.1", "Contract"), "a.htm": ("EX-99.2", "Letter")}, "Letter"),
        ({"a.pdf": ("EX-99.1", "PDF"), "a.htm": ("EX-99.2", "Letter")}, "Letter"),
    ],
    ids=["99.1 first", "99.01", "99", "99.2 alone", "99.1 as pdf"],
)
def test_the_release_is_found_by_the_type_of_the_exhibit(
    ingest, empty_database, sec, documents, text
):
    sec.add_company(AMD, "AMD")
    sec.add_filing(AMD, "10-Q", "2026-11-05", report="2026-09-30")
    html = {name: (kind, exhibit(words)) for name, (kind, words) in documents.items()}
    sec.add_release(AMD, "2026-11-05", documents=html)

    assert ingest("AMD") == 0

    [release] = stored(empty_database, "AMD").values()
    assert release.release_text.split("\n\n")[0] == text


def test_a_short_release_is_kept_with_the_shareholder_letter_it_points_to(
    ingest, empty_database, sec
):
    sec.add_company(AMD, "AMD")
    sec.add_filing(AMD, "10-Q", "2026-11-05", report="2026-09-30")
    documents = {
        "a.htm": ("EX-99.1", exhibit("See our letter.", statements=False)),
        "b.htm": ("EX-99.2", exhibit("Dear shareholders.")),
    }
    sec.add_release(AMD, "2026-11-05", documents=documents)

    assert ingest("AMD") == 0

    [release] = stored(empty_database, "AMD").values()
    assert release.release_text.startswith("See our letter.\n\nDear shareholders.")


def test_release_text_keeps_rows_whole_and_drops_what_a_reader_does_not_see():
    html = (
        "<html><head><style>p {}</style></head><body>"
        '<div style="display: none">Hidden<p>unclosed</div>'
        "<p>We cut our\n outlook&nbsp;today.</p><div>&#8226;</div><div>Costs rose.</div>"
        "<table><tr><td><p>Net loss</p></td><td><div>$</div></td><td>(56</td><td>)</td>"
        "<td>12</td><td>%</td></tr><tr><td>Shares</td><td>9</td></tr></table><p>End.</p>"
    )

    assert release_text(html) == (
        "We cut our outlook today.\n\n• Costs rose.\n\n\nNet loss $(56) 12%\nShares 9\n\nEnd."
    )


def test_older_filings_are_read_from_the_listings_next_file(ingest, empty_database, sec):
    submissions = sec.submissions(NVDA)
    rows = sec.companies[NVDA][1]
    name = "CIK0001045810-submissions-001.json"
    url = "https://data.sec.gov/submissions/"
    submissions["filings"] = {
        "recent": sec.columns(rows[2:]),
        "files": [
            {"name": "CIK0001045810-submissions-002.json", "filingTo": "2020-01-01"},
            {"name": name, "filingTo": "2026-08-26"},
        ],
    }
    sec.serve(f"{url}CIK0001045810.json", submissions)
    sec.serve(url + name, sec.columns(rows[:2]))

    assert ingest("NVDA") == 0

    assert list(stored(empty_database)) == ["2027Q2", "2027Q3"]
    assert not [u for u in sec.requests if "submissions-002" in u]


def test_a_two_row_table_header_does_not_make_a_date_of_two_columns():
    text = release_text(
        "<table><tr><td></td><td>October 25,</td><td>October 26,</td></tr>"
        "<tr><td></td><td>2026</td><td>2025</td></tr></table>"
    )

    assert text == "October 25, October 26,\n2026 2025"
    # Not October 26, 2026.
    assert stated_period_end(text, date(2026, 10, 25)) == date(2026, 10, 25)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "CONSOLIDATED BALANCE SHEETS\nChipco Inc. Statements of Consolidated Income",
            1,
        ),
        ("Consolidated balance sheets\n\nCondensed consolidated statements of operations", 1),
        ("Balance Sheets\nIncome Statements", 1),
        ("Statement of Financial Position\n\nStatement of Income (Loss)", 1),
        ("We have not completed our balance sheet or income statement", 0),
        ("Estimates.\n\nOur Balance Sheet and Income Statement may still change.", 0),
        ("Balance Sheet and Cash Flow\n\nWe expect revenue of 9.", 0),
        ("Statements of Operations\n\nRevenue 9", 0),
    ],
)
def test_financial_statements_are_known_by_their_headings(text, expected):
    assert has_statements(text) is bool(expected)


LETTER = "A letter to shareholders. Our net loss narrowed again. " * 200


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (LETTER, True),
        ("A letter to shareholders about our long and winding history. " * 200, False),
        ("We expect net income to rise. Net income and net loss are estimates. " * 3, False),
        ("Chipco announces a financing and preliminary third quarter results. " + LETTER, False),
        ("Chipco gives estimated unaudited revenue for the quarter. " + LETTER, False),
        ("Our results for the quarter are preliminary. " + LETTER, False),
        # Not about the results, or not in the opening.
        ("We received a preliminary permit. " + LETTER, True),
        (LETTER + "These results are preliminary.", True),
    ],
)
def test_a_letter_as_long_and_full_of_results_as_a_release_is_one(text, expected):
    assert is_full_length(text) is expected


def add_letter(sec, filed: str, words: str = "Results.") -> str:
    """An 8-K as long as a full release, without the headings of financial statements."""
    return sec.add_release(AMD, filed, f"{words} {LETTER}", statements=False)


def chosen(database: str) -> str:
    return stored(database, "AMD")["2026Q3"].accession_number


@pytest.fixture
def amd(sec) -> None:
    sec.add_company(AMD, "AMD")
    sec.add_filing(AMD, "10-K", "2026-02-20", report="2025-12-31")


def test_long_preliminary_results_do_not_block_the_release(ingest, empty_database, sec, amd):
    first = add_letter(sec, "2026-10-12", "Chipco raises funds.")
    ingest("AMD")
    assert chosen(empty_database) == first

    # Before the 10-Q, the latest letter; whenever it comes, one with statements.
    second = add_letter(sec, "2026-11-09")
    ingest("AMD")
    assert chosen(empty_database) == second

    real = sec.add_release(AMD, "2026-11-10", "We made 9.")
    ingest("AMD")
    assert chosen(empty_database) == real


@pytest.mark.parametrize("already_stored", [False, True])
def test_a_merger_days_long_preliminary_results_give_way_to_the_release(
    ingest, empty_database, sec, amd, already_stored
):
    title = "Chipco Reports Preliminary Q3 Results. Full results to be announced on November 4."
    merger = add_letter(sec, "2026-10-28", title)
    real = sec.add_release(AMD, "2026-11-04", "Chipco Reports Q3 Results.")
    sec.add_filing(AMD, "10-Q", "2026-11-06", report="2026-09-30")
    if already_stored:
        # As an earlier version stored it, taking any long text for the release.
        row = Announcement(
            ticker="AMD",
            fiscal_quarter="2026Q3",
            period_end=date(2026, 9, 30),
            announced_at=datetime(2026, 10, 28, 11, 9, tzinfo=UTC),
            accession_number=merger,
            release_text=f"{title} {LETTER}",
        )
        with psycopg.connect(empty_database) as conn:
            store.apply_schema(conn)
            store.add_company(conn, Company(cik=AMD, ticker="AMD", name="AMD (made up)"))
            store.save_announcement(conn, AMD, row)

    assert ingest("AMD") == 0

    assert chosen(empty_database) == real


def test_statements_are_looked_for_past_a_long_letter(ingest, empty_database, sec, amd):
    add_letter(sec, "2026-10-12")
    real = sec.add_release(AMD, "2026-11-09", "We made 9.")

    ingest("AMD")

    assert chosen(empty_database) == real


@pytest.mark.parametrize("stepwise", [True, False])
def test_the_letter_closest_to_the_10_q_is_the_release(ingest, empty_database, sec, amd, stepwise):
    add_letter(sec, "2026-10-12")
    real = add_letter(sec, "2026-11-09")
    add_letter(sec, "2026-11-13")
    if stepwise:
        ingest("AMD")
    sec.add_filing(AMD, "10-Q", "2026-11-10", report="2026-09-30")

    assert ingest("AMD") == 0

    assert chosen(empty_database) == real


@pytest.mark.parametrize(("filed", "taken"), [("2026-11-14", True), ("2026-11-15", False)])
def test_a_letter_well_after_the_10_q_is_not_the_release(
    ingest, empty_database, sec, amd, filed, taken
):
    ten_q = sec.add_filing(AMD, "10-Q", "2026-11-10", report="2026-09-30")
    letter = add_letter(sec, filed)

    ingest("AMD")

    assert chosen(empty_database) == (letter if taken else ten_q)


@pytest.mark.parametrize("letter_stored", [False, True])
def test_a_recast_with_statements_long_after_the_10_q_is_not_the_release(
    ingest, empty_database, sec, amd, letter_stored
):
    letter = add_letter(sec, "2026-11-09")
    sec.add_filing(AMD, "10-Q", "2026-11-09", report="2026-09-30")
    if letter_stored:
        ingest("AMD")
    sec.add_release(AMD, "2026-12-18", "Segments recast.")

    assert ingest("AMD") == 0

    assert chosen(empty_database) == letter


def add_unlabelled(
    sec, filed: str, words: str, *, form: str = "8-K", items: str = "7.01,9.01", **release
) -> str:
    """An 8-K without Item 2.02, or an amendment, with one Exhibit 99.1 unless told otherwise."""
    accession = sec.add_release(AMD, filed, words, **release)
    sec.companies[AMD][1][-1].update(form=form, items=items)
    return accession


THIRD = "AMD Reports Third Quarter Results. The quarter ended September 30, 2026."


@pytest.mark.parametrize(
    ("form", "items"), [("8-K", "7.01,9.01"), ("8-K/A", "9.01"), ("8-K/A", "2.02,9.01")]
)
def test_a_release_under_another_item_or_in_an_amendment_is_found(
    ingest, empty_database, sec, amd, capsys, form, items
):
    release = add_unlabelled(sec, "2026-11-05", THIRD, form=form, items=items)
    sec.add_filing(AMD, "10-Q", "2026-11-05", report="2026-09-30")

    assert ingest("AMD") == 0

    row = stored(empty_database, "AMD")["2026Q3"]
    assert row.accession_number == release
    assert row.announced_at == datetime(2026, 11, 5, 21, 20, 15, tzinfo=UTC)
    assert row.release_text.startswith(THIRD)
    sec.requests.clear()
    capsys.readouterr()

    assert ingest("AMD") == 0

    # Named on every run, so that a person can look at it.
    named = f"2026Q3 (from {form} {release} of 2026-11-05, announced 2026-11-05 16:20 ET)"
    assert f"already had {named}, 2025Q4 (" in capsys.readouterr().out
    assert not [url for url in sec.requests if release.replace("-", "") in url]


@pytest.mark.parametrize(
    "opening",
    [
        "AMD Holding Ltd Reports Third Quarter of Fiscal Year 2026</p><p>Financial Results",
        # The Company describes itself at length between its name and the verb.
        "Another good quarter</p><p>AMD (Nasdaq: AMD), a maker of quiet, frugal and sturdy chips "
        "for the next generation of kettles, lawn mowers, garden lamps, weather stations and "
        "model railways, sold in more than ninety countries and made in four of them, today "
        "reported financial results for the third quarter",
        "FOR IMMEDIATE RELEASE</p><p>BOSTON, November 5, 2026 – AMD today announced its "
        "unaudited results of operations for the three months and quarter",
    ],
    ids=["title over two lines", "long description", "dateline"],
)
def test_the_companys_report_of_its_results_is_known_however_it_is_laid_out(
    ingest, empty_database, sec, amd, opening
):
    release = add_unlabelled(sec, "2026-11-05", f"{opening}, ended September 30, 2026.")
    sec.add_filing(AMD, "10-Q", "2026-11-05", report="2026-09-30")

    ingest("AMD")

    assert chosen(empty_database) == release


# A Company may head its income statement "Summary of Results", which no heading tells.
SUMMARY = "Summary of Results</p><p>September 30, 2026"
BALANCE_SHEETS = "</p><p>Consolidated Balance Sheets as of</p><p>"


def test_an_amendment_with_an_unusual_heading_of_its_income_statement_is_found(
    ingest, empty_database, sec, amd
):
    sec.add_release(AMD, "2026-10-28", documents={}, accepted="2026-10-28 16:05:00")
    ten_q = sec.add_filing(AMD, "10-Q", "2026-10-30", report="2026-09-30")
    assert ingest("AMD") == 0
    assert chosen(empty_database) == ten_q  # Stored without a release at first.
    words = f"{THIRD}</p><p>{SUMMARY}{BALANCE_SHEETS}{LETTER}"
    amendment = add_unlabelled(sec, "2026-10-29", words, form="8-K/A", statements=False)

    assert ingest("AMD") == 0

    row = stored(empty_database, "AMD")["2026Q3"]
    assert (row.accession_number, row.announced_at) == (
        amendment,
        datetime(2026, 10, 28, 20, 5, tzinfo=UTC),
    )


@pytest.mark.parametrize(
    "words",
    [
        f"{THIRD}</p><p>{SUMMARY}</p><p>{LETTER}",
        f"{THIRD}</p><p>{SUMMARY}{BALANCE_SHEETS}Our net loss narrowed.",
    ],
    ids=["no balance sheet", "short"],
)
def test_a_report_of_results_needs_a_balance_sheet_and_the_length_of_a_release(
    ingest, empty_database, sec, amd, capsys, words
):
    add_unlabelled(sec, "2026-10-29", words, form="8-K/A", statements=False)
    ten_q = sec.add_filing(AMD, "10-Q", "2026-10-30", report="2026-09-30")

    ingest("AMD")

    assert chosen(empty_database) == ten_q
    assert "Exhibit 99 holds no financial statements" in capsys.readouterr().out


def test_a_release_under_another_item_does_not_wait_for_the_10_q(
    ingest, empty_database, sec, amd, capsys
):
    add_unlabelled(sec, "2026-10-20", "AMD appoints a director.", statements=False)

    assert ingest("AMD") == 0

    # An 8-K about something else is no sign of results, not even of preliminary ones.
    assert "2026Q3" not in capsys.readouterr().out
    release = add_unlabelled(sec, "2026-11-05", THIRD)

    assert ingest("AMD") == 0

    row = stored(empty_database, "AMD")["2026Q3"]
    assert (row.accession_number, row.period_end) == (release, date(2026, 9, 30))


def test_a_stored_10_q_date_gives_way_to_the_release_under_another_item(
    ingest, empty_database, sec, amd
):
    ten_q = sec.add_filing(AMD, "10-Q", "2026-11-06", report="2026-09-30")
    ingest("AMD")
    assert chosen(empty_database) == ten_q
    release = add_unlabelled(sec, "2026-11-05", THIRD)

    ingest("AMD")

    assert chosen(empty_database) == release


@pytest.mark.parametrize("statements", [True, False])
@pytest.mark.parametrize("filed", ["2026-11-04", "2026-11-05"])
def test_an_amendment_beside_the_original_release_changes_nothing(
    ingest, empty_database, sec, amd, filed, statements
):
    if filed < "2026-11-05":
        add_unlabelled(sec, filed, THIRD, form="8-K/A", items="2.02,9.01")
    original = sec.add_release(AMD, "2026-11-05", "We made 9.", statements=statements)
    if filed == "2026-11-05":
        add_unlabelled(sec, filed, THIRD, form="8-K/A", items="2.02,9.01")
    sec.add_filing(AMD, "10-Q", "2026-11-06", report="2026-09-30")

    assert ingest("AMD") == 0

    assert chosen(empty_database) == original


def test_the_original_release_replaces_one_stored_from_another_item(
    ingest, empty_database, sec, amd
):
    add_unlabelled(sec, "2026-11-04", THIRD)
    ingest("AMD")
    original = sec.add_release(AMD, "2026-11-05", "We made 9.")

    ingest("AMD")

    assert chosen(empty_database) == original


def test_the_earlier_of_two_such_releases_gives_the_time(ingest, empty_database, sec, amd):
    first = add_unlabelled(sec, "2026-11-03", THIRD)
    add_unlabelled(sec, "2026-11-04", THIRD, form="8-K/A", items="2.02,9.01")
    sec.add_filing(AMD, "10-Q", "2026-11-05", report="2026-09-30")

    ingest("AMD")

    assert chosen(empty_database) == first


NOT_ITS_RESULTS = "Exhibit 99 does not open as a report of its results"


@pytest.mark.parametrize(
    ("words", "reason"),
    [
        # What the 8-K of a merger attaches: the bought company's statements, and the news.
        (
            "Report of Independent Auditors. We have audited the balance sheets of Boltworks "
            "as of September 30, 2026, and the results of its operations for the year.",
            NOT_ITS_RESULTS,
        ),
        ("Boltworks Reports Third Quarter Results. September 30, 2026.", NOT_ITS_RESULTS),
        *(
            (f"{words} September 30, 2026.", NOT_ITS_RESULTS)
            for words in (
                "Boltworks, an AMD Company, Reports Third Quarter Results.",
                "Boltworks, an AMD Company, Reports Third Quarter Results.</p><p>AMD today "
                "reported third quarter results.",
                "Boltworks, now part of AMD, reports third quarter results.",
                "AMD Finance Trust reports third quarter results.",
                "AMD today released the results of Boltworks for the third quarter.",
                "AMD today announced third quarter results of its new unit Boltworks.",
                "AMD today announced third quarter results from Boltworks.",
                "AMD Announces Date of Third Quarter Results.",
                "AMD Reports Restated Third Quarter Results.",
                "AMD Reports Results.",
            )
        ),
        *(
            (
                f"AMD Announces {word} Third Quarter Results. September 30, 2026.</p>"
                "<p>AMD today announced third quarter results.",
                "Exhibit 99 holds only preliminary results",
            )
            for word in ("Expected", "Anticipated", "Estimated")
        ),
        (
            "AMD Announces Its Merger with Boltworks, Which Had Record Third "
            "Quarter Results. September 30, 2026.",
            NOT_ITS_RESULTS,
        ),
        (
            "AMD unaudited pro forma combined statements for the quarter ended "
            "September 30, 2026, which show the results of the merger.",
            NOT_ITS_RESULTS,
        ),
        (
            "AMD Reports Preliminary Third Quarter Results. September 30, 2026.",
            "Exhibit 99 holds only preliminary results",
        ),
        (
            "AMD Reports Second Quarter Results. June 30, 2026, June 30, 2026, and an outlook "
            "for September 30, 2026.",
            "Exhibit 99 is about another quarter",
        ),
        (
            "AMD Reports Fourth Quarter Results. December 31, 2026, December 31, 2026, and "
            "September 30, 2026.",
            "Exhibit 99 is about another quarter",
        ),
        ("AMD Reports Third Quarter Results.", "Exhibit 99 is about another quarter"),
    ],
)
def test_an_8_k_with_statements_that_are_not_the_quarters_results_is_refused(
    ingest, empty_database, sec, amd, capsys, words, reason
):
    other = add_unlabelled(sec, "2026-11-04", words, items="2.01,9.01")
    ten_q = sec.add_filing(AMD, "10-Q", "2026-11-06", report="2026-09-30")

    assert ingest("AMD") == 0

    assert chosen(empty_database) == ten_q
    note = f"2026Q3 (no release, dated by its 10-Q; looked at 8-K {other} of 2026-11-04: {reason})"
    assert note in capsys.readouterr().out


# The SEC's listing left Item 2.02 out for one 8-K that had it, whose release called the Company
# by a shorter name than the SEC does. The SEC's name for AMD is "AMD (made up)" here.
SHORT_NAME = "AMD Chips Announces Third Quarter Results. The quarter ended September 30, 2026."
COVER = "<p>FORM 8-K</p><p>CURRENT REPORT</p>"
RESULTS_BODY = (
    f"{COVER}<table><tr><td>ITEM\u00a02.02.</td><td>Results of Operations and Financial "
    "Condition.</td></tr></table><p>The Company issued a press release.</p>"
    "<p>Item 5.02 Departure of Officers.</p>"
)


def test_a_release_whose_8_k_names_item_2_02_only_in_its_text_replaces_the_10_qs_date(
    ingest, empty_database, sec, amd
):
    ten_q = sec.add_filing(AMD, "10-Q", "2026-11-12", report="2026-09-30")
    assert ingest("AMD") == 0
    assert chosen(empty_database) == ten_q  # Stored without a release at first.
    release = add_unlabelled(sec, "2026-11-05", SHORT_NAME, items="5.02,9.01", body=RESULTS_BODY)

    assert ingest("AMD") == 0

    row = stored(empty_database, "AMD")["2026Q3"]
    assert (row.accession_number, row.announced_at) == (
        release,
        datetime(2026, 11, 5, 21, 20, 15, tzinfo=UTC),
    )
    assert row.release_text.startswith(SHORT_NAME)


@pytest.mark.parametrize(
    ("name", "ticker", "called", "found"),
    [
        ("Guidewire Software, Inc.", "GWRE", "Guidewire", True),
        ("GUIDEWIRE SOFTWARE, INC.", "GWRE", "Guidewire", True),
        ("Block, Inc.", "XYZ", "Square (NYSE: XYZ) today", True),
        ("Block, Inc.", "XYZ", "Blockworks", False),
        # Tickers and names that are words or letters themselves.
        ("SentinelOne, Inc.", "S", "Acme's Bolt", False),
        ("SentinelOne, Inc.", "S", "Bolt (NYSE: SO)", False),
        ("SentinelOne, Inc.", "S", "U.S. Bolt", False),
        ("ON SEMICONDUCTOR CORP", "ON", "Bolt, based on Main Street,", False),
        ("ON SEMICONDUCTOR CORP", "ON", "ON Semi", True),
    ],
)
def test_the_short_name_is_the_first_word_of_the_name_or_the_ticker_of_an_exchange(
    ingest, empty_database, sec, name, ticker, called, found
):
    sec.names[AMD] = name
    sec.add_company(AMD, ticker)
    sec.add_filing(AMD, "10-Q", "2026-08-05", report="2026-06-30")
    words = SHORT_NAME.replace("AMD Chips", called)
    release = add_unlabelled(sec, "2026-11-05", words, form="8-K/A", items="2.02,9.01")
    ten_q = sec.add_filing(AMD, "10-Q", "2026-11-12", report="2026-09-30")

    assert ingest(ticker) == 0

    row = stored(empty_database, ticker)["2026Q3"]
    assert row.accession_number == (release if found else ten_q)
    # The listing has the Item, so the text of the 8-K/A is not asked for.
    assert not [url for url in sec.requests if url.endswith("main.htm")]


@pytest.mark.parametrize(
    ("words", "body", "reason"),
    [
        (
            SHORT_NAME,
            f"{COVER}<p>Item 7.01 Regulation FD Disclosure.</p><p>See the 8-K whose Item 2.02 "
            "had the results.</p><p>Item 2.021 is none.</p>",
            NOT_ITS_RESULTS,
        ),
        *(
            (f"{words} September 30, 2026.", RESULTS_BODY, NOT_ITS_RESULTS)
            for words in (
                "Boltworks Announces Third Quarter Results.",
                # What the 8-K/A after a merger attaches: audited statements, no news.
                "AMD Chips Financial Statements.",
                "AMD Chips Announces Date of Third Quarter Results.",
                "AMD Chips announces results of its exchange offer for the third quarter.",
                "AMD Chips Announces Results.",
                "Boltworks Announces Third Quarter Results. AMD Chips",
            )
        ),
        (
            f"Preliminary third quarter results. {SHORT_NAME}",
            RESULTS_BODY,
            "Exhibit 99 holds only preliminary results",
        ),
        (SHORT_NAME.replace("September 30", "June 30"), RESULTS_BODY, NOT_ITS_RESULTS),
    ],
)
def test_a_short_name_or_item_2_02_in_the_text_is_not_enough_by_itself(
    ingest, empty_database, sec, amd, capsys, words, body, reason
):
    other = add_unlabelled(sec, "2026-11-05", words, items="5.02,9.01", body=body)
    ten_q = sec.add_filing(AMD, "10-Q", "2026-11-12", report="2026-09-30")

    assert ingest("AMD") == 0

    assert chosen(empty_database) == ten_q
    assert f"8-K {other} of 2026-11-05: {reason})" in capsys.readouterr().out


def test_a_release_with_the_full_name_wins_over_an_earlier_one_with_a_short_name(
    ingest, empty_database, sec, amd
):
    add_unlabelled(sec, "2026-11-03", SHORT_NAME, body=RESULTS_BODY)
    documents = {
        "a.htm": ("EX-99.1", exhibit(SHORT_NAME)),
        "b.htm": ("EX-99.2", exhibit(THIRD)),
    }
    release = add_unlabelled(sec, "2026-11-05", "", documents=documents, body=RESULTS_BODY)

    assert ingest("AMD") == 0

    row = stored(empty_database, "AMD")["2026Q3"]
    assert (row.accession_number, row.release_text[: len(THIRD)]) == (release, THIRD)


def test_the_text_of_an_8_k_is_not_needed_when_a_later_release_has_the_full_name(
    ingest, empty_database, sec, amd
):
    other = add_unlabelled(sec, "2026-11-03", SHORT_NAME)
    sec.serve(f"{sec.folder(AMD, other)}main.htm", "gone", status=404)
    release = add_unlabelled(sec, "2026-11-05", THIRD)

    assert ingest("AMD") == 0

    assert chosen(empty_database) == release


@pytest.mark.parametrize("under_results_item", [True, False])
def test_the_first_release_with_a_short_name_counts_and_the_text_is_read_once(
    ingest, empty_database, sec, amd, under_results_item
):
    # Only the 8-K itself says what it reports under, not a heading in its exhibits.
    documents = {
        f"{n}.htm": (f"EX-99.{n}", exhibit(f"{SHORT_NAME}</p><p>Item 2.02</p><p>Part {n}."))
        for n in (1, 2)
    }
    body = RESULTS_BODY if under_results_item else COVER
    first = add_unlabelled(sec, "2026-11-03", "", documents=documents, body=body)
    later = add_unlabelled(sec, "2026-11-05", SHORT_NAME, body=RESULTS_BODY)
    sec.requests.clear()

    assert ingest("AMD") == 0

    row = stored(empty_database, "AMD")["2026Q3"]
    assert row.accession_number == (first if under_results_item else later)
    assert ("Part 1." in row.release_text) is under_results_item
    first_text = f"{sec.folder(AMD, first)}main.htm"
    assert sec.requests.count(first_text) == 1


def test_an_8_k_text_the_sec_does_not_serve_is_one_line(ingest, sec, amd, capsys):
    other = add_unlabelled(sec, "2026-11-05", SHORT_NAME)
    sec.add_filing(AMD, "10-Q", "2026-11-12", report="2026-09-30")
    sec.serve(f"{sec.folder(AMD, other)}main.htm", "busy", status=503)

    assert ingest("AMD") == 1

    assert capsys.readouterr().err == (
        "signals-ingest-announcements: AMD: 2026Q3: the SEC answered 503 Service Unavailable\n"
    )


def test_statements_of_a_bought_company_beside_news_of_results_are_refused(
    ingest, empty_database, sec, amd, capsys
):
    documents = {
        "a.htm": ("EX-99.1", exhibit(THIRD, statements=False)),
        "b.htm": ("EX-99.2", exhibit("Boltworks, September 30, 2026.")),
        "c.htm": ("EX-99.3", exhibit("Slides.", statements=False)),
    }
    add_unlabelled(sec, "2026-11-04", "", documents=documents)
    ten_q = sec.add_filing(AMD, "10-Q", "2026-11-06", report="2026-09-30")

    ingest("AMD")

    assert chosen(empty_database) == ten_q
    # The exhibit that came closest says why.
    assert f"2026-11-04: {NOT_ITS_RESULTS})" in capsys.readouterr().out


def test_the_report_names_each_filing_near_a_quarter_without_a_release(ingest, sec, amd, capsys):
    outlook = sec.add_release(AMD, "2026-10-12", "We expect about 9.", statements=False)
    empty = add_unlabelled(sec, "2026-10-20", "", items="5.02", documents={})
    director = add_unlabelled(sec, "2026-10-21", "A director.", statements=False)
    sec.add_filing(AMD, "10-Q", "2026-11-06", report="2026-09-30")
    late = add_unlabelled(sec, "2026-11-09", THIRD, form="8-K/A")
    add_unlabelled(sec, "2026-12-15", "Long after.", statements=False)
    sec.add_release(AMD, "2026-12-16", "We expect 10 next.", statements=False)

    for _ in range(2):  # Also when the quarter is already stored.
        assert ingest("AMD") == 0

        assert (
            "2026Q3 (no release, dated by its 10-Q; "
            f"looked at 8-K {outlook} of 2026-10-12: Exhibit 99 holds no financial statements, "
            f"8-K {empty} of 2026-10-20: no readable Exhibit 99, "
            f"8-K {director} of 2026-10-21: Exhibit 99 holds no financial statements, "
            f"8-K/A {late} of 2026-11-09: filed after the 10-Q)"
        ) in capsys.readouterr().out


def test_a_release_accepted_the_same_day_after_the_10_q_is_found(ingest, empty_database, sec, amd):
    sec.add_filing(AMD, "10-Q", "2026-11-05", report="2026-09-30")
    # Accepted after 17:30, so the SEC gives it the next day's date.
    release = add_unlabelled(sec, "2026-11-06", THIRD, accepted="2026-11-05 17:45:00")

    ingest("AMD")

    assert chosen(empty_database) == release


@pytest.mark.parametrize("ten_q", [True, False])
def test_an_amendment_with_the_exhibit_the_original_lacked_keeps_the_originals_time(
    ingest, empty_database, sec, amd, capsys, ten_q
):
    sec.add_release(AMD, "2026-10-12", documents={}, accepted="2026-10-12 08:00:00")
    sec.add_release(AMD, "2026-10-28", documents={}, accepted="2026-10-28 16:05:00")
    amendment = add_unlabelled(sec, "2026-10-30", THIRD, form="8-K/A", items="2.02,9.01")
    sec.add_release(AMD, "2026-11-02", documents={})
    if ten_q:
        sec.add_filing(AMD, "10-Q", "2026-11-06", report="2026-09-30")

    assert ingest("AMD") == 0

    row = stored(empty_database, "AMD")["2026Q3"]
    assert row.accession_number == amendment
    assert row.announced_at == datetime(2026, 10, 28, 20, 5, tzinfo=UTC)
    named = f"8-K/A {amendment} of 2026-10-30, announced 2026-10-28 16:05 ET"
    assert named in capsys.readouterr().out


def test_an_8_k_that_amends_nothing_keeps_its_own_time(ingest, empty_database, sec, amd):
    sec.add_release(AMD, "2026-10-28", documents={})
    add_unlabelled(sec, "2026-10-30", THIRD)

    ingest("AMD")

    row = stored(empty_database, "AMD")["2026Q3"]
    assert row.announced_at == datetime(2026, 10, 30, 20, 20, 15, tzinfo=UTC)


def test_an_other_filing_the_sec_does_not_serve_is_one_line(ingest, sec, amd, capsys):
    other = add_unlabelled(sec, "2026-11-04", THIRD)
    sec.add_filing(AMD, "10-Q", "2026-11-06", report="2026-09-30")
    sec.serve(f"{sec.folder(AMD, other)}{other}-index.htm", "busy", status=503)

    assert ingest("AMD") == 1

    assert capsys.readouterr().err == (
        "signals-ingest-announcements: AMD: 2026Q3: the SEC answered 503 Service Unavailable\n"
    )


def test_a_table_left_open_and_a_hidden_paragraph_left_open_lose_no_text():
    html = (
        '<p style="display:none">Hidden<p>Shown.'
        "<table><tr><td>Revenue</td><td>9</table><p>One.</p><p>Two.</p>"
        "<table><tr><td style='display:none'>x<td>Shares<tr><td>7</table>"
    )

    assert release_text(html) == "Shown.\n\n\nRevenue 9\n\n\nOne.\n\nTwo.\n\n\nShares\n7"


def test_the_10_q_corrects_the_period_end_without_fetching_the_release_again(
    ingest, empty_database, sec, capsys
):
    ingest("NVDA")
    before = stored(empty_database)["2027Q3"]
    assert before.period_end == date(2026, 10, 25)
    sec.add_filing(NVDA, "10-Q", "2026-11-18", report="2026-11-01")
    sec.requests.clear()
    capsys.readouterr()

    assert ingest("NVDA") == 0

    after = stored(empty_database)["2027Q3"]
    assert after == before.model_copy(update={"period_end": date(2026, 11, 1)})
    assert not [url for url in sec.requests if "/Archives/" in url]
    assert capsys.readouterr().out == (
        "NVDA: stored nothing new; corrected the Period End of 2027Q3; already had 2027Q2\n"
    )


def test_a_quarter_without_a_release_is_dated_by_its_periodic_report(
    ingest, empty_database, sec, capsys
):
    sec.add_company(AMD, "AMD")
    sec.add_filing(AMD, "10-K", "2026-03-24", report="2025-12-31")
    accession = sec.add_filing(AMD, "10-Q", "2026-05-12", report="2026-03-31")

    assert ingest("AMD") == 0

    note = "2026Q1 (no release, dated by its 10-Q), 2025Q4 (no release, dated by its 10-K)"
    assert capsys.readouterr().out == f"AMD: stored {note}\n"
    row = stored(empty_database, "AMD")["2026Q1"]
    assert (row.accession_number, row.release_text) == (accession, "")
    assert row.announced_at == datetime(2026, 5, 12, 20, 30, tzinfo=UTC)
    assert row.period_end == date(2026, 3, 31)

    ingest("AMD")
    assert capsys.readouterr().out == f"AMD: stored nothing new; already had {note}\n"

    release = sec.add_release(AMD, "2026-05-13", "We made 9.")
    ingest("AMD")

    assert capsys.readouterr().out.startswith("AMD: stored 2026Q1; already had 2025Q4 (")
    row = stored(empty_database, "AMD")["2026Q1"]
    assert row.accession_number == release
    assert row.release_text.startswith("We made 9.")


def test_an_8_k_without_a_press_release_gives_way_to_the_10_q_once_filed(
    ingest, empty_database, sec, capsys
):
    sec.add_release(NVDA, "2027-02-24", documents={})

    assert ingest("NVDA") == 1
    assert "2027Q4: 8-K" in capsys.readouterr().err

    sec.add_filing(NVDA, "10-K", "2027-02-26", report="2027-01-31")

    assert ingest("NVDA") == 0
    assert stored(empty_database)["2027Q4"].release_text == ""


def test_a_release_filed_late_with_its_10_k_takes_the_10_ks_quarter(
    ingest, empty_database, sec, capsys
):
    sec.add_company(AMD, "AMD")
    sec.add_filing(AMD, "10-Q", "2025-11-14", report="2025-09-30")
    late = sec.add_release(AMD, "2026-04-14", "Results for the year ended December 31, 2025.")

    # Until the 10-K is there, it looks like the release of the quarter that ended in March.
    ingest("AMD")
    assert stored(empty_database, "AMD")["2026Q1"].accession_number == late
    capsys.readouterr()

    sec.add_filing(AMD, "10-K", "2026-04-15", report="2025-12-31")
    assert ingest("AMD") == 0

    assert capsys.readouterr().out == (
        "AMD: stored 2025Q4; already had 2025Q3 (no release, dated by its 10-Q); "
        "removed 2026Q1, whose release was another quarter's\n"
    )
    rows = stored(empty_database, "AMD")
    assert rows["2025Q4"].accession_number == late
    assert "2026Q1" not in rows


def test_an_outlook_after_the_10_q_does_not_replace_the_row_the_10_q_dated(
    ingest, empty_database, sec
):
    sec.add_company(AMD, "AMD")
    ten_q = sec.add_filing(AMD, "10-Q", "2026-05-12", report="2026-03-31")
    ingest("AMD")
    for filed in ("2026-05-13", "2026-06-22"):
        sec.add_release(AMD, filed, "We still expect 9.", statements=False)

        assert ingest("AMD") == 0

        assert stored(empty_database, "AMD")["2026Q1"].accession_number == ten_q


@pytest.mark.parametrize(("filed", "taken"), [("2026-05-08", True), ("2026-05-07", False)])
def test_a_release_without_statements_counts_only_just_before_the_10_q(
    ingest, empty_database, sec, filed, taken
):
    sec.add_company(AMD, "AMD")
    release = sec.add_release(AMD, filed, "We made 9.", statements=False)
    ten_q = sec.add_filing(AMD, "10-Q", "2026-05-12", report="2026-03-31")

    ingest("AMD")

    chosen = stored(empty_database, "AMD")["2026Q1"].accession_number
    assert chosen == (release if taken else ten_q)


def test_a_release_without_statements_yields_to_one_with_them_which_is_final(
    ingest, empty_database, sec
):
    sec.add_company(AMD, "AMD")
    early = sec.add_release(AMD, "2026-05-11", "We made about 9.", statements=False)
    sec.add_filing(AMD, "10-Q", "2026-05-12", report="2026-03-31")
    ingest("AMD")
    # No better than the stored one, so it changes nothing.
    sec.add_release(AMD, "2026-05-12", "We expect 10 next.", statements=False)
    ingest("AMD")
    assert stored(empty_database, "AMD")["2026Q1"].accession_number == early

    real = sec.add_release(AMD, "2026-05-13", "We made 9.")
    ingest("AMD")
    sec.add_release(AMD, "2026-05-14", "A corrected table.")
    sec.requests.clear()
    ingest("AMD")

    assert stored(empty_database, "AMD")["2026Q1"].accession_number == real
    assert not [url for url in sec.requests if "/Archives/" in url]


@pytest.mark.parametrize("third_10_q", ["2026-11-14", None])
def test_late_10_qs_do_not_move_a_release_from_the_quarter_it_names(
    ingest, empty_database, sec, third_10_q
):
    sec.add_company(AMD, "AMD")
    words = "Results for the quarter ended September 30, 2026."
    release = sec.add_release(AMD, "2026-11-12", words)
    sec.add_filing(AMD, "10-Q", "2026-05-12", report="2026-03-31")
    ingest("AMD")
    second = sec.add_filing(AMD, "10-Q", "2026-11-11", report="2026-06-30")
    if third_10_q:
        sec.add_filing(AMD, "10-Q", third_10_q, report="2026-09-30")

    assert ingest("AMD") == 0

    rows = stored(empty_database, "AMD")
    assert rows["2026Q3"].accession_number == release
    assert rows["2026Q2"].accession_number == second


def test_a_misplaced_release_stays_until_its_own_quarter_is_stored(ingest, empty_database, sec):
    sec.add_company(AMD, "AMD")
    sec.add_filing(AMD, "10-Q", "2025-11-14", report="2025-09-30")
    words = "Results for the year ended December 31, 2025."
    late = sec.add_release(AMD, "2026-04-14", words)
    ingest("AMD")
    sec.add_filing(AMD, "10-K", "2026-04-15", report="2025-12-31")
    page = f"{sec.folder(AMD, late)}{late}-index.htm"
    good = sec.pages[page]
    sec.serve(page, "busy", status=503)

    assert ingest("AMD") == 1
    assert "2026Q1" in stored(empty_database, "AMD")

    sec.pages[page] = good
    assert ingest("AMD") == 0
    assert "2026Q1" not in stored(empty_database, "AMD")
    assert stored(empty_database, "AMD")["2025Q4"].accession_number == late


# --- Failures


@pytest.mark.parametrize(
    ("body", "status", "problem"),
    [
        ("gone", 404, "the SEC answered 404 Not Found"),
        ({"form": []}, 200, "the SEC's list of its Filings has an entry Ingestion cannot read"),
    ],
)
def test_an_unreadable_older_file_of_the_listing_is_one_line(
    ingest, sec, capsys, body, status, problem
):
    submissions = sec.submissions(NVDA)
    submissions["filings"]["files"] = [{"name": "older.json", "filingTo": "2026-08-01"}]
    sec.serve(f"https://data.sec.gov/submissions/CIK{NVDA:010d}.json", submissions)
    sec.serve("https://data.sec.gov/submissions/older.json", body, status)

    assert ingest("NVDA") == 1

    assert capsys.readouterr() == ("", f"signals-ingest-announcements: NVDA: {problem}\n")


def test_one_quarters_failure_leaves_the_others(ingest, empty_database, sec, capsys):
    accession = sec.companies[NVDA][1][2]["accessionNumber"]
    folder = sec.folder(NVDA, accession)
    index = f"{folder}{accession}-index.htm"
    sec.serve(index, index_page("2026-11-17 16:20:15", {"main.htm": "8-K"}))

    assert ingest("NVDA") == 1

    out, err = capsys.readouterr()
    assert out == "NVDA: stored 2027Q2\n"
    assert err == (
        f"signals-ingest-announcements: NVDA: 2027Q3: 8-K {accession} has no readable Exhibit 99\n"
    )
    assert list(stored(empty_database)) == ["2027Q2"]

    sec.serve(index, index_page("", {"ex991.htm": "EX-99.1"}))
    assert ingest("NVDA") == 1
    assert "has no acceptance time" in capsys.readouterr().err

    sec.serve(index, "busy", status=503)
    assert ingest("NVDA") == 1
    assert "NVDA: 2027Q3: the SEC answered 503 Service Unavailable" in capsys.readouterr().err


def test_one_companys_failure_leaves_the_others(ingest, empty_database, sec, capsys):
    sec.add_company(AMD, "AMD")
    sec.add_filing(AMD, "20-F", "2026-03-01", report="2025-12-31")
    sec.add_filing(AMD, "6-K", "2026-05-01")

    assert ingest("AMD", "AAPL", "AVGO", "NVDA") == 1

    out, err = capsys.readouterr()
    prefix = "signals-ingest-announcements: "
    assert err.splitlines() == [
        f"{prefix}AMD: the SEC lists no 10-Q, 10-K or 8-K with results for it",
        f"{prefix}AAPL: not in the Validation or Watch Group",
        f"{prefix}AVGO: no SEC Company has this ticker",
    ]
    assert out == "NVDA: stored 2027Q3, 2027Q2\n"
    assert stored(empty_database)


def test_every_company_of_both_groups_is_read_by_default(ingest, capsys):
    assert ingest() == 1

    out, err = capsys.readouterr()
    assert out == "NVDA: stored 2027Q3, 2027Q2\n"
    assert "MSFT: no SEC Company" in err
    assert "OKLO: no SEC Company" in err


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda s: s["filings"]["recent"].pop("items"), "has an entry Ingestion cannot read"),
        (lambda s: s["filings"]["recent"]["form"].pop(), "has an entry Ingestion cannot read"),
        (lambda s: s.update(fiscalYearEnd="1399"), "has an entry Ingestion cannot read"),
        (
            lambda s: s["filings"]["recent"].update(form=["8-K"] * 3),
            "the SEC lists no 10-Q or 10-K to tell when its quarters end",
        ),
        (
            lambda s: (
                s.update(fiscalYearEnd=None),
                s["filings"]["recent"].update(form=["8-K", "10-Q", "8-K"]),
            ),
            "the SEC does not say when its Fiscal Year ends",
        ),
    ],
    ids=["no items", "uneven columns", "no such day", "no periodic report", "no year end"],
)
def test_a_listing_ingestion_cannot_use_is_one_line(ingest, sec, capsys, change, problem):
    submissions = sec.submissions(NVDA)
    change(submissions)
    sec.serve(f"https://data.sec.gov/submissions/CIK{NVDA:010d}.json", submissions)

    assert ingest("NVDA") == 1

    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith("signals-ingest-announcements: NVDA: ")
    assert err.endswith(f"{problem}\n")
    assert err.count("\n") == 1


def test_a_tickers_file_failure_ends_the_run(ingest, sec, capsys):
    sec.serve(COMPANY_TICKERS_URL, "<html>maintenance</html>")

    assert ingest("NVDA") == 1

    assert capsys.readouterr().err == (
        "signals-ingest-announcements: the SEC answered with something other than JSON "
        "for its tickers file, so nothing was ingested\n"
    )


def test_an_unreachable_sec_is_one_line(ingest, capsys):
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host", request=request)

    assert ingest("NVDA", transport=httpx.MockTransport(refuse)) == 1

    assert "could not reach the SEC (no route to host)" in capsys.readouterr().err


def test_an_sec_that_never_answers_ends_the_run(empty_database, silent_server, monkeypatch, capsys):
    monkeypatch.setenv("SEC_USER_AGENT", TEST_SEC_USER_AGENT)
    monkeypatch.setattr(ingestion, "COMPANY_TICKERS_URL", f"{silent_server}/tickers.json")
    monkeypatch.setattr(ingestion, "SEC_TIMEOUT_SECONDS", 0.2)
    started = time.monotonic()

    assert announcement_ingestion.main(["NVDA"], request_gap=0) == 1

    assert capsys.readouterr().err == (
        "signals-ingest-announcements: could not reach the SEC (timed out) "
        "for its tickers file, so nothing was ingested\n"
    )
    assert time.monotonic() - started < 2


def test_a_missing_user_agent_is_a_setup_failure(ingest, monkeypatch, sec, capsys):
    monkeypatch.delenv("SEC_USER_AGENT")

    assert ingest("NVDA") == 2

    assert "signals-ingest-announcements: SEC_USER_AGENT is not set." in capsys.readouterr().err
    assert sec.requests == []


def test_an_unreachable_database_is_a_setup_failure(ingest, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@localhost:1/stock")

    assert ingest("NVDA") == 2

    err = capsys.readouterr().err
    assert err.startswith("signals-ingest-announcements: cannot connect to the database")
    assert "secret" not in err


def test_a_database_refusing_the_schema_is_a_setup_failure(ingest, empty_database, capsys):
    # A view where the companies table should be: the schema cannot reference it.
    with psycopg.connect(empty_database) as conn:
        conn.execute("CREATE VIEW companies AS SELECT 1::bigint AS cik")
    try:
        assert ingest("NVDA") == 2
    finally:
        with psycopg.connect(empty_database) as conn:
            conn.execute("DROP VIEW companies")

    assert "the database refused the schema (" in capsys.readouterr().err


def test_a_release_the_database_refuses_leaves_the_others(
    ingest, empty_database, sec, monkeypatch, capsys
):
    save = store.save_announcement

    def refuse_the_third(conn, cik, announcement):
        if announcement.fiscal_quarter == "2027Q3":
            conn.execute("SELECT 1/0")
        save(conn, cik, announcement)

    monkeypatch.setattr(store, "save_announcement", refuse_the_third)

    assert ingest("NVDA") == 1

    assert "NVDA: 2027Q3: the database refused its release (division by zero)" in (
        capsys.readouterr().err
    )
    assert list(stored(empty_database)) == ["2027Q2"]


def test_a_company_the_database_cannot_look_up_is_one_line(ingest, monkeypatch, capsys):
    def refuse(conn, company):
        conn.execute("SELECT 1/0")

    monkeypatch.setattr(store, "add_company", refuse)

    assert ingest("NVDA") == 1

    assert capsys.readouterr().err == (
        "signals-ingest-announcements: NVDA: the database could not look up its releases "
        "(division by zero)\n"
    )


def test_a_database_lost_during_the_run_is_a_failed_run(ingest, amd, monkeypatch, capsys):
    save = store.save_announcement

    def lose_the_database(conn, cik, announcement):
        with psycopg.connect(conn.info.dsn, password=conn.info.password) as other:
            other.execute("SELECT pg_terminate_backend(%s)", (conn.info.backend_pid,))
        save(conn, cik, announcement)

    monkeypatch.setattr(store, "save_announcement", lose_the_database)

    assert ingest("NVDA", "AMD") == 1

    err = capsys.readouterr().err
    assert "NVDA: 2027Q3: the database refused its release (" in err
    assert "AMD: the database could not look up its releases (" in err
    assert "Traceback" not in err


def test_a_stored_release_in_an_older_shape_is_one_line_and_leaves_the_others(
    ingest, empty_database, sec, amd, capsys
):
    ingest("NVDA")
    with psycopg.connect(empty_database) as conn:
        conn.execute(
            "UPDATE earnings.announcements SET fiscal_quarter = 'Q3 FY2027'"
            " WHERE fiscal_quarter = '2027Q3'"
        )
    capsys.readouterr()

    assert ingest("NVDA", "AMD") == 1

    out, err = capsys.readouterr()
    assert err == (
        "signals-ingest-announcements: NVDA: a stored Announcement does not have the expected "
        "form; delete its rows from earnings.announcements to store them again\n"
    )
    assert out.startswith("AMD: stored 2025Q4")


def test_requests_to_the_sec_are_spaced(empty_database, sec, monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr("stock_agent.ingestion.time.sleep", waits.append)

    announcement_ingestion.main(["NVDA"], transport=httpx.MockTransport(sec))

    assert len(waits) == len(sec.requests) - 1
    assert max(waits) > 0.1


def looks(database: str) -> dict[str, datetime]:
    with psycopg.connect(database) as conn:
        return store.last_looks(conn)


def test_a_look_is_kept_also_when_nothing_was_new(ingest, empty_database):
    before = datetime.now(UTC)
    assert ingest("NVDA") == 0
    first = looks(empty_database)["NVDA"]
    assert before <= first <= datetime.now(UTC)

    assert ingest("NVDA") == 0

    assert looks(empty_database)["NVDA"] > first


def test_a_company_that_failed_was_not_looked_at_and_the_others_were(ingest, empty_database, sec):
    sec.add_company(AMD, "AMD")  # Without any Filing.

    assert ingest("AMD", "NVDA") == 1

    assert list(looks(empty_database)) == ["NVDA"]


def test_a_company_with_a_release_that_failed_was_not_looked_at(
    ingest, empty_database, monkeypatch
):
    def refuse(conn, cik, announcement):
        conn.execute("SELECT 1/0")

    monkeypatch.setattr(store, "save_announcement", refuse)

    assert ingest("NVDA") == 1

    assert looks(empty_database) == {}


def test_a_look_the_database_refuses_is_one_line(ingest, monkeypatch, capsys):
    monkeypatch.setattr(store, "save_look", lambda conn, cik, at: conn.execute("SELECT 1/0"))

    assert ingest("NVDA") == 1

    assert capsys.readouterr().err == (
        "signals-ingest-announcements: NVDA: the database could not record that it was looked at "
        "(division by zero)\n"
    )
