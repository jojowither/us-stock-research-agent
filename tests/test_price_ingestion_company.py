"""Seam: one Company's price Ingestion, as an Airflow task runs it. Its failure says
whether waiting could help: a passing one is retried, a lasting one is not."""

import httpx
import psycopg
import pytest
from conftest import tiingo_day
from test_price_ingestion import share_price

from stock_agent import db, price_ingestion

pytestmark = pytest.mark.anyio


@pytest.fixture
def apple(ingest, tiingo_prices):
    """AAPL is a stored Company, and Tiingo has prices for it."""
    assert ingest("AAPL") == 0
    tiingo_prices["AAPL"] = [tiingo_day("2026-06-30", 205.25, 205.25)]


def test_a_company_is_ingested_and_the_summary_returned(apple, tiingo):
    summary = price_ingestion.ingest_company("AAPL", transport=tiingo)

    assert summary == "AAPL: stored the prices of 1 Trading Days"


def _unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("no route to host", request=request)


def _answering(status: int):
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status)

    respond.__name__ = f"answering_{status}"
    return respond


@pytest.mark.parametrize(
    ("respond", "reason"),
    [
        (_answering(429), "Tiingo answered 429 Too Many Requests"),
        (_answering(500), "Tiingo answered 500 Internal Server Error"),
        (_answering(503), "Tiingo answered 503 Service Unavailable"),
        (_unreachable, "could not reach Tiingo (no route to host)"),
    ],
    ids=lambda value: getattr(value, "__name__", "reason"),
)
async def test_a_failure_waiting_can_fix_is_passing_and_keeps_the_previous_prices(
    apple, tiingo, respond, reason
):
    price_ingestion.ingest_company("AAPL", transport=tiingo)

    with pytest.raises(price_ingestion.PriceIngestionFailure) as failure:
        price_ingestion.ingest_company("AAPL", transport=httpx.MockTransport(respond))

    assert str(failure.value) == f"AAPL: {reason}, so its previous prices were kept"
    assert failure.value.passing
    assert await share_price("AAPL", "2026-06-30") == "205.25"


def _not_json(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text="<html>maintenance</html>")


@pytest.mark.parametrize(
    ("respond", "reason"),
    [
        (_answering(401), "Tiingo answered 401 Unauthorized"),
        (_answering(403), "Tiingo answered 403 Forbidden"),
        (_answering(404), "Tiingo answered 404 Not Found"),
        (_not_json, "Tiingo answered with something other than JSON"),
    ],
    ids=lambda value: getattr(value, "__name__", "reason"),
)
async def test_a_failure_waiting_cannot_fix_is_lasting_and_keeps_the_previous_prices(
    apple, tiingo, respond, reason
):
    price_ingestion.ingest_company("AAPL", transport=tiingo)

    with pytest.raises(price_ingestion.PriceIngestionFailure) as failure:
        price_ingestion.ingest_company("AAPL", transport=httpx.MockTransport(respond))

    assert str(failure.value) == f"AAPL: {reason}, so its previous prices were kept"
    assert not failure.value.passing
    assert await share_price("AAPL", "2026-06-30") == "205.25"


@pytest.mark.parametrize(
    ("ticker", "message"),
    [
        ("MSFT", "MSFT: not ingested yet; run `uv run stock-ingest MSFT` first"),
        ("not a ticker", "not a ticker: not a ticker"),
    ],
)
def test_a_ticker_with_no_stored_company_is_lasting_and_never_asks_tiingo(
    apple, tiingo, ticker, message
):
    with pytest.raises(price_ingestion.PriceIngestionFailure) as failure:
        price_ingestion.ingest_company(ticker, transport=tiingo)

    assert str(failure.value) == message
    assert not failure.value.passing
    assert tiingo.requests == []


def test_an_unreachable_database_is_passing(tiingo, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@localhost:1/stock")

    with pytest.raises(price_ingestion.PriceIngestionFailure) as failure:
        price_ingestion.ingest_company("AAPL", transport=tiingo)

    assert str(failure.value).startswith("AAPL: cannot connect to the database at localhost:1 (")
    assert "secret" not in str(failure.value)
    assert failure.value.passing


def test_a_missing_token_is_lasting_and_found_before_any_request(apple, tiingo, monkeypatch):
    monkeypatch.delenv("TIINGO_API_KEY")

    with pytest.raises(price_ingestion.PriceIngestionFailure) as failure:
        price_ingestion.ingest_company("AAPL", transport=tiingo)

    assert str(failure.value).startswith("AAPL: TIINGO_API_KEY is not set.")
    assert not failure.value.passing
    assert tiingo.requests == []


@pytest.mark.parametrize(
    ("error", "passing"),
    [
        (psycopg.OperationalError("server closed the connection unexpectedly"), True),
        (psycopg.errors.CheckViolation("new row violates check constraint"), False),
    ],
    ids=["connection-lost", "statement-refused"],
)
def test_a_database_error_while_storing_passes_only_if_the_connection_failed(
    apple, tiingo, monkeypatch, error, passing
):
    def fail(*args):
        raise error

    monkeypatch.setattr(db, "save_share_prices", fail)

    with pytest.raises(price_ingestion.PriceIngestionFailure) as failure:
        price_ingestion.ingest_company("AAPL", transport=tiingo)

    assert str(failure.value).startswith("AAPL: the database refused its prices (")
    assert failure.value.passing is passing
