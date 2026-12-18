import json
import sys
from typing import Any

from fastmcp.client.transports import StdioTransport
from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.messages import ModelMessage, ToolReturnPart

from stock_agent.facts import GET_FINANCIAL_FACT_TOOL, FinancialFact
from stock_agent.filing_text import SEARCH_FILINGS_TOOL, Citation, Passage
from stock_agent.prices import GET_PRICE_CHANGE_TOOL, GET_SHARE_PRICE_TOOL, PriceChange, SharePrice
from stock_agent.settings import ModelSettings


class Answer(BaseModel):
    """The final answer to the question, with the Financial Facts, Passages and prices it
    relied on."""

    text: str = Field(
        description=(
            "The answer to the question. State the Fiscal Year and period end of every "
            "Financial Fact and the Trading Days of every price, and take every value from "
            "`facts`, `share_prices` and `price_changes`."
        )
    )
    facts: list[FinancialFact] = Field(
        description=(
            f"Every Financial Fact the answer relied on, copied exactly from "
            f"{GET_FINANCIAL_FACT_TOOL} results."
        )
    )
    # Defaults to none, so an answer from Financial Facts alone needs no change.
    citations: list[Citation] = Field(
        default_factory=list,
        description=(
            f"Every Passage the answer relied on, copied exactly from {SEARCH_FILINGS_TOOL} "
            "results."
        ),
    )
    share_prices: list[SharePrice] = Field(
        default_factory=list,
        description=(
            f"Every Share Price the answer relied on, copied exactly from {GET_SHARE_PRICE_TOOL} "
            "results."
        ),
    )
    price_changes: list[PriceChange] = Field(
        default_factory=list,
        description=(
            f"Every Price Change the answer relied on, copied exactly from "
            f"{GET_PRICE_CHANGE_TOOL} results."
        ),
    )


def data_server(database_url: str, model_settings: ModelSettings) -> MCPToolset:
    """The MCP server process that looks up Financial Facts and Share Prices and searches
    Passages in
    `database_url`, embedding search queries with the model `model_settings` name."""
    return MCPToolset(
        StdioTransport(
            command=sys.executable,
            args=["-m", "stock_agent.mcp_server"],
            # The subprocess inherits only a few variables such as PATH, so the database
            # location and the embedding model's credentials have to be passed explicitly.
            env={"DATABASE_URL": database_url, **model_settings.environment()},
        ),
        # "Not available" comes back as a tool error, which spends a retry; a question
        # about several unknown Companies needs more than the default single retry.
        max_retries=3,
    )


def build_agent() -> Agent[None, Answer]:
    # No model, data server or instructions here: the CLI picks all three at run
    # time, so importing this module never needs an API key, a database or Langfuse.
    # deps_type pins deps to None; left out, type checkers infer `object` and the
    # validator's RunContext[None] no longer matches.
    agent = Agent(
        None,
        deps_type=type(None),
        output_type=Answer,
    )
    agent.output_validator(facts_must_come_from_tool)
    agent.output_validator(citations_must_come_from_search)
    agent.output_validator(share_prices_must_come_from_tool)
    agent.output_validator(price_changes_must_come_from_tool)
    return agent


def facts_must_come_from_tool(ctx: RunContext[None], answer: Answer) -> Answer:
    returned = _facts_returned_by_tool(ctx)
    invented = [fact for fact in answer.facts if fact not in returned]
    if invented:
        raise ModelRetry(
            f"These facts were not returned by {GET_FINANCIAL_FACT_TOOL} in this conversation: "
            f"{[fact.model_dump(mode='json') for fact in invented]}. "
            "Copy Financial Facts exactly from the tool results, or call the tool again."
        )
    return answer


def citations_must_come_from_search(ctx: RunContext[None], answer: Answer) -> Answer:
    returned = [Citation.of(passage) for passage in _searched_passages(ctx.messages)]
    invented = [citation for citation in answer.citations if citation not in returned]
    if invented:
        raise ModelRetry(
            f"These citations name Passages {SEARCH_FILINGS_TOOL} did not return in this "
            f"conversation: {[citation.model_dump(mode='json') for citation in invented]}. "
            "Cite only Passages from the search results, copying their id, ticker, filing "
            "and section exactly, or search again."
        )
    return answer


def share_prices_must_come_from_tool(ctx: RunContext[None], answer: Answer) -> Answer:
    _must_come_from(ctx, GET_SHARE_PRICE_TOOL, SharePrice, answer.share_prices, "Share Prices")
    return answer


def price_changes_must_come_from_tool(ctx: RunContext[None], answer: Answer) -> Answer:
    _must_come_from(ctx, GET_PRICE_CHANGE_TOOL, PriceChange, answer.price_changes, "Price Changes")
    return answer


def _must_come_from[T: BaseModel](
    ctx: RunContext[None], tool_name: str, model: type[T], listed: list[T], what: str
) -> None:
    """Ask the model to retry when `listed` holds a value the tool did not return."""
    returned = [model.model_validate(result) for result in _tool_results(ctx.messages, tool_name)]
    invented = [value for value in listed if value not in returned]
    if invented:
        raise ModelRetry(
            f"These {what} were not returned by {tool_name} in this conversation: "
            f"{[value.model_dump(mode='json') for value in invented]}. "
            f"Copy {what} exactly from the tool results, or call the tool again."
        )


def cited_passages(messages: list[ModelMessage], citations: list[Citation]) -> list[Passage]:
    """The Passages the citations name, with their text, as the search returned them."""
    by_id = {passage.id: passage for passage in _searched_passages(messages)}
    return [by_id[citation.passage_id] for citation in citations]


def _facts_returned_by_tool(ctx: RunContext[None]) -> list[FinancialFact]:
    return [
        FinancialFact.model_validate(fact)
        for fact in _tool_results(ctx.messages, GET_FINANCIAL_FACT_TOOL)
    ]


def _searched_passages(messages: list[ModelMessage]) -> list[Passage]:
    return [
        Passage.model_validate(passage)
        for result in _tool_results(messages, SEARCH_FILINGS_TOOL)
        for passage in result
    ]


def _tool_results(messages: list[ModelMessage], tool_name: str) -> list[Any]:
    """What each successful call of the tool returned in this conversation."""
    results = []
    for message in messages:
        for part in message.parts:
            # A tool error (e.g. data not available) also arrives as a return part,
            # marked "retried" and carrying the error text instead of a result.
            if (
                isinstance(part, ToolReturnPart)
                and part.tool_name == tool_name
                and part.outcome == "success"
            ):
                content = part.content
                if isinstance(content, str):
                    content = json.loads(content)
                results.append(content)
    return results


agent = build_agent()
