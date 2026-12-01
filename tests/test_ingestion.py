"""Seam 1: run stock-ingest against SEC samples, then look up through the MCP tool."""

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from stock_agent import ingestion
from stock_agent.mcp_server import mcp

pytestmark = pytest.mark.anyio


async def lookup(**arguments) -> dict:
    async with Client(mcp) as client:
        result = await client.call_tool("get_financial_fact", arguments)
    assert result.structured_content is not None
    return result.structured_content


# Expected values come from each 10-K, matched by period end. FY2025 and FY2026 are
# the values slice 1 hard-coded; FY2010 is from before Apple used the current
# Revenue concept.
APPLE_10K_VALUES = [
    ("revenue", 2026, "2026-09-26", 478_834_000_000, "2026-11-03"),
    ("revenue", 2025, "2025-09-27", 416_161_000_000, "2025-10-31"),
    ("net_income", 2026, "2026-09-26", 132_175_000_000, "2026-11-03"),
    ("net_income", 2025, "2025-09-27", 112_010_000_000, "2025-10-31"),
    ("revenue", 2010, "2010-09-25", 65_225_000_000, "2010-10-27"),
    ("net_income", 2010, "2010-09-25", 14_013_000_000, "2010-10-27"),
]


@pytest.mark.parametrize(
    ("metric", "fiscal_year", "period_end", "value", "filed_on"), APPLE_10K_VALUES
)
async def test_ingested_financial_facts_match_the_10k(
    ingest, metric, fiscal_year, period_end, value, filed_on
):
    assert ingest("AAPL") == 0

    assert await lookup(ticker="AAPL", metric=metric, fiscal_year=fiscal_year) == {
        "ticker": "AAPL",
        "metric": metric,
        "fiscal_year": fiscal_year,
        "period_end": period_end,
        "value": value,
        "unit": "USD",
        "filing": {"form": "10-K", "filed_on": filed_on},
    }


@pytest.mark.parametrize("metric", ["revenue", "net_income"])
async def test_comparative_periods_keep_their_own_fiscal_year(ingest, metric):
    """A 10-K repeats earlier years; each Fiscal Year must still be its own period."""
    assert ingest("AAPL") == 0

    # FY2009 is the first Fiscal Year in Apple's XBRL 10-Ks.
    for fiscal_year in range(2009, 2027):
        fact = await lookup(ticker="AAPL", metric=metric, fiscal_year=fiscal_year)
        # Apple's Fiscal Year ends in late September of the year it is named after.
        assert fact["period_end"].startswith(f"{fiscal_year}-09")


async def test_omitting_fiscal_year_returns_the_latest(ingest):
    assert ingest("AAPL") == 0

    fact = await lookup(ticker="AAPL", metric="revenue")

    assert (fact["fiscal_year"], fact["value"]) == (2026, 478_834_000_000)


async def test_lowercase_ticker_is_normalised_to_upper_case(ingest):
    assert ingest("aapl") == 0

    assert (await lookup(ticker=" aapl ", metric="revenue"))["ticker"] == "AAPL"


async def test_reports_what_it_stored(ingest, capsys):
    assert ingest("AAPL") == 0

    assert capsys.readouterr().out.startswith("AAPL: stored ")


def test_ingestion_needs_a_user_agent_for_the_sec(empty_database, sec, monkeypatch, capsys):
    monkeypatch.delenv("SEC_USER_AGENT")

    exit_code = ingestion.main(["AAPL"], transport=sec)

    assert exit_code == 2
    assert capsys.readouterr().err == (
        "stock-ingest: SEC_USER_AGENT is not set. The SEC requires a name and contact email "
        "in every request, e.g. SEC_USER_AGENT='Jane Doe jane@example.com'.\n"
    )


async def test_unknown_ticker_says_no_financial_fact(ingest):
    assert ingest("AAPL") == 0

    with pytest.raises(
        ToolError, match=r"^No revenue Financial Fact for TSLA in any fiscal year\."
    ):
        await lookup(ticker="TSLA", metric="revenue")


async def test_unavailable_fiscal_year_lists_that_companys_fiscal_years(ingest):
    assert ingest("AAPL") == 0

    with pytest.raises(ToolError) as error:
        await lookup(ticker="AAPL", metric="net_income", fiscal_year=1990)

    message = str(error.value)
    assert message.startswith("No net_income Financial Fact for AAPL in fiscal year 1990. ")
    assert "AAPL (fiscal years " in message and "2025, 2026)" in message


async def test_unsupported_financial_metric_is_rejected(ingest):
    assert ingest("AAPL") == 0

    with pytest.raises(ToolError, match="Input should be 'revenue' or 'net_income'"):
        await lookup(ticker="AAPL", metric="ebitda")
