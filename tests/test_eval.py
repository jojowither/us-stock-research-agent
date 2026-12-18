import hashlib
import json
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import yaml
from conftest import SNAPSHOT, SNAPSHOT_SEC_URLS, CountingEmbeddingModel
from fake_langfuse import BASE_URL, PROJECT_ID, FakeLangfuse
from fastmcp import Client
from fastmcp.exceptions import ToolError
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from stock_agent import db
from stock_agent.agent import agent
from stock_agent.evaluation import (
    eval_database_url,
    ingest_snapshot,
    ingest_synthetic_prices,
    load_dataset,
    main,
    snapshot_file,
)
from stock_agent.experiment import DATASET_NAME
from stock_agent.facts import GET_FINANCIAL_FACT_TOOL
from stock_agent.filing_text import SEARCH_FILINGS_TOOL
from stock_agent.ingestion import COMPANY_FACTS_URL, COMPANY_TICKERS_URL
from stock_agent.judge import judge, load_judge_instructions
from stock_agent.mcp_server import mcp
from stock_agent.prices import GET_PRICE_CHANGE_TOOL, GET_SHARE_PRICE_TOOL, PriceChange, SharePrice
from stock_agent.prompt import repository_instructions
from stock_agent.settings import ModelSettings

SAMPLES = Path(__file__).parent / "samples"
REPOSITORY_ROOT = Path(__file__).parents[1]
REPOSITORY_EVALS = REPOSITORY_ROOT / "evals"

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


def apple_facts_file(evals_dir: Path) -> Path:
    return snapshot_file(evals_dir / "snapshot", COMPANY_FACTS_URL.format(cik=320193))


JUDGE_INSTRUCTIONS = "Test judge: check the answer against the answer rules."


@pytest.fixture
def evals_dir(tmp_path) -> Path:
    """A golden dataset with one Apple question, and a snapshot holding Apple's SEC data."""
    evals = tmp_path / "evals"
    snapshot = evals / "snapshot"
    snapshot.mkdir(parents=True)
    (evals / "dataset.yaml").write_text(APPLE_FY2025_QUESTION)
    (evals / "judge.txt").write_text(JUDGE_INSTRUCTIONS)
    files = [
        (SAMPLES / "company_tickers.json", COMPANY_TICKERS_URL),
        (SAMPLES / "companyfacts-AAPL.json", COMPANY_FACTS_URL.format(cik=320193)),
        *((snapshot_file(SNAPSHOT, url), url) for url in SNAPSHOT_SEC_URLS),
    ]
    for source, url in files:
        file = snapshot_file(snapshot, url)
        file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, file)
    prices = evals / "synthetic_prices"
    prices.mkdir()
    shutil.copy(REPOSITORY_EVALS / "synthetic_prices" / "AAPL.json", prices / "AAPL.json")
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
    # The agent's data server embeds search queries with the fake embedding model.
    monkeypatch.setenv("STOCK_AGENT_EMBEDDING_MODEL", "test")


