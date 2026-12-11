import hashlib
import json
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from fake_langfuse import BASE_URL, PROJECT_ID, FakeLangfuse
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from stock_agent.agent import agent
from stock_agent.evaluation import main
from stock_agent.experiment import DATASET_NAME
from stock_agent.facts import GET_FINANCIAL_FACT_TOOL
from stock_agent.prompt import repository_instructions

SAMPLES = Path(__file__).parent / "samples"

APPLE_FY2025_QUESTION = """\
- id: aapl-fy2025-revenue
  question: What was Apple's revenue in FY2025?
  expected_facts:
    - ticker: AAPL
      metric: revenue
      fiscal_year: 2025
      period_end: 2025-09-27
      value: 416161000000
"""


@pytest.fixture
def evals_dir(tmp_path) -> Path:
    """A golden dataset with one Apple question, and a snapshot holding Apple's SEC data."""
    evals = tmp_path / "evals"
    snapshot = evals / "snapshot"
    snapshot.mkdir(parents=True)
    (evals / "dataset.yaml").write_text(APPLE_FY2025_QUESTION)
    shutil.copy(SAMPLES / "company_tickers.json", snapshot / "company_tickers.json")
    shutil.copy(SAMPLES / "companyfacts-AAPL.json", snapshot / "CIK0000320193.json")
    return evals


@dataclass
class Langfuse:
    server: FakeLangfuse
    spans: InMemorySpanExporter


@pytest.fixture
def langfuse(monkeypatch) -> Langfuse:
    """Langfuse keys for a fake Langfuse. The SDK shares one client per public key, so each
    test gets its own key and with it its own client."""
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", f"pk-lf-{uuid.uuid4()}")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setenv("LANGFUSE_BASE_URL", BASE_URL)
    monkeypatch.setenv("STOCK_AGENT_GIT_COMMIT", "abc123")
    return Langfuse(FakeLangfuse(), InMemorySpanExporter())


