"""Seam: run stock-ingest-prices against a fake Tiingo, then look up through the MCP tools."""

import pytest
from conftest import tiingo_day
from fastmcp import Client
from fastmcp.exceptions import ToolError

from stock_agent.mcp_server import mcp
from stock_agent.prices import GET_PRICE_CHANGE_TOOL, GET_SHARE_PRICE_TOOL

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


async def price_change(**arguments) -> dict:
    async with Client(mcp) as client:
        result = await client.call_tool(GET_PRICE_CHANGE_TOOL, arguments)
    assert result.structured_content is not None
    return result.structured_content


async def test_a_price_change_compares_adjusted_closes(apple_prices):
    # Adjusted Close 200.25 -> 206.75 is +3.25%; the Share Prices (201.5 -> 208.0) would
    # give +3.23%.
    assert await price_change(ticker="AAPL", start="2026-06-26", end="2026-07-06") == {
        "ticker": "AAPL",
        "start_trading_day": "2026-06-26",
        "end_trading_day": "2026-07-06",
        "start_adjusted_close": "200.25",
        "end_adjusted_close": "206.75",
        "price_change_percent": "3.25",
    }


async def test_a_price_change_can_be_negative(apple_prices):
    result = await price_change(ticker="AAPL", start="2026-06-30", end="2026-07-01")

    # 203.875 -> 202.75 is -0.5518%.
    assert result["price_change_percent"] == "-0.55"


async def test_each_end_of_a_price_change_takes_the_last_trading_day_on_or_before_it(
    apple_prices,
):
    result = await price_change(ticker="AAPL", start="2026-06-28", end="2026-07-04")

    assert (result["start_trading_day"], result["end_trading_day"]) == (
        "2026-06-26",
        "2026-07-02",
    )
    # 200.25 -> 205.25 is +2.4969%.
    assert result["price_change_percent"] == "2.50"


async def test_a_price_change_ending_before_it_starts_is_an_error(apple_prices):
    with pytest.raises(ToolError) as error:
        await price_change(ticker="AAPL", start="2026-07-06", end="2026-06-26")

    assert str(error.value) == (
        "No Price Change for AAPL: the start, 2026-07-06, is after the end, 2026-06-26."
    )


async def test_a_price_change_without_prices_near_an_end_says_so(apple_prices):
    with pytest.raises(ToolError) as error:
        await price_change(ticker="AAPL", start="2026-01-02", end="2026-07-06")

    assert str(error.value) == (
        "No Share Price for AAPL on 2026-01-02: no Trading Day in the 7 days up to it. "
        "AAPL has Share Prices from 2026-06-26 to 2026-07-06."
    )


async def test_a_rerun_replaces_restated_adjusted_closes(
    apple_prices, ingest_prices, tiingo_prices
):
    # A dividend after 2026-07-06 restates every earlier Adjusted Close.
    tiingo_prices["AAPL"] = [
        tiingo_day("2026-06-26", 201.5, 199.25),
        tiingo_day("2026-07-06", 208.0, 205.75),
    ]
    assert ingest_prices("AAPL") == 0

    result = await price_change(ticker="AAPL", start="2026-06-26", end="2026-07-06")

    assert (result["start_adjusted_close"], result["end_adjusted_close"]) == ("199.25", "205.75")


async def test_a_price_change_halfway_between_two_cents_rounds_up(
    ingest, ingest_prices, tiingo_prices
):
    assert ingest("AAPL") == 0
    # 200 -> 200.25 is exactly +0.125%.
    tiingo_prices["AAPL"] = [
        tiingo_day("2026-06-29", 200.0, 200.0),
        tiingo_day("2026-06-30", 200.25, 200.25),
    ]
    assert ingest_prices("AAPL") == 0

    result = await price_change(ticker="AAPL", start="2026-06-29", end="2026-06-30")

    assert result["price_change_percent"] == "0.13"


async def test_a_period_within_one_trading_day_has_no_price_change(apple_prices):
    with pytest.raises(ToolError) as error:
        await price_change(ticker="AAPL", start="2026-07-04", end="2026-07-05")

    assert str(error.value) == (
        "No Price Change for AAPL from 2026-07-04 to 2026-07-05: both days take the close of "
        "the same Trading Day, 2026-07-02. Use get_share_price for one day's price."
    )


async def test_a_zero_adjusted_close_at_the_start_has_no_price_change(
    ingest, ingest_prices, tiingo_prices
):
    assert ingest("AAPL") == 0
    tiingo_prices["AAPL"] = [
        tiingo_day("2026-06-29", 0.0, 0.0),
        tiingo_day("2026-06-30", 200.0, 200.0),
    ]
    assert ingest_prices("AAPL") == 0

    with pytest.raises(ToolError) as error:
        await price_change(ticker="AAPL", start="2026-06-29", end="2026-06-30")

    assert str(error.value) == (
        "No Price Change for AAPL from 2026-06-29 to 2026-06-30: its Adjusted Close on "
        "2026-06-29 is 0."
    )
