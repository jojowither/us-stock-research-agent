import json
import time
import uuid

import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from google.auth.exceptions import RefreshError
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai.exceptions import ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    RetryPromptPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from stock_agent.agent import agent
from stock_agent.cli import build_model, main
from stock_agent.facts import GET_FINANCIAL_FACT_TOOL
from stock_agent.prompt import PROMPT_NAME, FetchPrompt
from stock_agent.settings import Settings


@pytest.fixture(autouse=True)
def apple_in_database(ingest):
    """Every CLI test talks to a database holding Apple's ingested Financial Facts."""
    assert ingest("AAPL") == 0


def scripted_llm(tool_args: dict, answer_text: str) -> FunctionModel:
    """Stand-in LLM: call the data tool once, then answer with what it returned."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        returns = [p for p in messages[-1].parts if isinstance(p, ToolReturnPart)]
        if not returns:
            return ModelResponse(parts=[ToolCallPart(GET_FINANCIAL_FACT_TOOL, tool_args)])
        fact = returns[0].content
        if isinstance(fact, str):
            fact = json.loads(fact)
        final = {"text": answer_text, "facts": [fact]}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])

    return FunctionModel(respond)


def test_cli_prints_answer_and_the_financial_fact_it_used(monkeypatch, capfd):
    """FunctionModel drives the real MCP server over stdio; the Pydantic AI docs don't say so."""
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    llm = scripted_llm(
        {"ticker": "AAPL", "metric": "revenue", "fiscal_year": 2025},
        "Apple's FY2025 revenue was US$416.2 billion (period ended 2025-09-27).",
    )

    with agent.override(model=llm):
        exit_code = main(["What was Apple's revenue in FY2025?"])

    out = capfd.readouterr().out
    assert exit_code == 0
    assert "Apple's FY2025 revenue was US$416.2 billion" in out
    assert "AAPL revenue FY2025 (period ended 2025-09-27): 416,161,000,000 USD" in out
    assert "10-K filed 2025-10-31" in out


def test_the_model_is_given_the_instructions_reviewed_in_git(monkeypatch, capfd):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    seen: list[str | None] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(info.instructions)
        final = {"text": "No data needed.", "facts": []}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])

    with agent.override(model=FunctionModel(respond)):
        assert main(["What was Apple's latest revenue?"]) == 0

    # Written out, not read from the file, so a lost or emptied file fails here.
    assert seen[0] is not None
    assert seen[0].startswith("You answer questions about US companies' reported financials.")
    assert "List every Financial Fact you used in `facts`" in seen[0]


def _llm_that_must_not_be_called() -> FunctionModel:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise AssertionError("the CLI called the model despite invalid settings")

    return FunctionModel(respond)


def test_cli_fails_fast_with_a_clear_message_when_the_api_key_is_missing(capfd):
    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = main(["What was Apple's latest revenue?"])

    err = capfd.readouterr().err
    assert exit_code == 2
    assert "GOOGLE_API_KEY is not set" in err
    assert "Traceback" not in err


def test_cli_rejects_a_non_gemini_model_setting(monkeypatch, capfd):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("STOCK_AGENT_MODEL", "openai:gpt-6")

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = main(["What was Apple's latest revenue?"])

    err = capfd.readouterr().err
    assert exit_code == 2
    assert "only Gemini models are supported" in err


def _replace_the_real_fact(real: dict) -> list[dict]:
    return [{**real, "value": 999_000_000_000}]


def _add_an_invented_fact(real: dict) -> list[dict]:
    return [real, {**real, "ticker": "MSFT", "value": 999_000_000_000}]


@pytest.mark.parametrize("first_answer_facts", [_replace_the_real_fact, _add_an_invented_fact])
def test_cli_never_prints_a_financial_fact_the_tool_did_not_return(
    monkeypatch, capfd, first_answer_facts
):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    real_fact: dict = {}

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        last = messages[-1].parts
        output_tool = info.output_tools[0].name
        # The output validator's rejection comes back as the output tool's result.
        if any(
            isinstance(p, ToolReturnPart | RetryPromptPart) and p.tool_name == output_tool
            for p in last
        ):
            final = {"text": "Corrected answer.", "facts": [real_fact]}
            return ModelResponse(parts=[ToolCallPart(output_tool, final)])
        returns = [
            p
            for p in last
            if isinstance(p, ToolReturnPart) and p.tool_name == GET_FINANCIAL_FACT_TOOL
        ]
        if not returns:
            args = {"ticker": "AAPL", "metric": "revenue"}
            return ModelResponse(parts=[ToolCallPart(GET_FINANCIAL_FACT_TOOL, args)])
        content = returns[0].content
        returned = json.loads(content) if isinstance(content, str) else content
        assert isinstance(returned, dict)
        real_fact.update(returned)
        final = {"text": "Invented answer.", "facts": first_answer_facts(real_fact)}
        return ModelResponse(parts=[ToolCallPart(output_tool, final)])

    with agent.override(model=FunctionModel(respond)):
        exit_code = main(["What was Apple's latest revenue?"])

    out = capfd.readouterr().out
    assert exit_code == 0
    assert "Corrected answer." in out
    assert "999,000,000,000" not in out
    assert "478,834,000,000 USD" in out


