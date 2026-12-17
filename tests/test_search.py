"""search_filings, called in-process through an MCP client as the agent calls it."""

import json
import re
from dataclasses import replace
from datetime import date

import pytest
from conftest import CountingEmbeddingModel
from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic_ai.embeddings.test import TestEmbeddingModel
from pydantic_ai.exceptions import ModelHTTPError

from stock_agent import db
from stock_agent.facts import Filing
from stock_agent.filing_text import SEARCH_FILINGS_TOOL
from stock_agent.filings import SUBMISSIONS_URL
from stock_agent.mcp_server import mcp, query_embedder
from stock_agent.passages import EMBEDDING_DIMENSIONS

pytestmark = pytest.mark.anyio


async def search(**arguments) -> list[dict]:
    async with Client(mcp) as client:
        result = await client.call_tool(SEARCH_FILINGS_TOOL, arguments)
    assert result.structured_content is not None
    return result.structured_content["result"]


async def test_searching_a_company_never_ingested_says_so(ingest):
    assert ingest("AAPL") == 0

    with pytest.raises(ToolError) as error:
        await search(ticker="COST", query="supply chain risks")

    assert str(error.value) == (
        "No 10-K text for COST: no Company with this ticker has been ingested."
    )


async def test_searching_a_company_without_10k_text_says_so(ingest, sec_responses):
    no_10k = {"filings": {"recent": {"accessionNumber": [], "form": [], "primaryDocument": [],
                                     "filingDate": [], "reportDate": []}}}  # fmt: skip
    sec_responses[SUBMISSIONS_URL.format(cik=320193)] = json.dumps(no_10k).encode()
    assert ingest("AAPL") == 1

    with pytest.raises(ToolError) as error:
        await search(ticker="AAPL", query="supply chain risks")

    assert str(error.value) == (
        "No 10-K text for AAPL: its 10-K has not been ingested, so only its Financial Facts "
        "are available."
    )


# The test embedding: each word below sets one dimension, and words with the same meaning
# share it, so a Passage is near a query that means the same in other words. Every text
# also sets the last dimension a little, so no vector is all zeros.
MEANINGS = {
    "supplier": 0, "suppliers": 0, "vendor": 0, "vendors": 0,
    "outage": 1, "outages": 1, "disruption": 1, "disruptions": 1,
    "tariff": 2, "tariffs": 2,
}  # fmt: skip


class WordsEmbeddingModel(TestEmbeddingModel):
    def __init__(self) -> None:
        super().__init__(dimensions=EMBEDDING_DIMENSIONS)

    @staticmethod
    def vector(text: str) -> list[float]:
        vector = [0.0] * EMBEDDING_DIMENSIONS
        vector[-1] = 0.1
        for word in re.findall(r"[a-z]+", text.lower()):
            if word in MEANINGS:
                vector[MEANINGS[word]] = 1.0
        return vector

    async def embed(self, inputs, *, input_type, settings=None):
        texts = [inputs] if isinstance(inputs, str) else list(inputs)
        result = await super().embed(texts, input_type=input_type, settings=settings)
        return replace(result, embeddings=[self.vector(text) for text in texts])


@pytest.fixture
def stored_passages(ingest, empty_database, monkeypatch):
    """Store hand-written Passages for a Company, embedded with the test embedding, and
    embed search queries with it too."""
    assert ingest("AAPL", "WMT") == 0
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("STOCK_AGENT_EMBEDDING_MODEL", "test")

    def store(cik: int, *texts: str) -> None:
        with db.connect(empty_database) as conn:
            db.save_passages(
                conn,
                cik,
                f"{cik:010d}-26-000009",
                Filing(form="10-K", filed_on=date(2026, 11, 3)),
                [
                    db.StoredPassage(
                        "1A", position, text, f"key-{position}", WordsEmbeddingModel.vector(text)
                    )
                    for position, text in enumerate(texts)
                ],  # fmt: skip
            )

    with query_embedder().override(model=WordsEmbeddingModel()):
        yield store


APPLE, WALMART = 320193, 104169


async def test_a_passage_with_the_querys_exact_word_is_found_by_full_text(stored_passages):
    # No meaning of "Foxconn" is in the test embedding: only full-text search can find it.
    stored_passages(
        APPLE,
        "Our products face intense competition.",
        "We rely on Foxconn to assemble most of our products.",
        "Changes in laws could harm our business.",
    )

    results = await search(ticker="AAPL", query="Foxconn")

    assert results[0]["text"] == "We rely on Foxconn to assemble most of our products."


