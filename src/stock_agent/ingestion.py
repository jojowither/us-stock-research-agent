import argparse
import sys
from collections.abc import Iterable
from datetime import date
from typing import Any

import httpx
from pydantic import ValidationError

from stock_agent import db
from stock_agent.db import Company, ReportedFact
from stock_agent.facts import Filing, FinancialFact, FinancialMetric
from stock_agent.settings import IngestSettings, explain

COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"

# XBRL concepts per Financial Metric, in order of preference: for each period the
# first concept with a value wins.
CONCEPTS: dict[FinancialMetric, list[str]] = {
    FinancialMetric.REVENUE: [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
    ],
    FinancialMetric.NET_INCOME: ["NetIncomeLoss"],
}

# A Fiscal Year is 52 or 53 weeks, or a calendar year: 364 to 371 days. The margin
# also drops quarters and nine-month year-to-date values.
ANNUAL_DAYS = range(350, 380)


def main(argv: list[str] | None = None, *, transport: httpx.BaseTransport | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="stock-ingest", description="Copy Financial Facts from the SEC into Postgres."
    )
    parser.add_argument("tickers", nargs="+", metavar="TICKER")
    args = parser.parse_args(argv)

    try:
        settings = IngestSettings()
    except ValidationError as error:
        for problem in error.errors():
            print(f"stock-ingest: {explain(problem)}", file=sys.stderr)
        return 2

    headers = {"User-Agent": settings.sec_user_agent}
    with (
        httpx.Client(headers=headers, transport=transport, timeout=30) as sec,
        db.connect(settings.database_url) as conn,
    ):
        db.apply_schema(conn)
        companies = _companies_by_ticker(sec)
        failed = False
        for ticker in args.tickers:
            company = companies.get(ticker.strip().upper())
            if company is None:
                print(f"stock-ingest: {ticker}: no SEC Company has this ticker", file=sys.stderr)
                failed = True
                continue
            facts = annual_facts(company, _get_json(sec, COMPANY_FACTS_URL.format(cik=company.cik)))
            db.save_company(conn, company, facts)
            print(f"{company.ticker}: stored {len(facts)} Financial Facts")
    return 1 if failed else 0


def annual_facts(company: Company, companyfacts: dict[str, Any]) -> list[ReportedFact]:
    """The Company's annual Financial Facts, each from the 10-K that first reported it."""
    us_gaap = companyfacts.get("facts", {}).get("us-gaap", {})
    reported: list[ReportedFact] = []
    for metric, concepts in CONCEPTS.items():
        per_concept = [
            [
                entry
                for entry in us_gaap.get(concept, {}).get("units", {}).get("USD", [])
                if entry.get("form") == "10-K" and _is_annual(entry)
            ]
            for concept in concepts
        ]
        own_period_end = _own_period_ends(entry for entries in per_concept for entry in entries)
        by_fiscal_year: dict[int, ReportedFact] = {}
        for entries in per_concept:
            for entry in _first_reports(entries, own_period_end):
                # Concepts come in order of preference: the first to cover a year keeps it.
                by_fiscal_year.setdefault(entry["fy"], _to_reported(company, metric, entry))
        reported.extend(by_fiscal_year[year] for year in sorted(by_fiscal_year))
    return reported


def _own_period_ends(entries: Iterable[dict[str, Any]]) -> dict[str, str]:
    """Each 10-K's own period end: the latest one it reports under any of the concepts.

    A 10-K also repeats earlier periods as comparatives, and its `fy` names the
    10-K's own Fiscal Year, so only its own period carries the right Fiscal Year.
    """
    own: dict[str, str] = {}
    for entry in entries:
        own[entry["accn"]] = max(own.get(entry["accn"], ""), entry["end"])
    return own


def _first_reports(
    entries: list[dict[str, Any]], own_period_end: dict[str, str]
) -> list[dict[str, Any]]:
    """One entry per period: from a 10-K whose own period it is, the first filed."""
    first: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if entry["end"] != own_period_end[entry["accn"]]:
            continue
        earlier = first.get(entry["end"])
        if earlier is None or entry["filed"] < earlier["filed"]:
            first[entry["end"]] = entry
    return list(first.values())


def _is_annual(entry: dict[str, Any]) -> bool:
    if "start" not in entry:
        return False
    days = (date.fromisoformat(entry["end"]) - date.fromisoformat(entry["start"])).days
    return days in ANNUAL_DAYS


def _to_reported(company: Company, metric: FinancialMetric, entry: dict[str, Any]) -> ReportedFact:
    return ReportedFact(
        fact=FinancialFact(
            ticker=company.ticker,
            metric=metric,
            fiscal_year=entry["fy"],
            period_end=date.fromisoformat(entry["end"]),
            value=entry["val"],
            unit="USD",
            filing=Filing(form=entry["form"], filed_on=date.fromisoformat(entry["filed"])),
        ),
        accession_number=entry["accn"],
    )


def _companies_by_ticker(sec: httpx.Client) -> dict[str, Company]:
    return {
        row["ticker"].upper(): Company(
            cik=row["cik_str"], ticker=row["ticker"].upper(), name=row["title"]
        )
        for row in _get_json(sec, COMPANY_TICKERS_URL).values()
    }


def _get_json(sec: httpx.Client, url: str) -> dict[str, Any]:
    response = sec.get(url)
    response.raise_for_status()
    return response.json()