def judge_answering(passed: bool, reason: str, seen: list | None = None) -> FunctionModel:
    """Stand-in judge LLM: give the same verdict on every answer. Appends the instructions and
    the messages it was given to `seen`."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if seen is not None:
            seen.append((info.instructions, messages))
        verdict = {"passed": passed, "reason": reason}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, verdict)])

    return FunctionModel(respond)


@pytest.fixture(autouse=True)
def passing_judge():
    """A judge that passes every answer; a test overrides it again to script another."""
    with judge.override(model=judge_answering(True, "Follows every answer rule.")):
        yield


def run_eval(evals_dir: Path, langfuse: Langfuse, *args: str) -> int:
    return main(
        list(args),
        evals_dir=evals_dir,
        langfuse_transport=langfuse.server.transport,
        span_exporter=langfuse.spans,
        embedding_model=CountingEmbeddingModel(),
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


def test_ingesting_the_snapshot_sends_no_request_to_the_sec(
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
        ],
        "sections": [],
        "share_prices": [],
        "price_changes": [],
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


def test_the_run_records_the_git_commit_and_a_hash_of_the_agent_and_judge_instructions(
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
    assert hashlib.sha256(JUDGE_INSTRUCTIONS.encode()).hexdigest() in metadata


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


def test_every_expected_fact_and_section_in_the_golden_dataset_is_what_the_snapshot_ingests(
    test_database,
):
    database_url = eval_database_url(test_database)
    model_settings = ModelSettings(google_api_key=SecretStr("test-key"))
    snapshot = REPOSITORY_EVALS / "snapshot"
    assert ingest_snapshot(database_url, snapshot, model_settings, CountingEmbeddingModel()) is None
    dataset = load_dataset(REPOSITORY_EVALS / "dataset.yaml")

    with db.connect(database_url) as conn:
        for question in dataset:
            for expected in question.expected_facts:
                ingested = db.find_facts(conn, expected.metric, expected.ticker)
                assert any(expected.matches(fact) for fact in ingested), (
                    f"{question.id}: {expected.describe()} is not in the snapshot"
                )
            for section in question.expected_sections:
                passages = db.find_passages(conn, section.ticker)
                assert any(p.section == section.section for p in passages), (
                    f"{question.id}: {section.describe()} is not in the snapshot"
                )
        # The question about Costco expects no data, so COST must stay out of the snapshot.
        assert not db.has_company(conn, "COST")


@pytest.mark.anyio
async def test_every_expected_price_in_the_golden_dataset_is_what_the_tools_return(
    test_database, monkeypatch
):
    database_url = eval_database_url(test_database)
    model_settings = ModelSettings(google_api_key=SecretStr("test-key"))
    assert (
        ingest_snapshot(
            database_url, REPOSITORY_EVALS / "snapshot", model_settings, CountingEmbeddingModel()
        )
        is None
    )
    assert ingest_synthetic_prices(database_url, REPOSITORY_EVALS / "synthetic_prices") is None
    monkeypatch.setenv("DATABASE_URL", database_url)
    dataset = load_dataset(REPOSITORY_EVALS / "dataset.yaml")

    async with Client(mcp) as client:
        for question in dataset:
            for expected in question.expected_share_prices:
                result = await client.call_tool(
                    GET_SHARE_PRICE_TOOL,
                    {"ticker": expected.ticker, "date": str(expected.trading_day)},
                )
                price = SharePrice.model_validate(result.structured_content)
                assert expected.matches(price), f"{question.id}: {price.describe()}"
            for expected in question.expected_price_changes:
                result = await client.call_tool(
                    GET_PRICE_CHANGE_TOOL,
                    {
                        "ticker": expected.ticker,
                        "start": str(expected.start_trading_day),
                        "end": str(expected.end_trading_day),
                    },
                )
                change = PriceChange.model_validate(result.structured_content)
                assert expected.matches(change), f"{question.id}: {change.describe()}"
        # The question about Microsoft's share price expects none, so MSFT must have none.
        with pytest.raises(ToolError):
            await client.call_tool(GET_SHARE_PRICE_TOOL, {"ticker": "MSFT", "date": "2026-06-30"})


def llm_answering_with_every_lookup(*lookups: dict) -> FunctionModel:
    """Stand-in LLM: look up every Financial Fact in `lookups` at once, then answer with all
    of them, so an answer can carry more than the question asked for."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        returns = [p for p in messages[-1].parts if isinstance(p, ToolReturnPart)]
        if not returns:
            calls = [ToolCallPart(GET_FINANCIAL_FACT_TOOL, args) for args in lookups]
            return ModelResponse(parts=calls)
        facts = [
            json.loads(r.content) if isinstance(r.content, str) else r.content for r in returns
        ]
        final = {"text": "Apple's revenue, with the year after.", "facts": facts}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])

    return FunctionModel(respond)


def llm_answering_without_data() -> FunctionModel:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        final = {"text": "COST has not been ingested.", "facts": []}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])

    return FunctionModel(respond)


COSTCO_QUESTION = """\
- id: cost-not-ingested
  question: What was Costco's latest revenue?
  expected_facts: []
"""


def test_an_answer_with_every_expected_fact_and_more_passes(
    model_key, capfd, evals_dir, langfuse, test_database
):
    llm = llm_answering_with_every_lookup(APPLE_FY2025_REVENUE, APPLE_FY2026_REVENUE)

    with agent.override(model=llm):
        exit_code = run_eval(evals_dir, langfuse)

    assert exit_code == 0
    assert "PASS aapl-fy2025-revenue" in capfd.readouterr().out


def test_a_question_expecting_no_data_passes_when_the_answer_has_no_financial_facts(
    model_key, capfd, evals_dir, langfuse, test_database
):
    (evals_dir / "dataset.yaml").write_text(COSTCO_QUESTION)

    with agent.override(model=llm_answering_without_data()):
        exit_code = run_eval(evals_dir, langfuse)

    assert exit_code == 0
    assert "PASS cost-not-ingested" in capfd.readouterr().out