def test_cli_says_plainly_when_data_is_unavailable(monkeypatch, capfd):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    seen_errors: list[str] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        # A tool error comes back as a tool return marked "retried", carrying the error text.
        errors = [
            p
            for p in messages[-1].parts
            if isinstance(p, ToolReturnPart) and p.outcome == "retried"
        ]
        if not errors:
            args = {"ticker": "TSLA", "metric": "revenue"}
            return ModelResponse(parts=[ToolCallPart(GET_FINANCIAL_FACT_TOOL, args)])
        seen_errors.append(str(errors[0].content))
        final = {"text": "No revenue data for TSLA: it has not been ingested.", "facts": []}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])

    with agent.override(model=FunctionModel(respond)):
        exit_code = main(["What was Tesla's latest revenue?"])

    out = capfd.readouterr().out
    assert exit_code == 0
    assert seen_errors[0] == (
        "No Financial Facts for TSLA: no Company with this ticker has been ingested."
    )
    assert "No revenue data for TSLA" in out
    assert "Sources:" not in out


def _failing_llm(error: Exception) -> FunctionModel:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise error

    return FunctionModel(respond)


GEMINI_QUOTA_BODY = {
    "error": {
        "code": 429,
        "message": "You exceeded your current quota.\n* Quota exceeded for metric: requests",
        "status": "RESOURCE_EXHAUSTED",
        "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure"}],
    }
}


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            ModelHTTPError(status_code=429, model_name="gemini-3.8-flash", body=GEMINI_QUOTA_BODY),
            "the model request failed (HTTP 429: You exceeded your current quota.). "
            "Try again later.",
        ),
        (
            ModelHTTPError(status_code=503, model_name="gemini-3.8-flash", body="overloaded"),
            "the model request failed (HTTP 503: overloaded). Try again later.",
        ),
        (
            UnexpectedModelBehavior("Exceeded maximum output retries (1)"),
            "the model did not produce a valid answer (Exceeded maximum output retries (1)).",
        ),
        (
            RefreshError("invalid_grant: Invalid JWT Signature."),
            "authentication with the service account failed "
            "(invalid_grant: Invalid JWT Signature.)",
        ),
    ],
    ids=["quota", "overloaded", "no-valid-answer", "auth"],
)
def test_cli_prints_a_short_readable_error_when_the_llm_call_fails(
    monkeypatch, capfd, error, expected
):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")

    with agent.override(model=_failing_llm(error)):
        exit_code = main(["What was Apple's latest revenue?"])

    err = capfd.readouterr().err
    assert exit_code == 1
    assert f"stock-agent: {expected}" in err
    assert "RESOURCE_EXHAUSTED" not in err
    assert "Traceback" not in err


def test_cli_answers_after_several_unavailable_lookups(monkeypatch, capfd):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    unknown = ["TSLA", "NVDA", "AMZN"]

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if unknown:
            args = {"ticker": unknown.pop(0), "metric": "revenue"}
            return ModelResponse(parts=[ToolCallPart(GET_FINANCIAL_FACT_TOOL, args)])
        final = {"text": "No revenue data for TSLA, NVDA or AMZN.", "facts": []}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])

    with agent.override(model=FunctionModel(respond)):
        exit_code = main(["Compare Tesla, Nvidia and Amazon revenue."])

    assert exit_code == 0
    assert "No revenue data for TSLA, NVDA or AMZN." in capfd.readouterr().out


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


def test_cli_answers_with_a_service_account_and_no_api_key(
    monkeypatch, capfd, service_account_file
):
    monkeypatch.setenv("STOCK_AGENT_MODEL", "google-cloud:gemini-3.6-flash")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(service_account_file))
    llm = scripted_llm({"ticker": "AAPL", "metric": "revenue"}, "Apple's FY2026 revenue.")

    with agent.override(model=llm):
        exit_code = main(["What was Apple's latest revenue?"])

    assert exit_code == 0
    assert "Apple's FY2026 revenue." in capfd.readouterr().out


