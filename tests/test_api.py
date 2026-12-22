import json
import socket
import uuid

import pytest
from fastapi.testclient import TestClient
from google.auth.exceptions import RefreshError
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from stock_agent import api
from stock_agent.facts import GET_FINANCIAL_FACT_TOOL
from stock_agent.settings import LangfuseSettings, Settings
from stock_agent.tracing import Tracing

QUESTION = {"question": "What was Apple's revenue in FY2025?"}


def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Stand-in LLM: look up Apple's FY2025 revenue, then answer with it."""
    returns = [part for part in messages[-1].parts if isinstance(part, ToolReturnPart)]
    if not returns:
        args = {"ticker": "AAPL", "metric": "revenue", "fiscal_year": 2025}
        return ModelResponse(parts=[ToolCallPart(GET_FINANCIAL_FACT_TOOL, args)])
    fact = returns[0].content
    fact = json.loads(fact) if isinstance(fact, str) else fact
    final = {"text": "Apple's FY2025 revenue was US$416.2 billion.", "facts": [fact]}
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])


def must_not_be_called(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    raise AssertionError("the API called the model")


def client(function=respond, **kwargs) -> TestClient:
    settings = Settings(google_api_key=SecretStr("test-key"))
    return TestClient(api.create_app(settings, FunctionModel(function), **kwargs))


def test_a_question_is_answered_with_its_sources(ingest):
    assert ingest("AAPL") == 0

    response = client().post("/ask", json=QUESTION)

    assert response.status_code == 200
    body = response.json()
    assert body["answer"]["text"] == "Apple's FY2025 revenue was US$416.2 billion."
    assert body["answer"]["facts"][0]["value"] == 416_161_000_000
    assert body["sources"] == [
        "AAPL revenue FY2025 (period ended 2025-09-27): 416,161,000,000 USD — 10-K filed 2025-10-31"
    ]


@pytest.mark.parametrize("body", [{}, {"question": "  "}, {"question": "x" * 1001}])
def test_an_invalid_question_is_refused_without_asking_the_model(ingest, body):
    assert ingest("AAPL") == 0

    assert client(must_not_be_called).post("/ask", json=body).status_code == 422


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ModelHTTPError(503, "gemini", {"error": {"message": "overloaded"}}), "overloaded"),
        (RefreshError("invalid_grant"), "authentication with the service account failed"),
    ],
)
def test_a_model_failure_is_a_502_saying_why(ingest, error, expected):
    assert ingest("AAPL") == 0

    def fail(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise error

    response = client(fail).post("/ask", json=QUESTION)

    assert response.status_code == 502
    assert expected in response.json()["detail"]


@pytest.mark.parametrize("path", ["/ask", "/health"])
def test_an_empty_database_is_a_503_found_without_asking_the_model(empty_database, path):
    app = client(must_not_be_called)

    response = app.get(path) if path == "/health" else app.post(path, json=QUESTION)

    assert response.status_code == 503
    assert response.json()["detail"]


def test_an_unreachable_database_is_a_503_without_its_password(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:hunter2@localhost:1/stock")

    response = client(must_not_be_called).post("/ask", json=QUESTION)

    assert response.status_code == 503
    assert "hunter2" not in response.text


def test_health_is_ok_once_a_company_is_stored(ingest):
    assert ingest("AAPL") == 0

    response = client(must_not_be_called).get("/health")

    assert (response.status_code, response.json()) == (200, {"status": "ok"})


def langfuse(exporter: InMemorySpanExporter) -> Tracing:
    settings = LangfuseSettings(
        # The SDK reuses one client per public key, so each test needs its own.
        public_key=f"pk-{uuid.uuid4()}",
        secret_key=SecretStr("sk-test"),
        base_url="http://127.0.0.1:1",
    )
    return Tracing(settings, exporter)


def test_each_question_is_traced_and_sent_by_the_time_the_server_stops(ingest):
    assert ingest("AAPL") == 0
    spans = InMemorySpanExporter()

    with client(tracing=langfuse(spans), fetch_prompt=lambda: ("Be brief.", 7)) as app:
        assert app.post("/ask", json=QUESTION).status_code == 200
        assert app.post("/ask", json=QUESTION).status_code == 200

    roots = [span for span in spans.get_finished_spans() if span.parent is None]
    assert [span.name for span in roots] == ["stock-agent", "stock-agent"]


def test_traces_langfuse_refuses_leave_the_answer_and_warn_as_the_server_stops(ingest, caplog):
    class Refusing(InMemorySpanExporter):
        def export(self, spans):
            return SpanExportResult.FAILURE

    assert ingest("AAPL") == 0

    with client(tracing=langfuse(Refusing()), fetch_prompt=lambda: ("Be brief.", 7)) as app:
        assert app.post("/ask", json=QUESTION).status_code == 200

    assert "some traces were not sent to Langfuse" in caplog.text


def test_a_prompt_that_cannot_be_fetched_does_not_stop_the_answer(ingest, caplog):
    assert ingest("AAPL") == 0

    def fetch():
        raise RuntimeError("Langfuse is down")

    response = client(fetch_prompt=fetch).post("/ask", json=QUESTION)

    assert response.status_code == 200
    assert "uses the repository's instructions" in caplog.text


@pytest.mark.parametrize(
    ("variables", "expected"),
    [
        ({}, "GOOGLE_API_KEY is not set"),
        (
            {
                "STOCK_AGENT_MODEL": "google-cloud:gemini-3.6-flash",
                "GOOGLE_APPLICATION_CREDENTIALS": "pyproject.toml",
            },
            "GOOGLE_APPLICATION_CREDENTIALS",
        ),
    ],
)
def test_the_server_does_not_start_with_bad_settings(
    monkeypatch, capsys, tmp_path, variables, expected
):
    (tmp_path / "pyproject.toml").write_text("not a key")
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(api.uvicorn.Server, "run", lambda *args, **kwargs: pytest.fail("started"))

    assert api.main([]) == 2

    err = capsys.readouterr().err
    assert err.startswith("stock-api: ")
    assert expected in err


@pytest.fixture
def served(monkeypatch):
    """The addresses `main` starts serving on, without serving. Restores the commit it sets."""
    addresses = []
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("STOCK_AGENT_GIT_COMMIT", "abc123")
    monkeypatch.setattr(
        api.uvicorn.Server, "run", lambda _, sockets: addresses.append(sockets[0].getsockname())
    )
    return addresses


def test_the_server_listens_on_localhost_by_default(served):
    assert api.main(["--port", "0"]) == 0

    assert served[0][0] == "127.0.0.1"


def test_a_port_in_use_is_one_line_and_exit_2(served, capsys):
    with socket.create_server(("127.0.0.1", 0)) as other:
        port = other.getsockname()[1]
        assert api.main(["--port", str(port)]) == 2

    assert served == []
    assert f"stock-api: cannot listen on 127.0.0.1:{port}" in capsys.readouterr().err


def test_with_only_one_langfuse_key_the_server_starts_and_says_why(served, monkeypatch, capsys):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")

    assert api.main(["--port", "0"]) == 0

    assert len(served) == 1
    assert "stock-api: LANGFUSE_SECRET_KEY is not set" in capsys.readouterr().err


def test_an_unreadable_service_account_key_is_one_line_and_exit_2(
    monkeypatch, capsys, service_account_file
):
    service_account_file.chmod(0)
    monkeypatch.setenv("STOCK_AGENT_MODEL", "google-cloud:gemini-3.6-flash")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(service_account_file))

    assert api.main(["--port", "0"]) == 2

    assert "cannot be read (Permission denied)" in capsys.readouterr().err
