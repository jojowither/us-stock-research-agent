"""Seam: one Company's SEC Ingestion, as an Airflow task runs it. Its failure says whether
waiting could help: a passing one is retried, a lasting one is not."""

import httpx
import psycopg
import pytest
from conftest import AAPL_TEN_K_URL, ingest_settings
from pydantic_ai.exceptions import ModelConnectionError, ModelHTTPError
from test_ingestion import stored_facts

from stock_agent import db, ingestion, passages


@pytest.fixture
def ingest_company(empty_database, sec, embedding_model):
    """Ingest one Company against the SEC samples, printing to `report`'s list."""

    def run(ticker: str, *, transport=sec, model=embedding_model) -> list[str]:
        model.new_process()
        lines: list[str] = []
        ingestion.ingest_company(
            ticker,
            transport=transport,
            request_gap=0,
            settings=ingest_settings(),
            embedding_model=model,
            report=lines.append,
        )
        return lines

    return run


def test_a_company_is_ingested_and_what_was_stored_reported(ingest_company, empty_database):
    lines = ingest_company("AAPL")

    assert lines[0] == "AAPL: stored 36 Financial Facts, skipped 0 Financial Metrics"
    assert lines[-1] == (
        "AAPL: stored 39 Passages of Item 1A from the 10-K filed 2026-11-03 (39 newly embedded)"
    )
    assert stored_facts(empty_database, "AAPL")


def test_a_rerun_embeds_no_passage_already_embedded(ingest_company, embedding_model):
    ingest_company("AAPL")

    lines = ingest_company("AAPL")

    assert lines[-1].endswith("(0 newly embedded)")


def _failing(sec, part: str, respond):
    """The SEC samples, except that a request whose URL holds `part` gets `respond`."""

    def route(request: httpx.Request) -> httpx.Response:
        if part in str(request.url):
            return respond(request)
        return sec.handle_request(request)

    return httpx.MockTransport(route)


def _answering(status: int):
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status)

    respond.__name__ = f"answering_{status}"
    return respond


def _unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("no route to host", request=request)


def _not_json(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text="<html>maintenance</html>")


@pytest.mark.parametrize(
    ("respond", "reason", "passing"),
    [
        (_answering(429), "the SEC answered 429 Too Many Requests", True),
        (_answering(503), "the SEC answered 503 Service Unavailable", True),
        (_unreachable, "could not reach the SEC (no route to host)", True),
        (_answering(403), "the SEC answered 403 Forbidden", False),
        (_answering(404), "the SEC answered 404 Not Found", False),
        (_not_json, "the SEC answered with something other than JSON", False),
    ],
    ids=lambda value: getattr(value, "__name__", None),
)
def test_a_financial_facts_failure_says_whether_waiting_can_fix_it_and_keeps_the_data(
    ingest_company, empty_database, sec, respond, reason, passing
):
    ingest_company("AAPL")
    before = stored_facts(empty_database, "AAPL")

    with pytest.raises(ingestion.IngestionFailure) as failure:
        ingest_company("AAPL", transport=_failing(sec, "companyfacts", respond))

    assert str(failure.value) == f"AAPL: {reason}, so nothing was stored for it"
    assert failure.value.passing is passing
    assert stored_facts(empty_database, "AAPL") == before


@pytest.mark.parametrize(
    ("respond", "passing"),
    [(_answering(503), True), (_answering(404), False)],
    ids=lambda value: getattr(value, "__name__", None),
)
def test_a_tickers_file_failure_says_whether_waiting_can_fix_it(
    ingest_company, sec, respond, passing
):
    with pytest.raises(ingestion.IngestionFailure) as failure:
        ingest_company("AAPL", transport=_failing(sec, "company_tickers", respond))

    assert str(failure.value).startswith("AAPL: the SEC answered ")
    assert str(failure.value).endswith(" for its tickers file, so nothing was stored for it")
    assert failure.value.passing is passing


def test_an_unknown_ticker_is_lasting(ingest_company):
    with pytest.raises(ingestion.IngestionFailure) as failure:
        ingest_company("ZZZZ")

    assert str(failure.value) == "ZZZZ: no SEC Company has this ticker"
    assert not failure.value.passing


