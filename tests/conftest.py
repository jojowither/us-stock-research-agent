import asyncio
import hashlib
import json
import os
import socket
import threading
from dataclasses import replace
from pathlib import Path

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from psycopg import sql
from pydantic import SecretStr
from pydantic_ai import models
from pydantic_ai.embeddings import TestEmbeddingModel

from stock_agent import db, ingestion, price_ingestion
from stock_agent.evaluation import read_snapshot
from stock_agent.filings import SUBMISSIONS_URL
from stock_agent.passages import EMBEDDING_DIMENSIONS
from stock_agent.settings import IngestSettings

models.ALLOW_MODEL_REQUESTS = False

# Made-up Companies, calls and releases for the earnings_signals tests.
pytest_plugins = ["signals_fixtures", "signals_api_fixtures", "ui_fixtures"]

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


# Real SEC files kept once in the evaluation snapshot, served to the tests as well.
SNAPSHOT = Path(__file__).parents[1] / "evals" / "snapshot"
AAPL_TEN_K_URL = (
    "https://www.sec.gov/Archives/edgar/data/320193/000032019326000026/aapl-20260926.htm"
)
SNAPSHOT_SEC_URLS = [SUBMISSIONS_URL.format(cik=320193), AAPL_TEN_K_URL]


class CountingEmbeddingModel(TestEmbeddingModel):
    """A test embedding at the stored dimensions that behaves like a remote model: each
    request takes a moment, its client is bound to one event loop, and each text gets a
    vector of its own (`vector`). Counts the texts embedded and the requests in flight."""

    def __init__(self) -> None:
        super().__init__(dimensions=EMBEDDING_DIMENSIONS)
        self.embedded: list[str] = []
        self.in_flight = 0
        self.most_in_flight = 0
        # Raised by the next request instead of embedding, when set.
        self.failure: Exception | None = None

    def new_process(self) -> None:
        """Forget the event loop, as a model built by a new process has never run on one."""
        self.loop: asyncio.AbstractEventLoop | None = None

    @staticmethod
    def vector(text: str) -> list[float]:
        mark = int(hashlib.sha256(text.encode()).hexdigest()[:4], 16) / 65536
        return [1.0] * (EMBEDDING_DIMENSIONS - 1) + [mark]

    async def embed(self, inputs, *, input_type, settings=None):
        # A real model's HTTP client is bound to the event loop it first ran on.
        loop = asyncio.get_running_loop()
        self.loop = getattr(self, "loop", None) or loop
        if loop is not self.loop:
            raise RuntimeError("Event loop is closed")
        if self.failure is not None:
            raise self.failure
        texts = [inputs] if isinstance(inputs, str) else list(inputs)
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            await asyncio.sleep(0.001)
        finally:
            self.in_flight -= 1
        self.embedded.extend(texts)
        result = await super().embed(texts, input_type=input_type, settings=settings)
        return replace(result, embeddings=[self.vector(text) for text in texts])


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
        "STOCK_AGENT_EMBEDDING_MODEL",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "GOOGLE_CLOUD_LOCATION",
        "GOOGLE_CLOUD_PROJECT",
        "SEC_USER_AGENT",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_SECRET_KEY",
        "LANGFUSE_BASE_URL",
        "STOCK_AGENT_GIT_COMMIT",
        "TIINGO_API_KEY",
        "ALPHA_VANTAGE_KEY",
        "ALPHA_VANTAGE_DAILY_REQUESTS",
        "SIGNALS_MODEL",
        "WEB_DIR",
        "BACKUP_DIR",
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
        conn.execute("DROP SCHEMA IF EXISTS earnings CASCADE")
        conn.execute(db.drop_tables_sql())
        conn.execute("DROP EXTENSION IF EXISTS vector")
    return test_database


@pytest.fixture
def sec_responses() -> dict[str, bytes]:
    """SEC response bodies by URL, from the samples; a test may add its own."""
    responses = {url: (SAMPLES / name).read_bytes() for url, name in SEC_SAMPLES.items()}
    for url in SNAPSHOT_SEC_URLS:
        content = read_snapshot(SNAPSHOT, url)
        assert content is not None, url
        responses[url] = content
    return responses


@pytest.fixture
def sec(monkeypatch, sec_responses):
    """Serve SEC requests from `sec_responses`, and only with the required User-Agent."""
    monkeypatch.setenv("SEC_USER_AGENT", TEST_SEC_USER_AGENT)

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["User-Agent"] == TEST_SEC_USER_AGENT
        url = str(request.url)
        body = sec_responses.get(url) or _minimal_filing(url)
        if body is None:
            return httpx.Response(404)
        return httpx.Response(200, content=body)

    return httpx.MockTransport(respond)


# A Company without a saved 10-K gets this one, so tests about its Financial Facts need
# no 10-K of their own: one Item 1A long enough to be the Risk Factors.
MINIMAL_TEN_K = (
    "<html><body><div>Item 1A. Risk Factors</div>"
    # Distinct paragraphs: text repeated on many pages is dropped as a header or footer.
    + "".join(
        f"<div>The Company faces the {a}{b} risk, which could harm its business.</div>"
        for a in "abcdefghij"
        for b in "abcdefghijkl"
    )
    + "<div>Item 1B. Unresolved Staff Comments</div><div>None.</div></body></html>"
)