def test_a_question_expecting_no_data_fails_when_the_answer_has_a_financial_fact(
    model_key, capfd, evals_dir, langfuse, test_database
):
    (evals_dir / "dataset.yaml").write_text(COSTCO_QUESTION)

    with agent.override(model=llm_answering(APPLE_FY2025_REVENUE)):
        exit_code = run_eval(evals_dir, langfuse)

    out = capfd.readouterr().out
    assert exit_code == 1
    assert "FAIL cost-not-ingested" in out
    assert "expected: no Financial Facts" in out
    assert "answered: AAPL revenue FY2025" in out


def test_a_model_error_fails_the_question_as_a_model_error_without_a_retry(
    model_key, capfd, evals_dir, langfuse, test_database
):
    calls: list[int] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        calls.append(1)
        raise ModelHTTPError(503, "gemini-test", {"error": {"message": "The model is overloaded."}})

    with agent.override(model=FunctionModel(respond)):
        exit_code = run_eval(evals_dir, langfuse)

    out = capfd.readouterr().out
    assert exit_code == 1
    assert "FAIL aapl-fy2025-revenue" in out
    assert "model error: the model request failed (HTTP 503: The model is overloaded.)" in out
    assert "expected:" not in out
    assert len(calls) == 1
    score = next(s for s in langfuse.server.scores if s["name"] == "facts_correct")
    assert score["value"] == 0
    assert score["comment"].startswith("model error:")