def test_google_cloud_model_authenticates_with_the_service_account(
    monkeypatch, service_account_file
):
    monkeypatch.setenv("STOCK_AGENT_MODEL", "google-cloud:gemini-3.6-flash")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(service_account_file))

    model = build_model(Settings())

    assert model.system == "google-cloud"
    assert model.model_name == "gemini-3.6-flash"


def test_google_model_authenticates_with_the_api_key(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")

    model = build_model(Settings())

    assert model.system == "google"


@pytest.mark.parametrize(
    ("credentials", "expected"),
    [
        (None, "GOOGLE_APPLICATION_CREDENTIALS is not set"),
        ("missing.json", "GOOGLE_APPLICATION_CREDENTIALS: no service account key file at"),
    ],
)
def test_cli_explains_a_missing_service_account_key(monkeypatch, capfd, credentials, expected):
    monkeypatch.setenv("STOCK_AGENT_MODEL", "google-cloud:gemini-3.6-flash")
    if credentials is not None:
        monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", credentials)

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = main(["What was Apple's latest revenue?"])

    err = capfd.readouterr().err
    assert exit_code == 2
    assert expected in err
    assert "Traceback" not in err


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("{}", "missing fields"),
        ("not json", "Expecting value"),
    ],
    ids=["missing-fields", "not-json"],
)
def test_cli_explains_an_invalid_service_account_key(monkeypatch, capfd, tmp_path, content, reason):
    key_file = tmp_path / "broken.json"
    key_file.write_text(content)
    monkeypatch.setenv("STOCK_AGENT_MODEL", "google-cloud:gemini-3.6-flash")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(key_file))

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = main(["What was Apple's latest revenue?"])

    err = capfd.readouterr().err
    assert exit_code == 2
    assert f"GOOGLE_APPLICATION_CREDENTIALS: {key_file} is not a valid service account key" in err
    assert reason in err
    assert "Traceback" not in err


def test_cli_reports_an_unreachable_database_without_asking_the_model(monkeypatch, capfd):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@localhost:1/stock")

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = main(["What was Apple's latest revenue?"])

    [line] = capfd.readouterr().err.splitlines()
    assert exit_code == 2
    assert line.startswith("stock-agent: cannot connect to the database at localhost:1 (")
    assert line.endswith("Start it with `docker compose up -d`")
    assert "secret" not in line


@pytest.mark.parametrize(
    "emptied_by",
    [
        "DROP TABLE passages, financial_facts, companies",
        "TRUNCATE passages, financial_facts, companies",
    ],
    ids=["never ingested", "tables empty"],
)
def test_cli_reports_an_empty_database_without_asking_the_model(
    monkeypatch, capfd, test_database, emptied_by
):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    with psycopg.connect(test_database) as conn:
        conn.execute(emptied_by)

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = main(["What was Apple's latest revenue?"])

    assert exit_code == 2
    assert capfd.readouterr().err == (
        "stock-agent: no Companies are stored yet; ingest them with `uv run stock-ingest`\n"
    )


def test_cli_reports_a_malformed_database_url_without_its_password(monkeypatch, capfd):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@localhost:5432/stock?bogus=1")

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = main(["What was Apple's latest revenue?"])

    assert exit_code == 2
    assert capfd.readouterr().err == (
        "stock-agent: DATABASE_URL is not a valid Postgres connection URL, "
        "e.g. postgresql://stock:stock@localhost:5432/stock\n"
    )


# Tracing: spans go to an in-memory exporter in place of Langfuse.

QUESTION = "What was Apple's revenue in FY2025?"
ANSWER = "Apple's FY2025 revenue was US$416.2 billion (period ended 2025-09-27)."
# What a fake Langfuse serves as version 3 of the production prompt.
CUSTOM_INSTRUCTIONS = "Answer about US companies from get_financial_fact results only."


@pytest.fixture
def langfuse_keys(monkeypatch):
    """Langfuse keys no real project knows. A fresh public key per test, because the SDK
    keeps one client per public key for the whole process."""
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", f"pk-lf-test-{uuid.uuid4()}")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")


def ask(
    exporter: SpanExporter | None = None,
    fetch_prompt: FetchPrompt = lambda: (CUSTOM_INSTRUCTIONS, 3),
    llm: FunctionModel | None = None,
) -> int:
    llm = llm or scripted_llm({"ticker": "AAPL", "metric": "revenue", "fiscal_year": 2025}, ANSWER)
    with agent.override(model=llm):
        return main([QUESTION], span_exporter=exporter, fetch_prompt=fetch_prompt)