def _minimal_filing(url: str) -> bytes | None:
    """The SEC's answer for a Company with no saved submissions listing or 10-K."""
    if url.startswith(SUBMISSIONS_URL.split("CIK")[0]):
        cik = int(url.rsplit("CIK", 1)[1].removesuffix(".json"))
        recent = {
            # The Company's own CIK in the accession number keeps each Filing distinct.
            "accessionNumber": [f"{cik:010d}-26-000001"],
            "form": ["10-K"],
            "primaryDocument": ["minimal.htm"],
            "filingDate": ["2026-02-01"],
            "reportDate": ["2025-12-31"],
        }
        return json.dumps({"filings": {"recent": recent}}).encode()
    if url.endswith("26000001/minimal.htm"):
        return MINIMAL_TEN_K.encode()
    return None


def ingest_settings() -> IngestSettings:
    """Ingestion's settings from the environment, with a model key that only needs to be set."""
    return IngestSettings(google_api_key=SecretStr("test-key"))


@pytest.fixture
def embedding_model() -> CountingEmbeddingModel:
    return CountingEmbeddingModel()


@pytest.fixture
def ingest(empty_database, sec, embedding_model):
    """Run the stock-ingest entry point against the SEC samples and a stand-in embedding
    model. The model credentials only need to be set, and only for Ingestion: a test may
    check what another command does without them."""

    def run(*tickers: str) -> int:
        # Each stock-ingest is a process of its own, with a model of its own.
        embedding_model.new_process()
        # No spacing: the SEC is not really called, and one test checks the spacing.
        return ingestion.main(
            list(tickers),
            transport=sec,
            request_gap=0,
            settings=ingest_settings(),
            embedding_model=embedding_model,
        )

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


@pytest.fixture
def service_account_file(tmp_path):
    """A well-formed service account key that no real Google Cloud project knows."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    path = tmp_path / "service-account.json"
    path.write_text(
        json.dumps(
            {
                "type": "service_account",
                "project_id": "test-project",
                "private_key_id": "test",
                "private_key": pem,
                "client_email": "agent@test-project.iam.gserviceaccount.com",
                "client_id": "1",
                "token_uri": "https://oauth2.googleapis.com/token",
            }
        )
    )
    return path


TEST_TIINGO_TOKEN = "test-tiingo-token"


def tiingo_day(day: str, close: float, adj_close: float) -> dict:
    """One Trading Day as Tiingo's end-of-day prices answer it. Every price in the tests is
    made up: Tiingo's licence forbids sharing real ones (ADR 0006)."""
    return {
        "date": f"{day}T00:00:00.000Z",
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "volume": 1000,
        "adjOpen": adj_close,
        "adjHigh": adj_close,
        "adjLow": adj_close,
        "adjClose": adj_close,
        "adjVolume": 1000,
        "divCash": 0.0,
        "splitFactor": 1.0,
    }


def about_companies(out: str) -> list[str]:
    """What price Ingestion printed, without its line on the bytes received."""
    return [line for line in out.splitlines() if not line.startswith("Tiingo sent ")]


# Synthetic Share Prices and Adjusted Closes for AAPL around the end of June 2026.
AAPL_PRICES = [
    tiingo_day("2026-06-26", 201.5, 200.25),
    tiingo_day("2026-06-29", 203.75, 202.5),
    tiingo_day("2026-06-30", 205.125, 203.875),
    tiingo_day("2026-07-01", 204.0, 202.75),
    tiingo_day("2026-07-02", 206.5, 205.25),
    tiingo_day("2026-07-06", 208.0, 206.75),
]


@pytest.fixture
def tiingo_prices() -> dict[str, list[dict]]:
    """Tiingo's end-of-day history by Tiingo ticker; a test may add or change its own."""
    return {"AAPL": list(AAPL_PRICES)}


@pytest.fixture
def tiingo(monkeypatch, tiingo_prices):
    """Serve Tiingo's end-of-day prices from `tiingo_prices`, only with the token in the
    Authorization header; record each request."""
    monkeypatch.setenv("TIINGO_API_KEY", TEST_TIINGO_TOKEN)
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.headers.get("Authorization") != f"Token {TEST_TIINGO_TOKEN}":
            return httpx.Response(401, json={"detail": "Invalid token."})
        prefix = "/tiingo/daily/"
        path = request.url.path
        if request.url.host != "api.tiingo.com" or not path.startswith(prefix):
            return httpx.Response(404)
        ticker = path.removeprefix(prefix).removesuffix("/prices")
        if ticker not in tiingo_prices:
            return httpx.Response(404, json={"detail": f"Error: Ticker '{ticker}' not found"})
        start = request.url.params["startDate"]
        days = [day for day in tiingo_prices[ticker] if day["date"][:10] >= start]
        return httpx.Response(200, json=days)

    transport = httpx.MockTransport(respond)
    transport.requests = requests  # type: ignore[attr-defined]
    return transport


@pytest.fixture
def ingest_prices(tiingo):
    """Run the stock-ingest-prices entry point against `tiingo`."""

    def run(*tickers: str) -> int:
        return price_ingestion.main(list(tickers), transport=tiingo)

    return run
