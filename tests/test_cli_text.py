"""stock-agent answering from 10-K text: a scripted LLM drives the real data server process,
which embeds queries with the `test` embedding model."""

import json
import uuid
from typing import cast

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from stock_agent.agent import agent
from stock_agent.cli import main
from stock_agent.filing_text import SEARCH_FILINGS_TOOL

QUESTION = "What are the main risks Apple lists in its latest 10-K?"


@pytest.fixture(autouse=True)
def apple_text_in_database(ingest, monkeypatch):
    """Apple's Financial Facts and Item 1A Passages are stored, and the agent's data server
    embeds queries with the test embedding model."""
    assert ingest("AAPL") == 0
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("STOCK_AGENT_EMBEDDING_MODEL", "test")


def searched_passages(messages: list[ModelMessage]) -> list[dict] | None:
    """The Passages the last search returned, or None when the last message holds none."""
    for part in messages[-1].parts:
        if isinstance(part, ToolReturnPart) and part.tool_name == SEARCH_FILINGS_TOOL:
            content = part.content
            assert part.outcome == "success", content
            if isinstance(content, str):
                content = json.loads(content)
            return cast(list[dict], content)
    return None


def citation(passage: dict) -> dict:
    return {
        "passage_id": passage["id"],
        "ticker": passage["ticker"],
        "filing": passage["filing"],
        "section": passage["section"],
    }


def citing_llm(cite=lambda passages: [citation(passages[0])]) -> FunctionModel:
    """Stand-in LLM: search Apple's 10-K once, then answer citing what `cite` picks."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        passages = searched_passages(messages)
        if passages is None:
            args = {"ticker": "AAPL", "query": "main risks"}
            return ModelResponse(parts=[ToolCallPart(SEARCH_FILINGS_TOOL, args)])
        final = {"text": "Apple lists competition among its risks.", "facts": [],
                 "citations": cite(passages)}  # fmt: skip
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])

    return FunctionModel(respond)


def test_the_answer_prints_each_passage_it_cites(capfd):
    cited: list[dict] = []

    def cite_first(passages: list[dict]) -> list[dict]:
        cited.append(passages[0])
        return [citation(passages[0])]

    with agent.override(model=citing_llm(cite_first)):
        exit_code = main([QUESTION])

    out = capfd.readouterr().out
    assert exit_code == 0
    assert "Apple lists competition among its risks." in out
    [passage] = cited
    assert passage["id"].startswith("0000320193-26-000026-1A-")
    assert (f"- AAPL 10-K filed 2026-11-03, Item 1A Risk Factors (Passage {passage['id']})") in out


def test_a_citation_of_a_passage_the_search_did_not_return_is_rejected(capfd):
    attempts: list[list[str]] = []

    def cite_invented_then_real(passages: list[dict]) -> list[dict]:
        invented = {**citation(passages[0]), "passage_id": "0000320193-26-000026-1A-999"}
        chosen = [invented] if not attempts else [citation(passages[0])]
        attempts.append([c["passage_id"] for c in chosen])
        return chosen

    with agent.override(model=citing_llm(cite_invented_then_real)):
        exit_code = main([QUESTION])

    out = capfd.readouterr().out
    assert exit_code == 0
    assert len(attempts) == 2
    assert "0000320193-26-000026-1A-999" not in out
    assert f"(Passage {attempts[1][0]})" in out


def test_citing_passages_never_returned_until_the_retries_run_out_is_an_agent_error(capfd):
    def cite_invented(passages: list[dict]) -> list[dict]:
        return [{**citation(passages[0]), "passage_id": "0000320193-26-000026-1A-999"}]

    with agent.override(model=citing_llm(cite_invented)):
        exit_code = main([QUESTION])

    captured = capfd.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert "stock-agent: the model did not produce a valid answer" in captured.err


def test_searching_a_company_without_text_says_so_plainly(capfd):
    errors: list[str] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        failed = [part for part in messages[-1].parts
                  if isinstance(part, ToolReturnPart) and part.outcome == "retried"]  # fmt: skip
        if not failed:
            args = {"ticker": "COST", "query": "main risks"}
            return ModelResponse(parts=[ToolCallPart(SEARCH_FILINGS_TOOL, args)])
        errors.append(str(failed[0].content))
        final = {"text": "I have no 10-K text for COST: it has not been ingested.", "facts": [],
                 "citations": []}  # fmt: skip
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])

    with agent.override(model=FunctionModel(respond)):
        exit_code = main(["What risks does Costco list in its 10-K?"])

    out = capfd.readouterr().out
    assert exit_code == 0
    assert errors == ["No 10-K text for COST: no Company with this ticker has been ingested."]
    assert "I have no 10-K text for COST" in out
    assert "Sources:" not in out


def test_the_trace_shows_each_search_with_its_query_and_passages(monkeypatch):
    # Langfuse keys no real project knows; a fresh public key per test, because the SDK
    # keeps one client per public key for the whole process.
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", f"pk-lf-test-{uuid.uuid4()}")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    exporter = InMemorySpanExporter()
    cited: list[dict] = []

    def cite_first(passages: list[dict]) -> list[dict]:
        cited.append(passages[0])
        return [citation(passages[0])]

    with agent.override(model=citing_llm(cite_first)):
        assert (
            main(
                [QUESTION],
                span_exporter=exporter,
                fetch_prompt=lambda: ("Answer from 10-K text.", 1),
            )
            == 0
        )

    [search] = [span for span in exporter.get_finished_spans()
                if span.name == f"execute_tool {SEARCH_FILINGS_TOOL}"]  # fmt: skip
    assert search.attributes is not None
    arguments = json.loads(str(search.attributes["gen_ai.tool.call.arguments"]))
    assert arguments == {"ticker": "AAPL", "query": "main risks"}
    assert cited[0]["text"][:60] in str(search.attributes["gen_ai.tool.call.result"])


def test_a_text_answer_works_with_a_service_account_and_no_api_key(
    monkeypatch, capfd, service_account_file
):
    monkeypatch.delenv("GOOGLE_API_KEY")
    monkeypatch.setenv("STOCK_AGENT_MODEL", "google-cloud:gemini-3.6-flash")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(service_account_file))

    with agent.override(model=citing_llm()):
        exit_code = main([QUESTION])

    assert exit_code == 0
    assert "Item 1A Risk Factors (Passage " in capfd.readouterr().out