@pytest.fixture
def model_key(monkeypatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")


def run_eval(evals_dir: Path, langfuse: Langfuse) -> int:
    return main(
        [],
        evals_dir=evals_dir,
        langfuse_transport=langfuse.server.transport,
        span_exporter=langfuse.spans,
    )


def llm_answering(
    tool_args: dict,
    seen_instructions: list | None = None,
    seen_questions: list | None = None,
) -> FunctionModel:
    """Stand-in LLM: call the data tool once, then answer with the Financial Fact it returned.
    Appends the instructions and the question it was given to the `seen_` lists."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if seen_instructions is not None:
            seen_instructions.append(info.instructions)
        if seen_questions is not None and len(messages) == 1:
            seen_questions.extend(
                part.content for part in messages[0].parts if isinstance(part, UserPromptPart)
            )
        returns = [p for p in messages[-1].parts if isinstance(p, ToolReturnPart)]
        if not returns:
            return ModelResponse(parts=[ToolCallPart(GET_FINANCIAL_FACT_TOOL, tool_args)])
        fact = returns[0].content
        if isinstance(fact, str):
            fact = json.loads(fact)
        final = {"text": "Apple's FY2025 revenue.", "facts": [fact]}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])

    return FunctionModel(respond)


APPLE_FY2025_REVENUE = {"ticker": "AAPL", "metric": "revenue", "fiscal_year": 2025}
# A real tool result for another Fiscal Year: it passes the source check but is the wrong
# answer to the FY2025 question.
APPLE_FY2026_REVENUE = {"ticker": "AAPL", "metric": "revenue", "fiscal_year": 2026}


def test_a_correct_answer_passes_and_exits_zero(
    model_key, capfd, evals_dir, langfuse, test_database
):
    with agent.override(model=llm_answering(APPLE_FY2025_REVENUE)):
        exit_code = run_eval(evals_dir, langfuse)

    out = capfd.readouterr().out
    assert exit_code == 0
    assert "PASS aapl-fy2025-revenue" in out
    assert "Facts pass rate: 1/1" in out


def test_a_wrong_financial_fact_fails_and_reports_expected_and_answered(
    model_key, capfd, evals_dir, langfuse, test_database
):
    with agent.override(model=llm_answering(APPLE_FY2026_REVENUE)):
        exit_code = run_eval(evals_dir, langfuse)

    out = capfd.readouterr().out
    assert exit_code == 1
    assert "FAIL aapl-fy2025-revenue: What was Apple's revenue in FY2025?" in out
    assert "expected: AAPL revenue FY2025 (period ended 2025-09-27): 416,161,000,000" in out
    assert "answered: AAPL revenue FY2026 (period ended 2026-09-26): 478,834,000,000" in out
    assert "Facts pass rate: 0/1" in out


def test_the_agent_answers_with_the_repositorys_instructions_and_writes_no_prompt(
    model_key, capfd, evals_dir, langfuse, test_database
):
    seen: list[str | None] = []

    with agent.override(model=llm_answering(APPLE_FY2025_REVENUE, seen)):
        assert run_eval(evals_dir, langfuse) == 0

    assert seen[0] is not None
    assert seen[0].startswith("You answer questions about US companies' reported financials.")
    # ADR 0004: only the push on main reads or writes prompts.
    assert not [r for r in langfuse.server.requests if "prompts" in r.url.path]


def test_loading_the_snapshot_sends_no_request_to_the_sec(
    monkeypatch, model_key, capfd, evals_dir, langfuse, test_database
):
    requested: list[str] = []
    monkeypatch.setattr(
        "httpx.HTTPTransport.handle_request",
        lambda self, request: requested.append(str(request.url)) or httpx.Response(500),
    )

    with agent.override(model=llm_answering(APPLE_FY2025_REVENUE)):
        assert run_eval(evals_dir, langfuse) == 0

    assert requested == []


def test_each_question_is_upserted_into_the_langfuse_dataset_by_its_id(
    model_key, capfd, evals_dir, langfuse, test_database
):
    with agent.override(model=llm_answering(APPLE_FY2025_REVENUE)):
        assert run_eval(evals_dir, langfuse) == 0
        dataset = evals_dir / "dataset.yaml"
        dataset.write_text(dataset.read_text().replace("What was Apple's", "How much was Apple's"))
        assert run_eval(evals_dir, langfuse) == 0

    assert list(langfuse.server.items) == ["aapl-fy2025-revenue"]
    item = langfuse.server.items["aapl-fy2025-revenue"]
    assert item["datasetName"] == DATASET_NAME
    assert item["status"] == "ACTIVE"
    assert item["input"] == {"question": "How much was Apple's revenue in FY2025?"}
    assert item["expectedOutput"] == {
        "facts": [
            {
                "ticker": "AAPL",
                "metric": "revenue",
                "fiscal_year": 2025,
                "period_end": "2025-09-27",
                "value": 416161000000,
            }
        ]
    }


def test_a_question_removed_from_the_file_is_archived_and_not_run(
    model_key, capfd, evals_dir, langfuse, test_database
):
    langfuse.server.add_item(DATASET_NAME, "removed-question", "What was Intel's revenue?")
    questions: list[str] = []

    with agent.override(model=llm_answering(APPLE_FY2025_REVENUE, seen_questions=questions)):
        assert run_eval(evals_dir, langfuse) == 0

    assert langfuse.server.items["removed-question"]["status"] == "ARCHIVED"
    assert langfuse.server.items["removed-question"]["input"] == {
        "question": "What was Intel's revenue?"
    }
    assert questions == ["What was Apple's revenue in FY2025?"]
    assert "removed-question" not in capfd.readouterr().out


def test_each_question_gets_a_trace_with_its_facts_score_and_the_run_its_pass_rate(
    model_key, capfd, evals_dir, langfuse, test_database
):
    with agent.override(model=llm_answering(APPLE_FY2026_REVENUE)):
        assert run_eval(evals_dir, langfuse) == 1

    spans = langfuse.spans.get_finished_spans()
    item_runs = [span for span in spans if span.name == "experiment-item-run"]
    assert len(item_runs) == 1
    trace_id = format(item_runs[0].context.trace_id, "032x")
    # The agent's own steps are in that trace, so a failure can be followed to its tool call.
    tool_calls = [
        span
        for span in spans
        if span.context.trace_id == item_runs[0].context.trace_id
        and GET_FINANCIAL_FACT_TOOL in span.name
    ]
    assert tool_calls

    item_score = next(s for s in langfuse.server.scores if s["name"] == "facts_correct")
    assert item_score["traceId"] == trace_id
    assert item_score["value"] == 0
    assert "expected AAPL revenue FY2025" in item_score["comment"]
    run_score = next(s for s in langfuse.server.scores if s["name"] == "facts_pass_rate")
    assert run_score["value"] == 0
    assert run_score["datasetRunId"]


def test_the_run_records_the_git_commit_and_a_hash_of_the_instructions(
    model_key, capfd, evals_dir, langfuse, test_database
):
    with agent.override(model=llm_answering(APPLE_FY2025_REVENUE)):
        assert run_eval(evals_dir, langfuse) == 0

    item_run = next(
        span for span in langfuse.spans.get_finished_spans() if span.name == "experiment-item-run"
    )
    metadata = json.dumps(dict(item_run.attributes or {}))
    assert "abc123" in metadata
    # sha256 of the instructions file, recomputed independently of the code under test.
    digest = hashlib.sha256(repository_instructions().encode()).hexdigest()
    assert digest in metadata


def test_the_report_ends_with_the_langfuse_experiment_link(
    model_key, capfd, evals_dir, langfuse, test_database
):
    with agent.override(model=llm_answering(APPLE_FY2025_REVENUE)):
        assert run_eval(evals_dir, langfuse) == 0

    last_line = capfd.readouterr().out.rstrip().splitlines()[-1]
    assert last_line.startswith(f"Langfuse experiment: {BASE_URL}/project/{PROJECT_ID}/")


def _llm_that_must_not_be_called() -> FunctionModel:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise AssertionError("stock-eval called the model despite a setup problem")

    return FunctionModel(respond)


def test_missing_model_credentials_fail_before_any_model_request(capfd, evals_dir, langfuse):
    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = run_eval(evals_dir, langfuse)

    err = capfd.readouterr().err
    assert exit_code == 2
    assert "GOOGLE_API_KEY is not set" in err
    assert "Traceback" not in err


def test_missing_langfuse_keys_fail_before_any_model_request(
    monkeypatch, model_key, capfd, evals_dir, langfuse
):
    monkeypatch.delenv("LANGFUSE_SECRET_KEY")

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = run_eval(evals_dir, langfuse)

    err = capfd.readouterr().err
    assert exit_code == 2
    assert "LANGFUSE_SECRET_KEY is not set" in err
    assert "Traceback" not in err


def test_an_unreachable_database_fails_before_any_model_request(
    monkeypatch, model_key, capfd, evals_dir, langfuse
):
    # Port 9 (discard) refuses connections on a developer machine and in CI.
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:stock@127.0.0.1:9/stock")

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = run_eval(evals_dir, langfuse)

    err = capfd.readouterr().err
    assert exit_code == 2
    assert "cannot connect to the database at 127.0.0.1:9" in err
    assert "Traceback" not in err
