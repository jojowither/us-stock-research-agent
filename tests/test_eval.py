import json
import shutil
from pathlib import Path

import httpx
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from stock_agent.agent import agent
from stock_agent.evaluation import main
from stock_agent.facts import GET_FINANCIAL_FACT_TOOL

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


def llm_answering(tool_args: dict, seen_instructions: list | None = None) -> FunctionModel:
    """Stand-in LLM: call the data tool once, then answer with the Financial Fact it returned.
    Appends the instructions it was given to `seen_instructions`."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if seen_instructions is not None:
            seen_instructions.append(info.instructions)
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


def test_a_correct_answer_passes_and_exits_zero(monkeypatch, capfd, evals_dir, test_database):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")

    with agent.override(model=llm_answering(APPLE_FY2025_REVENUE)):
        exit_code = main([], evals_dir=evals_dir)

    out = capfd.readouterr().out
    assert exit_code == 0
    assert "PASS aapl-fy2025-revenue" in out
    assert "Facts pass rate: 1/1" in out


def test_a_wrong_financial_fact_fails_and_reports_expected_and_answered(
    monkeypatch, capfd, evals_dir, test_database
):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    # A real tool result for another Fiscal Year: it passes the source check but is the
    # wrong answer to the question.
    wrong_year = {"ticker": "AAPL", "metric": "revenue", "fiscal_year": 2026}

    with agent.override(model=llm_answering(wrong_year)):
        exit_code = main([], evals_dir=evals_dir)

    out = capfd.readouterr().out
    assert exit_code == 1
    assert "FAIL aapl-fy2025-revenue: What was Apple's revenue in FY2025?" in out
    assert "expected: AAPL revenue FY2025 (period ended 2025-09-27): 416,161,000,000" in out
    assert "answered: AAPL revenue FY2026 (period ended 2026-09-26): 478,834,000,000" in out
    assert "Facts pass rate: 0/1" in out


def test_the_agent_answers_with_the_repositorys_instructions_even_with_langfuse_keys(
    monkeypatch, capfd, evals_dir, test_database
):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    # Nothing listens here: a prompt fetch would fail and fall back, hiding the bug, so
    # the test asserts no connection is attempted at all.
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://127.0.0.1:9")
    requested: list[str] = []
    monkeypatch.setattr(
        "httpx.HTTPTransport.handle_request",
        lambda self, request: requested.append(str(request.url)) or httpx.Response(500),
    )
    seen: list[str | None] = []

    with agent.override(model=llm_answering(APPLE_FY2025_REVENUE, seen)):
        assert main([], evals_dir=evals_dir) == 0

    assert seen[0] is not None
    assert seen[0].startswith("You answer questions about US companies' reported financials.")
    assert requested == []


def test_loading_the_snapshot_sends_no_request_to_the_sec(
    monkeypatch, capfd, evals_dir, test_database
):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    requested: list[str] = []
    monkeypatch.setattr(
        "httpx.HTTPTransport.handle_request",
        lambda self, request: requested.append(str(request.url)) or httpx.Response(500),
    )

    with agent.override(model=llm_answering(APPLE_FY2025_REVENUE)):
        assert main([], evals_dir=evals_dir) == 0

    assert requested == []


def _llm_that_must_not_be_called() -> FunctionModel:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise AssertionError("stock-eval called the model despite a setup problem")

    return FunctionModel(respond)


def test_missing_model_credentials_fail_before_any_model_request(capfd, evals_dir):
    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = main([], evals_dir=evals_dir)

    err = capfd.readouterr().err
    assert exit_code == 2
    assert "GOOGLE_API_KEY is not set" in err
    assert "Traceback" not in err


def test_an_unreachable_database_fails_before_any_model_request(monkeypatch, capfd, evals_dir):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    # Port 9 (discard) refuses connections on a developer machine and in CI.
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:stock@127.0.0.1:9/stock")

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = main([], evals_dir=evals_dir)

    err = capfd.readouterr().err
    assert exit_code == 2
    assert "cannot connect to the database at 127.0.0.1:9" in err
    assert "Traceback" not in err
