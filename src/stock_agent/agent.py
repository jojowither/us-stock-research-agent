import json
import sys

from fastmcp.client.transports import StdioTransport
from pydantic import BaseModel, Field
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.messages import ToolReturnPart

from stock_agent.facts import GET_FINANCIAL_FACT_TOOL, FinancialFact


class Answer(BaseModel):
    """The final answer to the question, with the Financial Facts it relied on."""

    text: str = Field(
        description=(
            "The answer to the question. State the Fiscal Year and period end of every "
            "value, and take every value from `facts`."
        )
    )
    facts: list[FinancialFact] = Field(
        description=(
            f"Every Financial Fact the answer relied on, copied exactly from "
            f"{GET_FINANCIAL_FACT_TOOL} results."
        )
    )


def data_server(database_url: str) -> MCPToolset:
    """The MCP server process that looks up Financial Facts in `database_url`."""
    return MCPToolset(
        StdioTransport(
            command=sys.executable,
            args=["-m", "stock_agent.mcp_server"],
            # The subprocess inherits only a few variables such as PATH, so the
            # database location has to be passed explicitly.
            env={"DATABASE_URL": database_url},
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


def _facts_returned_by_tool(ctx: RunContext[None]) -> list[FinancialFact]:
    facts = []
    for message in ctx.messages:
        for part in message.parts:
            # A tool error (e.g. data not available) also arrives as a return part,
            # marked "retried" and carrying the error text instead of a Financial Fact.
            if (
                isinstance(part, ToolReturnPart)
                and part.tool_name == GET_FINANCIAL_FACT_TOOL
                and part.outcome == "success"
            ):
                content = part.content
                if isinstance(content, str):
                    content = json.loads(content)
                facts.append(FinancialFact.model_validate(content))
    return facts


agent = build_agent()