def attribute(span: ReadableSpan, name: str) -> object:
    assert span.attributes is not None
    return span.attributes.get(name)


def test_a_run_sends_one_trace_with_the_model_and_tool_calls(langfuse_keys, monkeypatch, capfd):
    monkeypatch.setenv("STOCK_AGENT_GIT_COMMIT", "0123abc")
    exporter = InMemorySpanExporter()

    assert ask(exporter) == 0

    spans = exporter.get_finished_spans()
    contexts = [span.get_span_context() for span in spans]
    assert len({context.trace_id for context in contexts if context is not None}) == 1
    names = [span.name for span in spans]
    assert names.count("chat function:respond:") == 2
    [tool_call] = [span for span in spans if span.name == "execute_tool get_financial_fact"]
    assert json.loads(str(attribute(tool_call, "gen_ai.tool.call.arguments"))) == {
        "ticker": "AAPL",
        "metric": "revenue",
        "fiscal_year": 2025,
    }
    assert "416161000000" in str(attribute(tool_call, "gen_ai.tool.call.result"))

    [root] = [span for span in spans if span.parent is None]
    assert attribute(root, "langfuse.trace.name") == "stock-agent"
    assert attribute(root, "langfuse.observation.input") == QUESTION
    assert attribute(root, "langfuse.observation.output") == ANSWER
    assert "0123abc" in str(attribute(root, "langfuse.trace.metadata.git_commit"))
    captured = capfd.readouterr()
    assert ANSWER in captured.out
    assert _cli_lines(captured.err) == []


def test_without_langfuse_keys_nothing_is_traced_and_the_output_is_unchanged(monkeypatch, capfd):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    exporter = InMemorySpanExporter()

    assert ask(exporter) == 0

    captured = capfd.readouterr()
    assert exporter.get_finished_spans() == ()
    # The MCP server logs its start-up to stderr; the CLI itself adds nothing.
    assert "stock-agent:" not in captured.err
    assert captured.out.startswith(ANSWER + "\n\nSources:\n")


@pytest.mark.parametrize(
    ("variable", "missing"),
    [
        ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"),
        ("LANGFUSE_SECRET_KEY", "LANGFUSE_PUBLIC_KEY"),
    ],
)
def test_with_only_one_langfuse_key_the_run_answers_untraced_and_says_why(
    monkeypatch, capfd, variable, missing
):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv(variable, "set")
    exporter = InMemorySpanExporter()

    assert ask(exporter) == 0

    captured = capfd.readouterr()
    assert exporter.get_finished_spans() == ()
    assert ANSWER in captured.out
    assert _cli_lines(captured.err) == [
        f"stock-agent: {missing} is not set, so this run is not traced"
    ]


def test_a_blank_langfuse_key_counts_as_unset(monkeypatch, capfd):
    """`LANGFUSE_PUBLIC_KEY=` left empty in .env must not send traces with an empty key."""
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "  ")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    exporter = InMemorySpanExporter()

    assert ask(exporter) == 0

    captured = capfd.readouterr()
    assert exporter.get_finished_spans() == ()
    assert _cli_lines(captured.err) == [
        "stock-agent: LANGFUSE_PUBLIC_KEY is not set, so this run is not traced"
    ]


@pytest.mark.parametrize(
    "url", ["jp.cloud.langfuse.com", "ftp://jp.cloud.langfuse.com", "https://"]
)
def test_cli_rejects_a_malformed_langfuse_url_before_asking_the_model(
    langfuse_keys, monkeypatch, capfd, url
):
    monkeypatch.setenv("LANGFUSE_BASE_URL", url)

    exit_code = ask(InMemorySpanExporter())

    captured = capfd.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert captured.err == (
        f"stock-agent: LANGFUSE_BASE_URL must be an http(s) URL such as "
        f"https://jp.cloud.langfuse.com, got {url!r}\n"
    )


def _cli_lines(err: str) -> list[str]:
    """The CLI's own stderr lines, without the MCP server's start-up log."""
    return [line for line in err.splitlines() if line.startswith("stock-agent:")]


def _llm_recording_instructions(seen: list[str | None]) -> FunctionModel:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(info.instructions)
        final = {"text": ANSWER, "facts": []}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])

    return FunctionModel(respond)


def test_the_run_uses_the_production_prompt_and_links_its_version(langfuse_keys):
    exporter = InMemorySpanExporter()
    seen: list[str | None] = []

    assert ask(exporter, llm=_llm_recording_instructions(seen)) == 0

    assert seen == [CUSTOM_INSTRUCTIONS]
    [chat] = [span for span in exporter.get_finished_spans() if span.name.startswith("chat ")]
    assert attribute(chat, "langfuse.observation.prompt.name") == PROMPT_NAME
    assert attribute(chat, "langfuse.observation.prompt.version") == 3
    [root] = [span for span in exporter.get_finished_spans() if span.parent is None]
    assert attribute(root, "langfuse.trace.metadata.prompt_fallback") is None