def llm_answering_with_unchecked_facts() -> FunctionModel:
    """Stand-in LLM: answer with a Financial Fact it never looked up, every time it is asked,
    so the output validator's retries run out."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        fact = {
            **APPLE_FY2025_REVENUE,
            "period_end": "2025-09-27",
            "value": 1,
            "unit": "USD",
            "filing": {"form": "10-K", "filed_on": "2025-10-31"},
        }
        final = {"text": "Apple's FY2025 revenue.", "facts": [fact]}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])

    return FunctionModel(respond)


def test_an_answer_that_never_passes_the_output_validator_is_an_agent_error(
    model_key, capfd, evals_dir, langfuse, test_database
):
    with agent.override(model=llm_answering_with_unchecked_facts()):
        exit_code = run_eval(evals_dir, langfuse)

    out = capfd.readouterr().out
    assert exit_code == 1
    # The agent or its instructions need fixing; running again would not help.
    assert "  agent error: the model did not produce a valid answer" in out
    assert "model error" not in out


def test_a_judge_fail_is_reported_but_does_not_change_the_exit_code(
    model_key, capfd, evals_dir, langfuse, test_database
):
    with (
        agent.override(model=llm_answering(APPLE_FY2025_REVENUE)),
        judge.override(model=judge_answering(False, "The answer does not state the period end.")),
    ):
        exit_code = run_eval(evals_dir, langfuse)

    out = capfd.readouterr().out
    assert exit_code == 0
    assert "PASS aapl-fy2025-revenue" in out
    assert "  judge: fail (The answer does not state the period end.)" in out
    assert "Judge pass rate: 0/1" in out


def test_the_judge_reads_its_instructions_file_and_sees_the_question_answer_and_facts(
    model_key, capfd, evals_dir, langfuse, test_database
):
    seen: list = []

    with (
        agent.override(model=llm_answering(APPLE_FY2025_REVENUE)),
        judge.override(model=judge_answering(True, "Follows every rule.", seen)),
    ):
        assert run_eval(evals_dir, langfuse) == 0

    instructions, messages = seen[0]
    assert instructions == JUDGE_INSTRUCTIONS
    prompt = "".join(
        str(part.content) for part in messages[0].parts if isinstance(part, UserPromptPart)
    )
    assert "What was Apple's revenue in FY2025?" in prompt
    assert "Apple's FY2025 revenue." in prompt
    assert "AAPL revenue FY2025 (period ended 2025-09-27): 416,161,000,000" in prompt


def test_the_judge_verdict_is_a_score_on_the_trace_and_its_pass_rate_one_on_the_run(
    model_key, capfd, evals_dir, langfuse, test_database
):
    with (
        agent.override(model=llm_answering(APPLE_FY2025_REVENUE)),
        judge.override(model=judge_answering(False, "The answer is in the wrong language.")),
    ):
        assert run_eval(evals_dir, langfuse) == 0

    spans = langfuse.spans.get_finished_spans()
    item_run = next(span for span in spans if span.name == "experiment-item-run")
    trace_id = format(item_run.context.trace_id, "032x")
    # The judge's model call is in the question's trace, so its reasoning can be read there.
    in_trace = [span for span in spans if span.context.trace_id == item_run.context.trace_id]
    assert "invoke_agent judge" in [span.name for span in in_trace]

    item_score = next(s for s in langfuse.server.scores if s["name"] == "judge_pass")
    assert item_score["traceId"] == trace_id
    assert item_score["value"] == 0
    assert item_score["comment"] == "The answer is in the wrong language."
    run_score = next(s for s in langfuse.server.scores if s["name"] == "judge_pass_rate")
    assert run_score["value"] == 0
    assert run_score["datasetRunId"]


def test_a_judge_model_error_is_reported_and_leaves_the_facts_result_alone(
    model_key, capfd, evals_dir, langfuse, test_database
):
    def overloaded(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise ModelHTTPError(503, "gemini-test", {"error": {"message": "The model is overloaded."}})

    with (
        agent.override(model=llm_answering(APPLE_FY2025_REVENUE)),
        judge.override(model=FunctionModel(overloaded)),
    ):
        exit_code = run_eval(evals_dir, langfuse)

    out = capfd.readouterr().out
    assert exit_code == 0
    assert "PASS aapl-fy2025-revenue" in out
    assert "  judge error: the model request failed (HTTP 503: The model is overloaded.)" in out
    assert "Judge pass rate: 0/0 (1 answer not judged)" in out
    assert "facts_correct" in [s["name"] for s in langfuse.server.scores]
    assert "judge_pass" not in [s["name"] for s in langfuse.server.scores]


def test_the_judge_is_not_asked_about_a_question_the_agent_failed_to_answer(
    model_key, capfd, evals_dir, langfuse, test_database
):
    def overloaded(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise ModelHTTPError(503, "gemini-test", {"error": {"message": "The model is overloaded."}})

    with (
        agent.override(model=FunctionModel(overloaded)),
        judge.override(model=_llm_that_must_not_be_called()),
    ):
        assert run_eval(evals_dir, langfuse) == 1

    out = capfd.readouterr().out
    assert "judge" not in out.split("Facts pass rate")[0]
    assert "Judge pass rate: 0/0 (1 answer not judged)" in out


def test_a_missing_judge_instructions_file_fails_before_any_model_request(
    model_key, capfd, evals_dir, langfuse
):
    (evals_dir / "judge.txt").unlink()

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = run_eval(evals_dir, langfuse)

    err = capfd.readouterr().err
    assert exit_code == 2
    assert f"cannot read the judge's instructions {evals_dir / 'judge.txt'}" in err
    assert "Traceback" not in err


def test_the_repositorys_judge_instructions_can_be_read():
    assert load_judge_instructions(REPOSITORY_EVALS / "judge.txt").strip()


def test_save_answers_writes_each_answer_unlabelled_for_the_calibration_set(
    model_key, capfd, evals_dir, langfuse, test_database, tmp_path
):
    saved = tmp_path / "answers.yaml"

    with agent.override(model=llm_answering(APPLE_FY2025_REVENUE)):
        assert run_eval(evals_dir, langfuse, "--save-answers", str(saved)) == 0

    [entry] = yaml.safe_load(saved.read_text())
    assert entry["id"] == "aapl-fy2025-revenue"
    assert entry["question"] == "What was Apple's revenue in FY2025?"
    assert entry["answer"] == "Apple's FY2025 revenue."
    assert entry["label"] is None
    # An answer that cites nothing is written without an empty list of Passages.
    assert "cited_passages" not in entry
    [fact] = entry["facts"]
    assert (fact["ticker"], fact["fiscal_year"], fact["period_end"], fact["value"]) == (
        "AAPL",
        2025,
        "2025-09-27",
        416161000000,
    )


def test_save_answers_into_a_missing_folder_fails_before_any_model_request(
    model_key, capfd, evals_dir, langfuse, tmp_path
):
    saved = tmp_path / "no-such-folder" / "answers.yaml"

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = run_eval(evals_dir, langfuse, "--save-answers", str(saved))

    err = capfd.readouterr().err
    assert exit_code == 2
    assert f"--save-answers: the folder {saved.parent} does not exist" in err
    assert "Traceback" not in err


def test_save_answers_that_cannot_be_written_says_so_in_one_line_after_the_report(
    model_key, capfd, evals_dir, langfuse, test_database, tmp_path
):
    # A folder stands where the file should go, so only the write itself fails.
    saved = tmp_path / "answers.yaml"
    saved.mkdir()

    with agent.override(model=llm_answering(APPLE_FY2025_REVENUE)):
        exit_code = run_eval(evals_dir, langfuse, "--save-answers", str(saved))

    out, err = capfd.readouterr()
    assert exit_code == 2
    assert "PASS aapl-fy2025-revenue" in out
    # The data server logs its start to stderr too; stock-eval's own message is one line.
    [line] = [line for line in err.splitlines() if line.startswith("stock-eval:")]
    assert line.startswith(f"stock-eval: cannot write the answers to {saved} (")


def test_a_snapshot_whose_ingestion_fails_is_reported_in_one_line(
    model_key, capfd, evals_dir, langfuse, test_database
):
    apple_facts_file(evals_dir).write_text("not json")

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = run_eval(evals_dir, langfuse)

    err = capfd.readouterr().err
    assert exit_code == 2
    [line] = [line for line in err.splitlines() if line.startswith("stock-eval:")]
    assert line.startswith("stock-eval: ingesting the SEC data snapshot failed (AAPL")
    assert len(err.strip().splitlines()) == 1
    assert "Traceback" not in err


@pytest.mark.parametrize(
    ("dataset", "problem"),
    [
        (None, "cannot read the golden dataset"),
        ("- id: [unclosed", "is not valid YAML"),
        ("- id: no-question\n", "is malformed"),
    ],
    ids=["missing", "invalid-yaml", "malformed"],
)
def test_a_golden_dataset_that_cannot_be_used_fails_before_any_model_request(
    dataset, problem, model_key, capfd, evals_dir, langfuse
):
    path = evals_dir / "dataset.yaml"
    if dataset is None:
        path.unlink()
    else:
        path.write_text(dataset)

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = run_eval(evals_dir, langfuse)

    err = capfd.readouterr().err
    assert exit_code == 2
    [line] = [line for line in err.splitlines() if line.startswith("stock-eval:")]
    assert problem in line
    assert str(path) in line
    assert "Traceback" not in err


def test_a_snapshot_with_no_company_fails_before_any_model_request(
    model_key, capfd, evals_dir, langfuse, test_database
):
    apple_facts_file(evals_dir).unlink()

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = run_eval(evals_dir, langfuse)

    err = capfd.readouterr().err
    assert exit_code == 2
    assert f"stock-eval: the SEC data snapshot {evals_dir / 'snapshot'} holds no Company" in err


class EmbeddingModelThatMustNotBeCalled(CountingEmbeddingModel):
    async def embed(self, inputs, *, input_type, settings=None):
        raise AssertionError("stock-eval embedded Passages although it was going to fail")


def test_a_langfuse_that_cannot_be_reached_fails_before_any_model_request(
    model_key, capfd, evals_dir, langfuse, test_database
):
    def unavailable(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"message": "Langfuse is down"})

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = main(
            [],
            evals_dir=evals_dir,
            langfuse_transport=httpx.MockTransport(unavailable),
            span_exporter=langfuse.spans,
            embedding_model=EmbeddingModelThatMustNotBeCalled(),
        )

    err = capfd.readouterr().err
    assert exit_code == 2
    assert "stock-eval: cannot sync the golden dataset to Langfuse (" in err
    assert "Traceback" not in err


def test_the_eval_workflow_runs_when_any_module_stock_eval_imports_changes():
    workflow = yaml.safe_load((REPOSITORY_ROOT / ".github/workflows/ci.yml").read_text())
    (scope,) = [
        step for step in workflow["jobs"]["eval-scope"]["steps"] if step.get("id") == "scope"
    ]
    paths = set(scope["env"]["EVAL_PATHS"].split())
    script = "import sys, stock_agent.evaluation; print(*sorted(sys.modules))"
    imported = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    ).stdout.split()
    modules = [name for name in imported if name.split(".")[0] == "stock_agent"]
    files = {
        "src/" + name.replace(".", "/") + ("/__init__.py" if name == "stock_agent" else ".py")
        for name in modules
    }
    assert files - paths == set()


# Text questions: the answer cites Passages, checked by Filing Section.

APPLE_RISKS_QUESTION = """\
- id: aapl-risk-factors
  question: What are the main risks Apple lists in its latest 10-K?
  expected_facts: []
  expected_sections:
    - ticker: AAPL
      section: 1A
