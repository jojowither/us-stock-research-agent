import os
import socket
import threading
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg import sql
from pydantic_ai import models

from stock_agent import ingestion

models.ALLOW_MODEL_REQUESTS = False

# A separate database, so tests never touch data a developer ingested.
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://stock:stock@localhost:5432/stock_test"
)
TEST_SEC_USER_AGENT = "stock-agent tests tests@example.com"
SAMPLES = Path(__file__).parent / "samples"

# Trimmed real SEC responses, keyed by the URL Ingestion requests.
SEC_SAMPLES = {
    ingestion.COMPANY_TICKERS_URL: "company_tickers.json",
    ingestion.COMPANY_FACTS_URL.format(cik=320193): "companyfacts-AAPL.json",
    ingestion.COMPANY_FACTS_URL.format(cik=104169): "companyfacts-WMT.json",
    ingestion.COMPANY_FACTS_URL.format(cik=19617): "companyfacts-JPM.json",
    ingestion.COMPANY_FACTS_URL.format(cik=1067983): "companyfacts-BRK-B.json",
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    """Keep a developer's real .env and shell variables out of the tests."""
    monkeypatch.chdir(tmp_path)
    for name in (
        "GOOGLE_API_KEY",
        "STOCK_AGENT_MODEL",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "GOOGLE_CLOUD_LOCATION",
        "GOOGLE_CLOUD_PROJECT",
        "SEC_USER_AGENT",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        "LANGFUSE_BASE_URL",
        "STOCK_AGENT_GIT_COMMIT",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)


@pytest.fixture(scope="session")
def test_database() -> str:
    """Create the test database once if it does not exist yet."""
    base, name = TEST_DATABASE_URL.rsplit("/", 1)
    with psycopg.connect(f"{base}/postgres", autocommit=True) as conn:
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone() is None:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    return TEST_DATABASE_URL


@pytest.fixture
def empty_database(test_database):
    """Start from a database with no tables, as on a fresh clone."""
    with psycopg.connect(test_database) as conn:
        conn.execute("DROP TABLE IF EXISTS financial_facts, companies")
        conn.execute("DROP EXTENSION IF EXISTS vector")
    return test_database


@pytest.fixture
def sec_responses() -> dict[str, bytes]:
    """SEC response bodies by URL, from the samples; a test may add its own."""
    return {url: (SAMPLES / name).read_bytes() for url, name in SEC_SAMPLES.items()}


@pytest.fixture
def sec(monkeypatch, sec_responses):
    """Serve SEC requests from `sec_responses`, and only with the required User-Agent."""
    monkeypatch.setenv("SEC_USER_AGENT", TEST_SEC_USER_AGENT)

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["User-Agent"] == TEST_SEC_USER_AGENT
        body = sec_responses.get(str(request.url))
        if body is None:
            return httpx.Response(404)
        return httpx.Response(200, content=body)

    return httpx.MockTransport(respond)


@pytest.fixture
def ingest(empty_database, sec):
    """Run the stock-ingest entry point against the SEC samples."""

    def run(*tickers: str) -> int:
        # No spacing: the SEC is not really called, and one test checks the spacing.
        return ingestion.main(list(tickers), transport=sec, request_gap=0)

    return run


@pytest.fixture
def silent_server():
    """A Langfuse that accepts connections and never answers."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    accepted: list[socket.socket] = []
    stop = threading.Event()

    def accept() -> None:
        server.settimeout(0.1)
        while not stop.is_set():
            try:
                accepted.append(server.accept()[0])
            except TimeoutError:
                continue

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.getsockname()[1]}"
    stop.set()
    thread.join()
    for conn in accepted:
        conn.close()
    server.close()