PROMPT_NOT_FETCHED = (
    "stock-agent: the production prompt could not be fetched from Langfuse, "
    "so this run uses the repository's instructions"
)


def test_when_the_prompt_cannot_be_fetched_the_run_uses_the_repository_copy(langfuse_keys, capfd):
    exporter = InMemorySpanExporter()
    seen: list[str | None] = []

    def langfuse_down() -> tuple[str, int]:
        raise ConnectionError("Langfuse is unreachable")

    exit_code = ask(exporter, fetch_prompt=langfuse_down, llm=_llm_recording_instructions(seen))

    captured = capfd.readouterr()
    assert exit_code == 0
    assert ANSWER in captured.out
    assert _cli_lines(captured.err) == [PROMPT_NOT_FETCHED]
    assert seen[0] is not None
    assert seen[0].startswith("You answer questions about US companies' reported financials.")
    spans = exporter.get_finished_spans()
    assert all(attribute(span, "langfuse.observation.prompt.name") is None for span in spans)
    [root] = [span for span in spans if span.parent is None]
    assert attribute(root, "langfuse.trace.metadata.prompt_fallback") == "true"


def test_without_langfuse_keys_no_prompt_is_fetched(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    fetches: list[str] = []

    def fetch() -> tuple[str, int]:
        fetches.append("fetched")
        return CUSTOM_INSTRUCTIONS, 3

    seen: list[str | None] = []
    assert ask(fetch_prompt=fetch, llm=_llm_recording_instructions(seen)) == 0

    assert fetches == []
    assert seen[0] is not None
    assert seen[0].startswith("You answer questions about US companies' reported financials.")


class RefusingExporter(SpanExporter):
    """Stands in for a Langfuse that answers every export with an error."""

    def export(self, spans) -> SpanExportResult:
        return SpanExportResult.FAILURE


TRACE_NOT_SENT = "stock-agent: the trace was not sent to Langfuse; the answer is unaffected"


def test_when_langfuse_refuses_the_trace_the_answer_is_printed_with_one_warning(
    langfuse_keys, capfd
):
    exit_code = ask(RefusingExporter())

    captured = capfd.readouterr()
    assert exit_code == 0
    assert ANSWER in captured.out
    assert _cli_lines(captured.err) == [TRACE_NOT_SENT]
    assert "Traceback" not in captured.err


def test_a_silent_langfuse_delays_the_run_by_two_short_timeouts(
    langfuse_keys, monkeypatch, capfd, silent_server
):
    """The real prompt fetch and exporter against a Langfuse that never answers: each
    gives up after about two seconds instead of the SDKs' defaults (several retries,
    10 s exports, a 30 s flush)."""
    monkeypatch.setenv("LANGFUSE_BASE_URL", silent_server)
    llm = scripted_llm({"ticker": "AAPL", "metric": "revenue", "fiscal_year": 2025}, ANSWER)

    started = time.monotonic()
    with agent.override(model=llm):
        exit_code = main([QUESTION])
    elapsed = time.monotonic() - started

    captured = capfd.readouterr()
    assert exit_code == 0
    assert ANSWER in captured.out
    assert _cli_lines(captured.err) == [PROMPT_NOT_FETCHED, TRACE_NOT_SENT]
    # About 2 s for the fetch, 2 s for the flush, and the run itself.
    assert elapsed < 7


def test_when_langfuse_is_unreachable_the_answer_is_printed_with_one_warning(
    langfuse_keys, monkeypatch, capfd, caplog
):
    """The real exporter and prompt fetch, against a port nothing listens on."""
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://127.0.0.1:1")
    llm = scripted_llm({"ticker": "AAPL", "metric": "revenue", "fiscal_year": 2025}, ANSWER)

    with agent.override(model=llm):
        exit_code = main([QUESTION])

    captured = capfd.readouterr()
    assert exit_code == 0
    assert ANSWER in captured.out
    assert _cli_lines(captured.err) == [PROMPT_NOT_FETCHED, TRACE_NOT_SENT]
    assert "Traceback" not in captured.err
    assert "127.0.0.1" not in captured.err
    # Uncaptured, the SDKs' own log records would reach stderr as several more lines.
    assert [
        r.name for r in caplog.records if r.name.startswith(("langfuse", "opentelemetry"))
    ] == []
