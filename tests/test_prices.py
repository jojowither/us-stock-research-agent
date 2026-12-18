"""Seam: run stock-ingest-prices against a fake Tiingo, then look up through the MCP tools."""

import pytest
from fastmcp import Client

from stock_agent.mcp_server import mcp
from stock_agent.prices import GET_SHARE_PRICE_TOOL

pytestmark = pytest.mark.anyio


async def share_price(**arguments) -> dict:
    async with Client(mcp) as client:
        result = await client.call_tool(GET_SHARE_PRICE_TOOL, arguments)
    assert result.structured_content is not None
    return result.structured_content


async def test_an_ingested_trading_days_share_price_is_looked_up(ingest, ingest_prices):
    assert ingest("AAPL") == 0
    assert ingest_prices("AAPL") == 0

    assert await share_price(ticker="AAPL", date="2026-06-30") == {
        "ticker": "AAPL",
        "trading_day": "2026-06-30",
        "share_price": "205.125",
        "currency": "USD",
    }


async def test_price_ingestion_needs_no_sec_user_agent_or_model_credentials(
    ingest, ingest_prices, monkeypatch
):
    assert ingest("AAPL") == 0
    monkeypatch.delenv("SEC_USER_AGENT")
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    assert ingest_prices("AAPL") == 0