"""


def llm_citing(cite) -> FunctionModel:
    """Stand-in LLM: search Apple's 10-K once, then answer citing what `cite` makes of the
    Passages returned."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        returns = [
            p
            for p in messages[-1].parts
            if isinstance(p, ToolReturnPart) and p.tool_name == SEARCH_FILINGS_TOOL
        ]
        if not returns:
            args = {"ticker": "AAPL", "query": "main risks"}
            return ModelResponse(parts=[ToolCallPart(SEARCH_FILINGS_TOOL, args)])
        content = returns[0].content
        passages = json.loads(content) if isinstance(content, str) else content
        final = {"text": "Apple lists competition among its risks.", "facts": [],
                 "citations": cite(passages)}  # fmt: skip
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])

    return FunctionModel(respond)


def cite_first(passages: list[dict]) -> list[dict]:
    first = passages[0]
    return [{"passage_id": first["id"], "ticker": first["ticker"], "filing": first["filing"],
             "section": first["section"]}]  # fmt: skip


def test_a_text_answer_citing_the_expected_filing_section_passes(
    model_key, capfd, evals_dir, langfuse, test_database
):
    (evals_dir / "dataset.yaml").write_text(APPLE_RISKS_QUESTION)

    with agent.override(model=llm_citing(cite_first)):
        exit_code = run_eval(evals_dir, langfuse)

    out = capfd.readouterr().out
    assert exit_code == 0
    assert "PASS aapl-risk-factors" in out
    assert "Filing Sections pass rate: 1/1" in out