async def test_a_passage_meaning_the_same_in_other_words_is_found_by_meaning(stored_passages):
    # The query shares no word with the Passage, so full-text search cannot find it.
    stored_passages(
        APPLE,
        "Our products face intense competition.",
        "Disruptions at our suppliers could delay shipments.",
        "Changes in laws could harm our business.",
    )

    results = await search(ticker="AAPL", query="vendor outage")

    assert results[0]["text"] == "Disruptions at our suppliers could delay shipments."


async def test_only_the_given_companys_passages_are_searched(stored_passages):
    stored_passages(APPLE, "Tariffs could raise the cost of our products.")
    stored_passages(WALMART, "Tariffs could raise the prices of the goods we sell.")

    results = await search(ticker="WMT", query="tariffs")

    assert [(result["ticker"], result["text"]) for result in results] == [
        ("WMT", "Tariffs could raise the prices of the goods we sell.")
    ]


async def test_passages_found_both_by_meaning_and_by_words_rank_first(stored_passages):
    stored_passages(
        APPLE,
        # Nearest in meaning after the first, but shares no word with the query.
        "Outages at our data centers could interrupt our services.",
        "Our products face intense competition.",
        # Nearest in meaning, and holds both words of the query.
        "New tariffs and supplier disruptions could raise our costs.",
        "Changes in laws could harm our business.",
        # Less near in meaning, but holds one word of the query.
        "Tariffs on parts from our vendors are a risk to our margins.",
        "Our stock price may fluctuate.",
        "We depend on key personnel.",
    )

    results = await search(ticker="AAPL", query="tariff disruptions")

    assert [result["text"] for result in results[:3]] == [
        "New tariffs and supplier disruptions could raise our costs.",
        "Tariffs on parts from our vendors are a risk to our margins.",
        "Outages at our data centers could interrupt our services.",
    ]
    assert len(results) == 5


@pytest.mark.parametrize(
    "query", ["what are the", "Apple's 'supplier' risks: (disruptions) & more!"]
)
async def test_any_query_text_is_searched_by_meaning_at_least(stored_passages, query):
    stored_passages(APPLE, "Disruptions at our suppliers could delay shipments.")

    results = await search(ticker="AAPL", query=query)

    assert [result["text"] for result in results] == [
        "Disruptions at our suppliers could delay shipments."
    ]


async def test_the_best_match_is_found_among_more_passages_than_the_candidates(stored_passages):
    # A real Item 1A holds about 40 Passages, more than either search keeps as candidates.
    others = [f"Risk number {position} could harm our business." for position in range(40)]
    stored_passages(APPLE, *others[:30], "Disruptions at our suppliers could delay shipments.",
                    *others[30:])  # fmt: skip

    results = await search(ticker="AAPL", query="vendor outage")

    assert results[0]["text"] == "Disruptions at our suppliers could delay shipments."


async def test_an_unreachable_embedding_model_is_a_tool_error_that_says_why(ingest, monkeypatch):
    assert ingest("AAPL") == 0
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("STOCK_AGENT_EMBEDDING_MODEL", "test")
    unreachable = CountingEmbeddingModel()
    unreachable.new_process()
    unreachable.failure = ModelHTTPError(
        503, "gemini-embedding-2", {"error": {"message": "The model is overloaded."}}
    )

    with query_embedder().override(model=unreachable), pytest.raises(ToolError) as error:
        await search(ticker="AAPL", query="supply chain risks")

    assert str(error.value) == (
        "Searching AAPL's 10-K text failed: the model request failed (HTTP 503: The model is "
        "overloaded.). Try again later. Its Financial Facts can still be looked up."
    )


async def test_the_company_filter_keeps_its_candidates_when_the_vector_index_is_used(
    stored_passages, empty_database
):
    # More of another Company's Passages are nearer the query than the vector index looks at
    # before the Company filter applies (hnsw.ef_search, 40); each has a vector of its own,
    # as the index keeps identical vectors as one entry.
    supplier = WordsEmbeddingModel.vector("supplier")
    near = [[*supplier[:-2], n / 1000, supplier[-1]] for n in range(1, 61)]
    with db.connect(empty_database) as conn:
        db.save_passages(
            conn,
            WALMART,
            "0000104169-26-000009",
            Filing(form="10-K", filed_on=date(2026, 3, 13)),
            [db.StoredPassage("1A", n, f"Walmart risk {n}.", f"key-{n}", v)
             for n, v in enumerate(near)],
        )  # fmt: skip
    stored_passages(APPLE, "Disruptions at our suppliers could delay shipments.")

    with db.connect(empty_database) as conn:
        # Force the index, and a server whose default does not scan the index further.
        conn.execute("SET enable_seqscan = off")
        conn.execute("SET hnsw.iterative_scan = off")
        results = db.search_passages(conn, "AAPL", "unmatched", supplier, limit=5)

    assert [result.text for result in results] == [
        "Disruptions at our suppliers could delay shipments."
    ]