@pytest.mark.parametrize(
    ("model_error", "passing"),
    [
        (ModelHTTPError(429, "gemini-embedding-2", {"error": {"message": "Slow down."}}), True),
        (ModelHTTPError(503, "gemini-embedding-2", {"error": {"message": "Overloaded."}}), True),
        (ModelHTTPError(400, "gemini-embedding-2", {"error": {"message": "Bad input."}}), False),
        (ModelConnectionError("gemini-embedding-2", "connection reset"), True),
    ],
    ids=["rate-limited", "unavailable", "rejected", "unreachable"],
)
def test_a_passages_failure_after_stored_financial_facts_raises_and_keeps_them(
    ingest_company, empty_database, embedding_model, model_error, passing
):
    embedding_model.failure = model_error

    with pytest.raises(ingestion.IngestionFailure) as failure:
        ingest_company("AAPL")

    assert str(failure.value).startswith("AAPL: Passages not updated: embedding failed: ")
    assert failure.value.passing is passing
    assert stored_facts(empty_database, "AAPL")


def test_a_10k_without_item_1a_is_lasting(ingest_company, sec_responses):
    sec_responses[AAPL_TEN_K_URL] = b"<html><body>No risk factors here.</body></html>"

    with pytest.raises(ingestion.IngestionFailure) as failure:
        ingest_company("AAPL")

    assert str(failure.value).startswith("AAPL: Passages not updated: ")
    assert not failure.value.passing


def test_an_unreachable_database_is_passing(sec, monkeypatch, embedding_model):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@localhost:1/stock")

    with pytest.raises(ingestion.IngestionFailure) as failure:
        ingestion.ingest_company(
            "AAPL", transport=sec, settings=ingest_settings(), embedding_model=embedding_model
        )

    assert str(failure.value).startswith("AAPL: cannot connect to the database at localhost:1 (")
    assert "secret" not in str(failure.value)
    assert failure.value.passing


def test_a_missing_user_agent_is_lasting_and_found_before_any_request(
    empty_database, sec, monkeypatch, embedding_model
):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    requests: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return sec.handle_request(request)

    with pytest.raises(ingestion.IngestionFailure) as failure:
        ingestion.ingest_company(
            "AAPL", transport=httpx.MockTransport(record), embedding_model=embedding_model
        )

    assert str(failure.value).startswith("AAPL: SEC_USER_AGENT")
    assert not failure.value.passing
    assert requests == []


def test_a_database_refusing_the_schema_is_a_lasting_setup_failure(ingest_company, empty_database):
    # A view where the companies table should be: the schema cannot reference it.
    with db.connect(empty_database) as conn:
        conn.execute("CREATE VIEW companies AS SELECT 1::bigint AS cik")
    try:
        with pytest.raises(ingestion.IngestionFailure) as failure:
            ingest_company("AAPL")
    finally:
        with db.connect(empty_database) as conn:
            conn.execute("DROP VIEW companies")

    assert str(failure.value) == (
        'AAPL: the database refused the schema (referenced relation "companies" is not a table)'
    )
    assert not failure.value.passing
    assert failure.value.setup


def test_an_embedding_model_that_cannot_be_built_is_a_lasting_setup_failure(
    empty_database, sec, monkeypatch
):
    def refuse(settings):
        raise ValueError("STOCK_AGENT_EMBEDDING_MODEL: no such model")

    monkeypatch.setattr(passages, "build_embedding_model", refuse)

    with pytest.raises(ingestion.IngestionFailure) as failure:
        ingestion.ingest_company("AAPL", transport=sec, settings=ingest_settings())

    assert str(failure.value) == "AAPL: STOCK_AGENT_EMBEDDING_MODEL: no such model"
    assert not failure.value.passing
    assert failure.value.setup


@pytest.mark.parametrize(
    ("error", "passing"),
    [
        (psycopg.OperationalError("server closed the connection unexpectedly"), True),
        (psycopg.errors.CheckViolation("new row violates check constraint"), False),
    ],
    ids=["connection-lost", "statement-refused"],
)
def test_a_database_error_while_storing_passes_only_if_the_connection_failed(
    ingest_company, monkeypatch, error, passing
):
    def fail(*args):
        raise error

    monkeypatch.setattr(db, "save_company", fail)

    with pytest.raises(ingestion.IngestionFailure) as failure:
        ingest_company("AAPL")

    assert str(failure.value).startswith("AAPL: the database refused its Financial Facts (")
    assert failure.value.passing is passing