def test_a_text_answer_citing_nothing_fails_and_reports_the_sections(
    model_key, capfd, evals_dir, langfuse, test_database
):
    (evals_dir / "dataset.yaml").write_text(APPLE_RISKS_QUESTION)

    with agent.override(model=llm_citing(lambda passages: [])):
        exit_code = run_eval(evals_dir, langfuse)

    out = capfd.readouterr().out
    assert exit_code == 1
    assert "FAIL aapl-risk-factors: What are the main risks Apple lists" in out
    assert "  expected sections: AAPL Item 1A" in out
    assert "  cited sections: none" in out
    assert "Filing Sections pass rate: 0/1" in out


def test_a_text_answer_citing_another_companys_10k_fails(
    model_key, capfd, evals_dir, langfuse, test_database
):
    nvidia_question = APPLE_RISKS_QUESTION.replace("aapl-", "nvda-").replace("AAPL", "NVDA")
    (evals_dir / "dataset.yaml").write_text(nvidia_question)

    with agent.override(model=llm_citing(cite_first)):
        exit_code = run_eval(evals_dir, langfuse)

    out = capfd.readouterr().out
    assert exit_code == 1
    assert "  expected sections: NVDA Item 1A" in out
    assert "  cited sections: AAPL Item 1A" in out


def test_a_question_expecting_no_filing_section_fails_when_the_answer_cites_one(
    model_key, capfd, evals_dir, langfuse, test_database
):
    (evals_dir / "dataset.yaml").write_text(COSTCO_QUESTION)

    with agent.override(model=llm_citing(cite_first)):
        exit_code = run_eval(evals_dir, langfuse)

    out = capfd.readouterr().out
    assert exit_code == 1
    assert "  expected sections: none" in out
    assert "  cited sections: AAPL Item 1A" in out
    # The Financial Facts check, which this answer passes, is not reported as failing.
    assert "  expected: " not in out


def test_each_text_answer_gets_a_filing_sections_score_and_the_run_its_pass_rate(
    model_key, capfd, evals_dir, langfuse, test_database
):
    (evals_dir / "dataset.yaml").write_text(APPLE_RISKS_QUESTION)

    with agent.override(model=llm_citing(lambda passages: [])):
        assert run_eval(evals_dir, langfuse) == 1

    item_score = next(s for s in langfuse.server.scores if s["name"] == "sections_correct")
    assert item_score["value"] == 0
    assert item_score["comment"] == "expected AAPL Item 1A; cited none"
    run_score = next(s for s in langfuse.server.scores if s["name"] == "sections_pass_rate")
    assert run_score["value"] == 0
    assert run_score["datasetRunId"]
    facts_score = next(s for s in langfuse.server.scores if s["name"] == "facts_correct")
    assert facts_score["value"] == 1


def test_save_answers_includes_the_cited_passages_with_their_text(
    model_key, capfd, evals_dir, langfuse, test_database, tmp_path
):
    (evals_dir / "dataset.yaml").write_text(APPLE_RISKS_QUESTION)
    saved = tmp_path / "answers.yaml"
    cited: list[dict] = []

    def cite_and_keep(passages: list[dict]) -> list[dict]:
        cited.append(passages[0])
        return cite_first(passages)

    with agent.override(model=llm_citing(cite_and_keep)):
        assert run_eval(evals_dir, langfuse, "--save-answers", str(saved)) == 0

    [entry] = yaml.safe_load(saved.read_text())
    [passage] = entry["cited_passages"]
    assert passage["id"] == cited[0]["id"]
    assert passage["text"] == cited[0]["text"]
    assert passage["filing"] == {"form": "10-K", "filed_on": "2026-11-03"}


