import argparse
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import httpx
import psycopg
from pydantic import BaseModel, TypeAdapter, ValidationError
from pydantic_ai.embeddings import EmbeddingModel

from stock_agent import answering, db, passages
from stock_agent.db import Company, ReportedFact, StoredPassage
from stock_agent.error_text import first_line
from stock_agent.facts import Filing, FinancialFact, FinancialMetric, Ticker
from stock_agent.filings import (
    SUBMISSIONS_URL,
    TEN_K,
    TenK,
    UnreadableSubmissions,
    latest_ten_k,
)
from stock_agent.passing import Failure, database_passes, model_failure_passes, status_passes
from stock_agent.settings import IngestSettings, explain

TICKER = TypeAdapter(Ticker)
COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"

# XBRL concepts per Financial Metric, in order of preference: for each period the
# first concept with a value wins.
CONCEPTS: dict[FinancialMetric, list[str]] = {
    # Revenues first: the narrower contract-revenue concept leaves out insurance
    # premiums (Berkshire Hathaway) and membership income (Walmart).
    FinancialMetric.REVENUE: [
        "Revenues",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "SalesRevenueNet",
    ],
    FinancialMetric.NET_INCOME: ["NetIncomeLoss"],
}

# A Fiscal Year is 52 or 53 weeks, or a calendar year: 364 to 371 days. The margin
# also drops quarters and nine-month year-to-date values.
ANNUAL_DAYS = range(350, 380)

# The SEC allows 10 requests per second; one per 0.2 s stays well under it.
SEC_REQUEST_GAP = 0.2
SEC_TIMEOUT_SECONDS = 30

# Ingested when no tickers are given, so a fresh clone has useful data in one command.
DEFAULT_TICKERS = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "WMT", "JPM", "BRK.B"]


