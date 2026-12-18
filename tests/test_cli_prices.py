"""stock-agent answering price questions: a scripted LLM drives the real data server process."""

import json
from typing import cast

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from stock_agent.agent import agent
from stock_agent.cli import main
from stock_agent.prices import GET_PRICE_CHANGE_TOOL, GET_SHARE_PRICE_TOOL

QUESTION = "What did AAPL close at on 2026-06-30?"


@pytest.fixture(autouse=True)
def apple_prices_in_database(ingest, ingest_prices, monkeypatch):
    assert ingest("AAPL") == 0
    assert ingest_prices("AAPL") == 0
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")


def tool_result(messages: list[ModelMessage], tool_name: str) -> dict | None:
    """What the tool returned in the last message, or None when it holds no result."""
    for part in messages[-1].parts:
        if isinstance(part, ToolReturnPart) and part.tool_name == tool_name:
            assert part.outcome == "success", part.content
            content = part.content
            return cast(dict, json.loads(content) if isinstance(content, str) else content)
    return None


def pricing_llm(share_prices=lambda price: [price], arguments=None) -> FunctionModel:
    """Stand-in LLM: look up one Share Price, then answer listing what `share_prices` picks.
    After a rejection it answers with the price the tool returned."""
    returned: list[dict] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        output_tool = info.output_tools[0].name
        price = tool_result(messages, GET_SHARE_PRICE_TOOL)
        if price is None and not returned:
            args = arguments or {"ticker": "AAPL", "date": "2026-06-30"}
            return ModelResponse(parts=[ToolCallPart(GET_SHARE_PRICE_TOOL, args)])
        listed = share_prices(price) if price is not None else returned
        if price is not None:
            returned.append(price)
        final = {"text": "AAPL closed at US$205.13 on 2026-06-30.", "facts": [],
                 "share_prices": listed}  # fmt: skip
        return ModelResponse(parts=[ToolCallPart(output_tool, final)])

    return FunctionModel(respond)


def test_the_answer_prints_each_share_price_it_used(capfd):
    with agent.override(model=pricing_llm()):
        exit_code = main([QUESTION])

    out = capfd.readouterr().out
    assert exit_code == 0
    assert "AAPL closed at US$205.13 on 2026-06-30." in out
    assert "- AAPL Share Price on 2026-06-30: 205.125 USD" in out


@pytest.mark.parametrize(
    "listed",
    [
        lambda price: [{**price, "share_price": "999.99"}],
        lambda price: [price, {**price, "trading_day": "2026-06-29"}],
    ],
    ids=["changed price", "added price"],
)
def test_a_share_price_the_tool_did_not_return_is_rejected(capfd, listed):
    with agent.override(model=pricing_llm(listed)):
        exit_code = main([QUESTION])

    out = capfd.readouterr().out
    assert exit_code == 0
    assert "999.99" not in out
    assert "2026-06-29" not in out
    assert "- AAPL Share Price on 2026-06-30: 205.125 USD" in out


def test_share_prices_never_returned_until_the_retries_run_out_is_an_agent_error(capfd):
    def invent(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        invented = {"ticker": "AAPL", "trading_day": "2026-06-30", "share_price": "1.00",
                    "currency": "USD"}  # fmt: skip
        final = {"text": "AAPL closed at US$1.00.", "facts": [], "share_prices": [invented]}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])

    with agent.override(model=FunctionModel(invent)):
        exit_code = main([QUESTION])

    captured = capfd.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert "stock-agent: the model did not produce a valid answer" in captured.err


CHANGE_QUESTION = "How much did AAPL change from 2026-06-26 to 2026-07-06?"


def changing_llm(price_changes=lambda change: [change]) -> FunctionModel:
    """Stand-in LLM: look up one Price Change, then answer listing what `price_changes`
    picks; after a rejection, answer with the change the tool returned."""
    returned: list[dict] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        change = tool_result(messages, GET_PRICE_CHANGE_TOOL)
        if change is None and not returned:
            args = {"ticker": "AAPL", "start": "2026-06-26", "end": "2026-07-06"}
            return ModelResponse(parts=[ToolCallPart(GET_PRICE_CHANGE_TOOL, args)])
        listed = price_changes(change) if change is not None else returned
        if change is not None:
            returned.append(change)
        final = {"text": "AAPL rose 3.25%, dividends reinvested.", "facts": [],
                 "price_changes": listed}  # fmt: skip
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, final)])

    return FunctionModel(respond)


def test_the_answer_prints_each_price_change_it_used(capfd):
    with agent.override(model=changing_llm()):
        exit_code = main([CHANGE_QUESTION])

    out = capfd.readouterr().out
    assert exit_code == 0
    assert "AAPL rose 3.25%, dividends reinvested." in out
    assert (
        "- AAPL Price Change from 2026-06-26 to 2026-07-06: +3.25% (Adjusted Close 200.25 "
        "to 206.75, dividends reinvested)"
    ) in out


def test_a_price_change_the_tool_did_not_return_is_rejected(capfd):
    with agent.override(
        model=changing_llm(lambda change: [{**change, "price_change_percent": "9.99"}])
    ):
        exit_code = main([CHANGE_QUESTION])

    out = capfd.readouterr().out
    assert exit_code == 0
    assert "9.99" not in out
    assert "+3.25%" in out