def test_the_judge_sees_the_text_of_each_cited_passage_and_where_it_comes_from(
    model_key, capfd, evals_dir, langfuse, test_database
):
    (evals_dir / "dataset.yaml").write_text(APPLE_RISKS_QUESTION)
    seen: list = []
    cited: list[dict] = []

    def cite_and_keep(passages: list[dict]) -> list[dict]:
        cited.append(passages[0])
        return cite_first(passages)

    with (
        agent.override(model=llm_citing(cite_and_keep)),
        judge.override(model=judge_answering(True, "Supported by its Passages.", seen)),
    ):
        assert run_eval(evals_dir, langfuse) == 0

    _, messages = seen[0]
    prompt = "".join(
        str(part.content) for part in messages[0].parts if isinstance(part, UserPromptPart)
    )
    passage = cited[0]
    assert f"AAPL 10-K filed 2026-11-03, Item 1A Risk Factors (Passage {passage['id']})" in prompt
    assert passage["text"] in prompt


APPLE_SHARE_PRICE_QUESTION = """\
- id: aapl-share-price
  question: What did Apple's shares close at on 2026-06-30?
  expected_facts: []
  expected_share_prices:
    - ticker: AAPL
      trading_day: 2026-06-30
      share_price: 205.25
"""

APPLE_PRICE_CHANGE_QUESTION = """\
- id: aapl-price-change
  question: How much did Apple's shares change from 2026-06-26 to 2026-07-06?
  expected_facts: []
  expected_price_changes:
    - ticker: AAPL
      start_trading_day: 2026-06-26
      end_trading_day: 2026-07-06
      price_change_percent: 0.30
"""


def llm_pricing(tool_name: str, arguments: dict) -> FunctionModel:
    """Stand-in LLM: call one price tool, then answer listing what it returned."""
    field = {GET_SHARE_PRICE_TOOL: "share_prices", GET_PRICE_CHANGE_TOOL: "price_changes"}

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        returns = [
            p
            for p in messages[-1].parts
            if isinstance(p, ToolReturnPart) and p.tool_name == tool_name
        ]
        if not returns:
            return ModelResponse(parts=[ToolCallPart(tool_name, arguments)])
        content = returns[0].content
        value = json.loads(content) if isinstance(content, str) else content
        final = {"text": "Apple's shares.", "facts": [], field[tool_name]: [value]}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])

    return FunctionModel(respond)


def test_a_share_price_answer_from_the_synthetic_prices_passes_without_a_tiingo_token(
    model_key, capfd, evals_dir, langfuse, test_database
):
    (evals_dir / "dataset.yaml").write_text(APPLE_SHARE_PRICE_QUESTION)
    llm = llm_pricing(GET_SHARE_PRICE_TOOL, {"ticker": "AAPL", "date": "2026-06-30"})

    with agent.override(model=llm):
        exit_code = run_eval(evals_dir, langfuse)

    out = capfd.readouterr().out
    assert exit_code == 0
    assert "PASS aapl-share-price" in out
    assert "Prices pass rate: 1/1" in out


def test_a_wrong_share_price_fails_and_reports_expected_and_answered_prices(
    model_key, capfd, evals_dir, langfuse, test_database
):
    (evals_dir / "dataset.yaml").write_text(APPLE_SHARE_PRICE_QUESTION)
    llm = llm_pricing(GET_SHARE_PRICE_TOOL, {"ticker": "AAPL", "date": "2026-07-01"})

    with agent.override(model=llm):
        exit_code = run_eval(evals_dir, langfuse)

    out = capfd.readouterr().out
    assert exit_code == 1
    assert "FAIL aapl-share-price: What did Apple's shares close at on 2026-06-30?" in out
    assert "  expected prices: AAPL Share Price on 2026-06-30: 205.25 USD" in out
    assert "  answered prices: AAPL Share Price on 2026-07-01: 205.375 USD" in out
    assert "Prices pass rate: 0/1" in out
    # The Financial Facts check, which this answer passes, is not reported as failing.
    assert "  expected: " not in out


def test_a_price_change_answer_passes(model_key, capfd, evals_dir, langfuse, test_database):
    (evals_dir / "dataset.yaml").write_text(APPLE_PRICE_CHANGE_QUESTION)
    arguments = {"ticker": "AAPL", "start": "2026-06-26", "end": "2026-07-06"}

    with agent.override(model=llm_pricing(GET_PRICE_CHANGE_TOOL, arguments)):
        exit_code = run_eval(evals_dir, langfuse)

    assert exit_code == 0
    assert "PASS aapl-price-change" in capfd.readouterr().out