def main(
    argv: list[str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    request_gap: float = SEC_REQUEST_GAP,
    settings: IngestSettings | None = None,
    embedding_model: EmbeddingModel | None = None,
) -> int:
    """Ingest the given Companies. `settings` replaces the environment's, for `stock-eval`,
    which ingests its snapshot into its own database through `transport`; tests replace the
    embedding model with `embedding_model`."""
    parser = argparse.ArgumentParser(
        prog="stock-ingest", description="Copy Financial Facts from the SEC into Postgres."
    )
    parser.add_argument(
        "tickers",
        nargs="*",
        metavar="TICKER",
        help=f"Companies to ingest (default: {' '.join(DEFAULT_TICKERS)})",
    )
    args = parser.parse_args(argv)

    try:
        settings = settings or IngestSettings()
    except ValidationError as error:
        for problem in error.errors():
            print(f"stock-ingest: {explain(problem)}", file=sys.stderr)
        return 2
    try:
        embedding_model = embedding_model or passages.build_embedding_model(settings)
    except ValueError as error:
        print(f"stock-ingest: {error}", file=sys.stderr)
        return 2

    try:
        conn = db.connect(settings.database_url)
    except db.DatabaseUnreachable as error:
        print(f"stock-ingest: {error}", file=sys.stderr)
        return 2

    with (
        conn,
        sec_client(settings.sec_user_agent, transport, request_gap) as sec,
        passages.DocumentEmbedder(embedding_model) as embedder,
    ):
        try:
            db.apply_schema(conn)
        except psycopg.Error as error:
            print(
                f"stock-ingest: the database refused the schema ({first_line(error)})",
                file=sys.stderr,
            )
            return 2
        try:
            companies = companies_by_ticker(sec)
        except IngestionFailure as error:
            print(
                f"stock-ingest: {error} for its tickers file, so nothing was ingested",
                file=sys.stderr,
            )
            return 1
        failed = False
        for ticker in args.tickers or DEFAULT_TICKERS:
            try:
                _ingest_ticker(sec, conn, companies, ticker, embedder, print)
            except IngestionFailure as error:
                print(f"stock-ingest: {error}", file=sys.stderr)
                failed = True
    return 1 if failed else 0


def ingest_company(
    ticker: str,
    *,
    transport: httpx.BaseTransport | None = None,
    request_gap: float = SEC_REQUEST_GAP,
    settings: IngestSettings | None = None,
    embedding_model: EmbeddingModel | None = None,
    report: Callable[[str], object] = print,
) -> None:
    """Ingest one Company's Financial Facts and Passages, as an Airflow task does: set up,
    fetch the SEC's tickers file, then ingest. Reports each stored part through `report`;
    raises IngestionFailure, whose message starts with the ticker."""
    try:
        settings = settings or IngestSettings()
    except ValidationError as error:
        problems = "; ".join(explain(problem) for problem in error.errors())
        raise IngestionFailure(f"{ticker}: {problems}", setup=True) from None
    try:
        embedding_model = embedding_model or passages.build_embedding_model(settings)
    except ValueError as error:
        raise IngestionFailure(f"{ticker}: {error}", setup=True) from None
    try:
        conn = db.connect(settings.database_url)
    except db.DatabaseUnreachable as error:
        # The database may be starting, as when Airflow and Postgres come up together.
        raise IngestionFailure(f"{ticker}: {error}", passing=True, setup=True) from error
    with (
        conn,
        sec_client(settings.sec_user_agent, transport, request_gap) as sec,
        passages.DocumentEmbedder(embedding_model) as embedder,
    ):
        try:
            # The SEC pool runs one Company at a time, so no two tasks race to create tables.
            db.apply_schema(conn)
        except psycopg.Error as error:
            raise IngestionFailure(
                f"{ticker}: the database refused the schema ({first_line(error)})",
                passing=database_passes(error),
                setup=True,
            ) from error
        try:
            companies = companies_by_ticker(sec)
        except IngestionFailure as error:
            raise IngestionFailure(
                f"{ticker}: {error} for its tickers file, so nothing was stored for it",
                passing=error.passing,
            ) from error
        _ingest_ticker(sec, conn, companies, ticker, embedder, report)


def _ingest_ticker(
    sec: httpx.Client,
    conn: psycopg.Connection,
    companies: dict[str, Company],
    ticker: str,
    embedder: passages.DocumentEmbedder,
    report: Callable[[str], object],
) -> None:
    """Ingest one Company's Financial Facts, then its Passages, reporting each stored part.
    Raises IngestionFailure, whose message starts with the ticker; Financial Facts stored
    before a Passages failure stay stored."""
    company = find_company(companies, ticker)
    if company is None:
        raise IngestionFailure(f"{ticker}: no SEC Company has this ticker")
    try:
        annual = annual_facts(company, get_json(sec, COMPANY_FACTS_URL.format(cik=company.cik)))
    except IngestionFailure as error:
        raise IngestionFailure(
            f"{company.ticker}: {error}, so nothing was stored for it", passing=error.passing
        ) from error
    try:
        db.save_company(conn, company, annual.facts)
    except psycopg.Error as error:
        raise IngestionFailure(
            f"{company.ticker}: the database refused its Financial Facts "
            f"({first_line(error)}), so nothing was stored for it",
            passing=database_passes(error),
        ) from error
    report(
        f"{company.ticker}: stored {len(annual.facts)} Financial Facts, "
        f"skipped {len(annual.skipped)} Financial Metrics"
    )
    for note in annual.notes:
        report(f"{company.ticker}: {note}")
    try:
        report(f"{company.ticker}: {_ingest_text(sec, conn, company, embedder)}")
    except IngestionFailure as error:
        # The Financial Facts above stay stored: the text is a separate source.
        raise IngestionFailure(
            f"{company.ticker}: Passages not updated: {error}", passing=error.passing
        ) from error


def sec_client(
    user_agent: str, transport: httpx.BaseTransport | None, request_gap: float
) -> httpx.Client:
    """An HTTP client for the SEC, which names the requester and spaces its requests."""
    return httpx.Client(
        headers={"User-Agent": user_agent},
        transport=transport,
        timeout=SEC_TIMEOUT_SECONDS,
        event_hooks={"request": [_Spacer(request_gap)]},
    )


def _ingest_text(
    sec: httpx.Client,
    conn: psycopg.Connection,
    company: Company,
    embedder: passages.DocumentEmbedder,
) -> str:
    """Store the Passages of the Company's latest 10-K, embedding only new texts. Returns
    what was stored; raises IngestionFailure."""
    try:
        ten_k = latest_ten_k(company.cik, get_json(sec, SUBMISSIONS_URL.format(cik=company.cik)))
    except UnreadableSubmissions as error:
        raise IngestionFailure(
            "the SEC's list of its Filings has an entry Ingestion cannot read"
        ) from error
    if ten_k is None:
        raise IngestionFailure("the SEC lists no 10-K for it")
    try:
        texts = passages.risk_factor_passages(get_text(sec, ten_k.url))
    except passages.SectionNotFound as error:
        raise IngestionFailure(str(error)) from error
    keys = [text.embedding_key(embedder.model_name) for text in texts]
    try:
        known = db.stored_embeddings(conn, keys)
    except psycopg.Error as error:
        raise IngestionFailure(
            f"the database could not read the stored embeddings ({first_line(error)})",
            passing=database_passes(error),
        ) from error
    # A text repeated in the 10-K is embedded once.
    new = {key: text for text, key in zip(texts, keys, strict=True) if key not in known}
    try:
        vectors = embedder.embed([text.text for text in new.values()])
    except answering.MODEL_FAILURES as error:
        raise IngestionFailure(
            f"embedding failed: {answering.describe_model_failure(error)}",
            passing=model_failure_passes(error),
        ) from error
    known.update(zip(new, vectors, strict=True))
    stored = [
        StoredPassage(text.section, text.position, text.text, key, known[key])
        for text, key in zip(texts, keys, strict=True)
    ]
    try:
        db.save_passages(conn, company.cik, ten_k.accession_number, _filing(ten_k), stored)
    except psycopg.Error as error:
        raise IngestionFailure(
            f"the database refused its Passages ({first_line(error)})",
            passing=database_passes(error),
        ) from error
    return (
        f"stored {len(stored)} Passages of Item 1A from the 10-K filed {ten_k.filed_on} "
        f"({len(new)} newly embedded)"
    )


def _filing(ten_k: TenK) -> Filing:
    return Filing(form=TEN_K, filed_on=ten_k.filed_on)


@dataclass(frozen=True)
class AnnualFacts:
    """A Company's annual Financial Facts, and what Ingestion noticed while choosing them."""

    facts: list[ReportedFact]
    skipped: list[FinancialMetric]
    notes: list[str]


class IngestionFailure(Failure):
    """Why one Company could not be ingested; the message reads as a clause."""


class UnreadableSecData(IngestionFailure):
    """A value under a concept Ingestion reads does not fit SecValue."""

    def __init__(self, concept: str) -> None:
        super().__init__(f"the SEC's {concept} data has a value Ingestion cannot read")


class SecUnavailable(IngestionFailure):
    """The SEC answered with an error, or could not be reached."""


class SecCompany(BaseModel):
    """One entry in the SEC's company tickers file."""

    cik_str: int
    ticker: str
    title: str


# Validated as a whole: a file Ingestion cannot read gives no Company to trust.
SEC_COMPANIES = TypeAdapter(dict[str, SecCompany])


class SecValue(BaseModel):
    """One value in the SEC companyfacts response, under one concept and unit."""

    start: date | None = None
    end: date
    val: int
    accn: str  # Accession number of the Filing that reported it.
    fy: int | None = None  # The SEC's fiscal year for that Filing; not always right.
    form: str
    filed: date

    @property
    def is_annual_10k(self) -> bool:
        return (
            self.form == "10-K"
            and self.start is not None
            and (self.end - self.start).days in ANNUAL_DAYS
        )


# Validated per concept read, not the whole response: the hundreds of concepts
# Ingestion ignores never get the chance to fail it.
SEC_VALUES = TypeAdapter(list[SecValue])


def annual_facts(company: Company, companyfacts: dict[str, Any]) -> AnnualFacts:
    """The Company's annual Financial Facts, each from the 10-K that first reported it.

    Raises UnreadableSecData when a concept it reads holds a malformed value, and
    IngestionFailure when no Financial Metric has a value: storing nothing would
    replace the Company's previous Financial Facts with none.
    """
    us_gaap = companyfacts.get("facts", {}).get("us-gaap", {})
    per_metric = {
        metric: [
            [v for v in _usd_values(us_gaap, concept) if v.is_annual_10k] for concept in concepts
        ]
        for metric, concepts in CONCEPTS.items()
    }
    values = [v for per_concept in per_metric.values() for vs in per_concept for v in vs]
    own_period_end = _own_period_ends(values)
    naming = _naming_offset(values, own_period_end)
    facts: list[ReportedFact] = []
    skipped: list[FinancialMetric] = []
    notes: list[str] = []
    for metric, per_concept in per_metric.items():
        by_period: dict[date, SecValue] = {}
        for concept_values in per_concept:
            for value in _first_reports(concept_values, own_period_end):
                # Concepts come in order of preference: the first with a period keeps it.
                by_period.setdefault(value.end, value)
        if not by_period:
            skipped.append(metric)
            notes.append(
                f"skipped {metric}: no annual 10-K value under {_listed(CONCEPTS[metric])}"
            )
        by_fiscal_year, clashes = _by_fiscal_year(metric, by_period.values(), naming)
        notes.extend(clashes)
        facts.extend(
            _to_reported(company, metric, year, by_fiscal_year[year])
            for year in sorted(by_fiscal_year)
        )
    if not facts:
        raise IngestionFailure("the SEC has no annual 10-K value for any Financial Metric")
    return AnnualFacts(facts=facts, skipped=skipped, notes=notes)


def _usd_values(us_gaap: dict[str, Any], concept: str) -> list[SecValue]:
    try:
        return SEC_VALUES.validate_python(us_gaap.get(concept, {}).get("units", {}).get("USD", []))
    except ValidationError as error:
        raise UnreadableSecData(concept) from error


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"


def _by_fiscal_year(
    metric: FinancialMetric, values: Iterable[SecValue], naming: int
) -> tuple[dict[int, SecValue], list[str]]:
    """Name each period's Fiscal Year; when two periods share one, keep the later."""
    by_year: dict[int, SecValue] = {}
    clashes: list[str] = []
    for value in sorted(values, key=lambda v: v.end):
        fiscal_year = _year_named_by_end(value.end) + naming
        earlier = by_year.get(fiscal_year)
        if earlier is not None:
            clashes.append(
                f"{metric} has two periods in fiscal year {fiscal_year} (ending "
                f"{earlier.end} and {value.end}); kept the one ending {value.end}"
            )
        by_year[fiscal_year] = value
    return by_year, clashes


def _own_period_ends(values: Iterable[SecValue]) -> dict[str, date]:
    """Each 10-K's own period end: the latest one it reports under any concept.

    A 10-K also repeats earlier periods as comparatives; only its own period is the
    Fiscal Year the 10-K is about.
    """
    own: dict[str, date] = {}
    for value in values:
        own[value.accn] = max(own.get(value.accn, date.min), value.end)
    return own


def _naming_offset(values: list[SecValue], own_period_end: dict[str, date]) -> int:
    """How the Company names a Fiscal Year, relative to the year its period ends in.

    0 for Walmart (FY2026 ends January 2026), -1 for a Company that names a year
    ending in January after the year it started. Learned from the latest 10-K,
    because the SEC's `fy` is wrong in some older Filings (ADR 0003).
    """
    named = [
        (v.filed, v.fy, v.end)
        for v in values
        if v.end == own_period_end[v.accn] and v.fy is not None
    ]
    if not named:
        return 0
    _, fy, end = max(named)
    return fy - _year_named_by_end(end)


def _year_named_by_end(end: date) -> int:
    """The calendar year a period ends in, counting a 52/53-week year ending in the
    first days of January (e.g. 2022-01-01) as the year before."""
    return (end - timedelta(days=7)).year


def _first_reports(values: list[SecValue], own_period_end: dict[str, date]) -> list[SecValue]:
    """One value per period: from a 10-K whose own period it is, the first filed."""
    first: dict[date, SecValue] = {}
    for value in values:
        if value.end != own_period_end[value.accn]:
            continue
        earlier = first.get(value.end)
        if earlier is None or value.filed < earlier.filed:
            first[value.end] = value
    return list(first.values())


def _to_reported(
    company: Company, metric: FinancialMetric, fiscal_year: int, value: SecValue
) -> ReportedFact:
    return ReportedFact(
        fact=FinancialFact(
            ticker=company.ticker,
            metric=metric,
            fiscal_year=fiscal_year,
            period_end=value.end,
            value=value.val,
            unit="USD",
            filing=Filing(form=value.form, filed_on=value.filed),
        ),
        accession_number=value.accn,
    )


class _Spacer:
    """An httpx request hook that waits until `gap` seconds have passed since the last request."""

    def __init__(self, gap: float) -> None:
        self.gap = gap
        self.last: float | None = None

    def __call__(self, request: httpx.Request) -> None:
        if self.last is not None:
            time.sleep(max(0.0, self.last + self.gap - time.monotonic()))
        self.last = time.monotonic()


def companies_by_ticker(sec: httpx.Client) -> dict[str, Company]:
    """Every Company in the SEC's tickers file. Raises IngestionFailure."""
    try:
        entries = SEC_COMPANIES.validate_python(get_json(sec, COMPANY_TICKERS_URL))
    except ValidationError as error:
        raise IngestionFailure("the SEC sent an entry Ingestion cannot read") from error
    companies: dict[str, Company] = {}
    for entry in entries.values():
        try:
            ticker = TICKER.validate_python(entry.ticker)
        except ValidationError:
            continue  # Outside the Ticker pattern, so no question can name it.
        companies[ticker] = Company(cik=entry.cik_str, ticker=ticker, name=entry.title)
    return companies


def find_company(companies: dict[str, Company], ticker: str) -> Company | None:
    """The Company under `ticker` however it is written (brk-b), or None."""
    try:
        return companies.get(TICKER.validate_python(ticker))
    except ValidationError:
        return None


def get_text(sec: httpx.Client, url: str) -> str:
    """The page at `url`. Raises SecUnavailable."""
    return _get(sec, url).text


def _get(sec: httpx.Client, url: str) -> httpx.Response:
    try:
        return sec.get(url).raise_for_status()
    except httpx.HTTPStatusError as error:
        status = error.response
        raise SecUnavailable(
            f"the SEC answered {status.status_code} {status.reason_phrase}",
            passing=status_passes(status.status_code),
        ) from error
    except httpx.TransportError as error:
        raise SecUnavailable(f"could not reach the SEC ({error})", passing=True) from error


def get_json(sec: httpx.Client, url: str) -> Any:
    """The JSON at `url`. Raises SecUnavailable."""
    response = _get(sec, url)
    try:
        return response.json()
    except ValueError as error:  # json.JSONDecodeError, e.g. an HTML error page.
        raise SecUnavailable("the SEC answered with something other than JSON") from error
