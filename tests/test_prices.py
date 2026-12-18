"""Seam: run stock-ingest-prices against a fake Tiingo, then look up through the MCP tools."""

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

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


@pytest.fixture
def apple_prices(ingest, ingest_prices):
    """AAPL's synthetic prices: Trading Days 2026-06-26, 06-29, 06-30, 07-01, 07-02, 07-06."""
    assert ingest("AAPL") == 0
    assert ingest_prices("AAPL") == 0


@pytest.mark.parametrize(
    ("asked", "trading_day", "price"),
    [
        ("2026-07-04", "2026-07-02", "206.5"),  # A Saturday, after a holiday Friday.
        ("2026-07-05", "2026-07-02", "206.5"),  # Never the Monday after.
        ("2026-06-28", "2026-06-26", "201.5"),
        ("2026-07-13", "2026-07-06", "208.0"),  # Exactly 7 days after the last Trading Day.
    ],
)
async def test_a_day_without_trading_takes_the_last_trading_day_before_it(
    apple_prices, asked, trading_day, price
):
    result = await share_price(ticker="AAPL", date=asked)

    assert (result["trading_day"], result["share_price"]) == (trading_day, price)


@pytest.mark.parametrize("asked", ["2026-06-25", "2026-06-01", "2026-07-14", "2027-01-04"])
async def test_a_day_with_no_trading_day_in_the_7_days_before_it_has_no_share_price(
    apple_prices, asked
):
    with pytest.raises(ToolError) as error:
        await share_price(ticker="AAPL", date=asked)

    assert str(error.value) == (
        f"No Share Price for AAPL on {asked}: no Trading Day in the 7 days up to it. "
        "AAPL has Share Prices from 2026-06-26 to 2026-07-06."
    )


async def test_without_a_date_the_latest_trading_day_is_returned(apple_prices):
    result = await share_price(ticker="AAPL")

    assert (result["trading_day"], result["share_price"]) == ("2026-07-06", "208.0")


async def test_a_company_never_ingested_has_no_share_price(apple_prices):
    with pytest.raises(ToolError) as error:
        await share_price(ticker="MSFT", date="2026-06-30")

    assert str(error.value) == (
        "No Share Price for MSFT: no Company with this ticker has been ingested."
    )


async def test_a_company_without_ingested_prices_says_what_is_available(ingest):
    assert ingest("AAPL") == 0

    with pytest.raises(ToolError) as error:
        await share_price(ticker="AAPL", date="2026-06-30")

    assert str(error.value) == (
        "No Share Price for AAPL: its prices have not been ingested, so only its "
        "Financial Facts and 10-K text are available."
    )
