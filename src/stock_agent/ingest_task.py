"""stock-ingest-task: one step of scheduled Ingestion, as an Airflow task runs it in the
package's own environment (ADR 0007). The exit code tells Airflow whether to retry."""

import argparse
import sys

import httpx
import psycopg
from pydantic import ValidationError
from pydantic_ai.embeddings import EmbeddingModel

from earnings_signals import call_ingestion
from earnings_signals.call_turn import ingest_calls_in_turn
from stock_agent import db, ingestion, price_ingestion
from stock_agent.error_text import first_line
from stock_agent.ingestion import SEC_REQUEST_GAP
from stock_agent.passing import Failure, database_passes
from stock_agent.settings import DatabaseSettings, IngestSettings, explain

# sysexits.h's EX_TEMPFAIL: the step may succeed if run again later.
PASSING = 75
SETUP = 2
LASTING = 1


def main(
    argv: list[str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    request_gap: float = SEC_REQUEST_GAP,
    calls_gap: float = call_ingestion.REQUEST_GAP,
    ingest_settings: IngestSettings | None = None,
    embedding_model: EmbeddingModel | None = None,
) -> int:
    """Run one step. Tests replace the outside services through the keyword arguments."""
    parser = argparse.ArgumentParser(
        prog="stock-ingest-task",
        description="One step of scheduled Ingestion. Exits 75 when a retry may succeed.",
    )
    steps = parser.add_subparsers(dest="step", required=True)
    steps.add_parser("stored-companies", help="List the stored Companies' tickers")
    steps.add_parser("default-companies", help="List the tickers stock-ingest ingests by default")
    for step, what in [("prices", "Share Prices"), ("sec", "Financial Facts and Passages")]:
        steps.add_parser(step, help=f"Ingest one Company's {what}").add_argument("ticker")
    steps.add_parser("calls", help="Ingest one day's earnings call transcripts and EPS results")
    args = parser.parse_args(argv)

    try:
        match args.step:
            case "stored-companies":
                for ticker in _stored_tickers():
                    print(ticker)
            case "default-companies":
                for ticker in ingestion.DEFAULT_TICKERS:
                    print(ticker)
            case "prices":
                print(price_ingestion.ingest_company(args.ticker, transport=transport))
            case "sec":
                ingestion.ingest_company(
                    args.ticker,
                    transport=transport,
                    request_gap=request_gap,
                    settings=ingest_settings,
                    embedding_model=embedding_model,
                )
            case "calls":
                result = ingest_calls_in_turn(transport=transport, request_gap=calls_gap)
                if result.summary:
                    print(result.summary)
                return _report(result.failures)
            case step:
                parser.error(f"unknown step {step!r}")
    except Failure as error:
        return _report([error])
    return 0


def _report(failures: list[Failure]) -> int:
    """Print each failure on a line; the exit code: 75 when a retry may help with any."""
    for failure in failures:
        print(f"stock-ingest-task: {failure}", file=sys.stderr)
    if any(failure.passing for failure in failures):
        return PASSING
    if any(failure.setup for failure in failures):
        return SETUP
    return LASTING if failures else 0


def _stored_tickers() -> list[str]:
    """The stored Companies' tickers, after creating the tables if needed. Raises Failure."""
    try:
        settings = DatabaseSettings()
    except ValidationError as error:
        problems = "; ".join(explain(problem) for problem in error.errors())
        raise Failure(problems, setup=True) from None
    try:
        conn = db.connect(settings.database_url)
    except db.DatabaseUnreachable as error:
        raise Failure(str(error), passing=True, setup=True) from error
    with conn:
        try:
            db.apply_schema(conn)
            return [company.ticker for company in db.stored_companies(conn)]
        except psycopg.Error as error:
            raise Failure(
                f"the database could not list the stored Companies ({first_line(error)})",
                passing=database_passes(error),
                setup=True,
            ) from error