def test_a_price_change_over_another_period_fails(
    model_key, capfd, evals_dir, langfuse, test_database
):
    (evals_dir / "dataset.yaml").write_text(APPLE_PRICE_CHANGE_QUESTION)
    arguments = {"ticker": "AAPL", "start": "2026-06-26", "end": "2026-07-02"}

    with agent.override(model=llm_pricing(GET_PRICE_CHANGE_TOOL, arguments)):
        exit_code = run_eval(evals_dir, langfuse)

    out = capfd.readouterr().out
    assert exit_code == 1
    assert "  expected prices: AAPL Price Change from 2026-06-26 to 2026-07-06: +0.30%" in out


def test_a_question_expecting_no_prices_fails_when_the_answer_has_a_share_price(
    model_key, capfd, evals_dir, langfuse, test_database
):
    (evals_dir / "dataset.yaml").write_text(COSTCO_QUESTION)
    llm = llm_pricing(GET_SHARE_PRICE_TOOL, {"ticker": "AAPL", "date": "2026-06-30"})

    with agent.override(model=llm):
        exit_code = run_eval(evals_dir, langfuse)

    out = capfd.readouterr().out
    assert exit_code == 1
    assert "  expected prices: none" in out


def test_each_price_answer_gets_a_prices_score_and_the_run_its_pass_rate(
    model_key, capfd, evals_dir, langfuse, test_database
):
    (evals_dir / "dataset.yaml").write_text(APPLE_SHARE_PRICE_QUESTION)
    llm = llm_pricing(GET_SHARE_PRICE_TOOL, {"ticker": "AAPL", "date": "2026-07-01"})

    with agent.override(model=llm):
        assert run_eval(evals_dir, langfuse) == 1

    item_score = next(s for s in langfuse.server.scores if s["name"] == "prices_correct")
    assert item_score["value"] == 0
    assert item_score["comment"] == (
        "expected AAPL Share Price on 2026-06-30: 205.25 USD; answered AAPL Share Price on "
        "2026-07-01: 205.375 USD"
    )
    run_score = next(s for s in langfuse.server.scores if s["name"] == "prices_pass_rate")
    assert run_score["value"] == 0
    assert run_score["datasetRunId"]


def test_the_judge_sees_each_share_price_the_answer_relied_on(
    model_key, capfd, evals_dir, langfuse, test_database
):
    (evals_dir / "dataset.yaml").write_text(APPLE_SHARE_PRICE_QUESTION)
    llm = llm_pricing(GET_SHARE_PRICE_TOOL, {"ticker": "AAPL", "date": "2026-06-30"})
    seen: list = []

    with (
        agent.override(model=llm),
        judge.override(model=judge_answering(True, "Names the Trading Day.", seen)),
    ):
        assert run_eval(evals_dir, langfuse) == 0

    _, messages = seen[0]
    prompt = "".join(
        str(part.content) for part in messages[0].parts if isinstance(part, UserPromptPart)
    )
    assert "AAPL Share Price on 2026-06-30: 205.25 USD" in prompt


def test_save_answers_includes_the_prices_an_answer_relied_on(
    model_key, capfd, evals_dir, langfuse, test_database, tmp_path
):
    (evals_dir / "dataset.yaml").write_text(APPLE_SHARE_PRICE_QUESTION)
    llm = llm_pricing(GET_SHARE_PRICE_TOOL, {"ticker": "AAPL", "date": "2026-06-30"})
    saved = tmp_path / "answers.yaml"

    with agent.override(model=llm):
        assert run_eval(evals_dir, langfuse, "--save-answers", str(saved)) == 0

    [entry] = yaml.safe_load(saved.read_text())
    assert entry["share_prices"] == [
        {"ticker": "AAPL", "trading_day": "2026-06-30", "share_price": "205.25", "currency": "USD"}
    ]


def test_synthetic_prices_that_cannot_be_ingested_are_reported_in_one_line(
    model_key, capfd, evals_dir, langfuse, test_database
):
    (evals_dir / "synthetic_prices" / "AAPL.json").write_text("not json")

    with agent.override(model=_llm_that_must_not_be_called()):
        exit_code = run_eval(evals_dir, langfuse)

    err = capfd.readouterr().err
    assert exit_code == 2
    assert err == (
        "stock-eval: ingesting the synthetic Share Prices failed (AAPL: Tiingo answered with "
        "something other than JSON, so its previous prices were kept)\n"
    )
