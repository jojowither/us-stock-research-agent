"""stock-ingest-prices: copy each stored Company's daily prices from Tiingo into Postgres."""

import argparse
import json
import sys
from datetime import datetime
from decimal import Decimal

import httpx
import psycopg
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from stock_agent import db
from stock_agent.db import Company, DailyPrice
from stock_agent.error_text import first_line
from stock_agent.facts import Ticker
from stock_agent.settings import PriceIngestSettings, explain

PRICES_URL = "https://api.tiingo.com/tiingo/daily/{ticker}/prices"
# Without a start date Tiingo answers only the latest Trading Day; this one predates every
# history it holds, so one request returns all of it.
HISTORY_START = "1900-01-01"


class TiingoDay(BaseModel):
    """One Trading Day of Tiingo's end-of-day prices, the fields Ingestion keeps."""

    date: datetime
    close: Decimal
    adj_close: Decimal = Field(alias="adjClose")


TIINGO_DAYS = TypeAdapter(list[TiingoDay])
TICKER = TypeAdapter(Ticker)


class PriceIngestionFailure(Exception):
    """One Company's prices could not be ingested; the message says why in one line."""


def main(
    argv: list[str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    settings: PriceIngestSettings | None = None,
) -> int:
    """Ingest the given Companies' prices. Tests and `stock-eval` serve Tiingo's answers
    through `transport`; `stock-eval` passes its own `settings`."""
    parser = argparse.ArgumentParser(
        prog="stock-ingest-prices",
        description="Copy the daily prices of already ingested Companies from Tiingo.",
    )
    parser.add_argument(
        "tickers",
        nargs="*",
        metavar="TICKER",
        help="Companies to ingest, already ingested by stock-ingest (default: all of them)",
    )
    args = parser.parse_args(argv)

    try:
        settings = settings or PriceIngestSettings()
    except ValidationError as error:
        for problem in error.errors():
            print(f"stock-ingest-prices: {explain(problem)}", file=sys.stderr)
        return 2
    try:
        conn = db.connect(settings.database_url)
    except db.DatabaseUnreachable as error:
        print(f"stock-ingest-prices: {error}", file=sys.stderr)
        return 2

    headers = {"Authorization": f"Token {settings.tiingo_api_key.get_secret_value()}"}
    with conn, httpx.Client(headers=headers, transport=transport, timeout=30) as tiingo:
        try:
            db.apply_schema(conn)
        except psycopg.Error as error:
            print(
                f"stock-ingest-prices: the database refused the schema ({first_line(error)})",
                file=sys.stderr,
            )
            return 2
        try:
            tickers = args.tickers or [company.ticker for company in db.stored_companies(conn)]
        except psycopg.Error as error:
            print(
                "stock-ingest-prices: the database could not list the stored Companies "
                f"({first_line(error)})",
                file=sys.stderr,
            )
            return 2
        if not tickers:
            print(
                "stock-ingest-prices: no Companies are stored yet; ingest them with "
                "`uv run stock-ingest` first",
                file=sys.stderr,
            )
            return 1
        failed = False
        for ticker in tickers:
            try:
                company = _stored_company(conn, TICKER.validate_python(ticker))
            except ValidationError:
                print(f"stock-ingest-prices: {ticker}: not a ticker", file=sys.stderr)
                failed = True
                continue
            except PriceIngestionFailure as error:
                print(
                    f"stock-ingest-prices: {ticker}: {error}, so its previous prices were kept",
                    file=sys.stderr,
                )
                failed = True
                continue
            if company is None:
                print(
                    f"stock-ingest-prices: {ticker}: not ingested yet; run "
                    f"`uv run stock-ingest {ticker}` first",
                    file=sys.stderr,
                )
                failed = True
                continue
            try:
                print(f"{company.ticker}: {_ingest(tiingo, conn, company)}")
            except PriceIngestionFailure as error:
                print(
                    f"stock-ingest-prices: {company.ticker}: {error}, so its previous prices "
                    "were kept",
                    file=sys.stderr,
                )
                failed = True
    return 1 if failed else 0


def _stored_company(conn: psycopg.Connection, ticker: str) -> Company | None:
    """The stored Company under `ticker`, or None; raises PriceIngestionFailure."""
    try:
        # In a savepoint of its own, so a failed read leaves the other Companies' work intact.
        with conn.transaction():
            return db.find_company(conn, ticker)
    except psycopg.Error as error:
        raise PriceIngestionFailure(
            f"the database could not look it up ({first_line(error)})"
        ) from error


def _ingest(tiingo: httpx.Client, conn: psycopg.Connection, company: Company) -> str:
    """Replace the Company's stored prices with Tiingo's full history. Returns what was
    stored; raises PriceIngestionFailure."""
    days = _history(tiingo, company.ticker)
    if not days:
        raise PriceIngestionFailure("Tiingo has no prices for it")
    prices = [DailyPrice(day.date.date(), day.close, day.adj_close) for day in days]
    try:
        db.save_share_prices(conn, company.cik, prices)
    except psycopg.Error as error:
        raise PriceIngestionFailure(
            f"the database refused its prices ({first_line(error)})"
        ) from error
    return f"stored the prices of {len(prices)} Trading Days"


def _history(tiingo: httpx.Client, ticker: str) -> list[TiingoDay]:
    # Tiingo writes a share class with a hyphen (BRK-B), since a dot would read as a file
    # extension in its URLs.
    url = PRICES_URL.format(ticker=ticker.replace(".", "-"))
    try:
        response = tiingo.get(url, params={"startDate": HISTORY_START}).raise_for_status()
    except httpx.HTTPStatusError as error:
        response = error.response
        raise PriceIngestionFailure(
            f"Tiingo answered {response.status_code} {response.reason_phrase}"
        ) from error
    except httpx.TransportError as error:
        raise PriceIngestionFailure(f"could not reach Tiingo ({error})") from error
    try:
        # Decimal, so a price is stored exactly as Tiingo wrote it.
        body = json.loads(response.content, parse_float=Decimal)
    except ValueError as error:  # json.JSONDecodeError, e.g. an HTML error page.
        raise PriceIngestionFailure("Tiingo answered with something other than JSON") from error
    try:
        return TIINGO_DAYS.validate_python(body)
    except ValidationError as error:
        raise PriceIngestionFailure("Tiingo sent a Trading Day Ingestion cannot read") from error
