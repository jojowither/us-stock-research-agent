"""Seam 1: run stock-ingest against SEC samples, then look up through the MCP tool."""

import json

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


# A hand-made 10-K: (SEC fiscal year, filed date, {concept: [(start, end, value)]}).
type HandMade10K = tuple[int, str, dict[str, list[tuple[str, str, int]]]]


def serve_hand_made_msft(sec_responses: dict[str, bytes], *ten_ks: HandMade10K) -> None:
    """Answer MSFT's companyfacts with hand-made 10-Ks, for cases no real sample has."""
    usd: dict[str, list[dict]] = {}
    for fy, filed, concepts in ten_ks:
        filing = {"accn": f"0000789019-{filed}", "fy": fy, "fp": "FY", "form": "10-K",
                  "filed": filed}  # fmt: skip
        for concept, entries in concepts.items():
            usd.setdefault(concept, []).extend(
                {"start": start, "end": end, "val": value, **filing}
                for start, end, value in entries
            )
    companyfacts = {"facts": {"us-gaap": {c: {"units": {"USD": es}} for c, es in usd.items()}}}
    sec_responses[ingestion.COMPANY_FACTS_URL.format(cik=789019)] = json.dumps(
        companyfacts
    ).encode()


async def test_a_concept_holding_only_comparatives_does_not_take_the_10ks_fiscal_year(
    ingest, sec_responses
):
    """This 10-K tags its own year under one concept and last year under another.

    The comparative is not the 10-K's own period, so it must not become FY2019.
    """
    serve_hand_made_msft(
        sec_responses,
        (
            2019,
            "2019-08-01",
            {
                "Revenues": [("2017-07-01", "2018-06-30", 110_000)],
                "SalesRevenueNet": [("2018-07-01", "2019-06-30", 125_000)],
            },
        ),
    )
    assert ingest("MSFT") == 0

    fact = await lookup(ticker="MSFT", metric="revenue", fiscal_year=2019)

    assert (fact["period_end"], fact["value"]) == ("2019-06-30", 125_000)


async def test_a_company_naming_its_year_after_the_year_it_starts_keeps_that_name(
    ingest, sec_responses
):
    """Like Target: the year ending 2026-01-31 is FY2025, so every year is named so."""
    serve_hand_made_msft(
        sec_responses,
        (2024, "2025-03-12", {"Revenues": [("2024-02-04", "2025-02-01", 100)]}),
        (2025, "2026-03-11", {"Revenues": [("2025-02-02", "2026-01-31", 110)]}),
    )
    assert ingest("MSFT") == 0

    fact = await lookup(ticker="MSFT", metric="revenue", fiscal_year=2024)

    assert fact["period_end"] == "2025-02-01"


async def test_a_52_week_year_ending_on_january_1_counts_as_the_year_before(ingest, sec_responses):
    serve_hand_made_msft(
        sec_responses,
        (2021, "2022-02-20", {"Revenues": [("2021-01-03", "2022-01-01", 100)]}),
        (2022, "2023-02-19", {"Revenues": [("2022-01-02", "2022-12-31", 110)]}),
    )
    assert ingest("MSFT") == 0

    fact = await lookup(ticker="MSFT", metric="revenue", fiscal_year=2021)

    assert fact["period_end"] == "2022-01-01"


# Walmart names a Fiscal Year after the January it ends in. Its 10-Ks filed 2010 to
# 2014 carry an SEC fiscal year one too low, so FY2010 to FY2014 test the naming.
WALMART_10K_VALUES = [
    ("revenue", 2010, "2010-01-31", 408_214_000_000, "2010-03-30"),
    ("revenue", 2014, "2014-01-31", 476_294_000_000, "2014-03-21"),
    ("net_income", 2014, "2014-01-31", 16_022_000_000, "2014-03-21"),
    ("revenue", 2026, "2026-01-31", 713_163_000_000, "2026-03-13"),
]


@pytest.mark.parametrize(
    ("metric", "fiscal_year", "period_end", "value", "filed_on"), WALMART_10K_VALUES
)
async def test_a_january_year_end_keeps_the_companys_fiscal_year(
    ingest, metric, fiscal_year, period_end, value, filed_on
):
    assert ingest("WMT") == 0

    fact = await lookup(ticker="WMT", metric=metric, fiscal_year=fiscal_year)

    assert (fact["period_end"], fact["value"], fact["filing"]["filed_on"]) == (
        period_end,
        value,
        filed_on,
    )


async def test_every_walmart_fiscal_year_is_the_one_ending_that_january(ingest):
    assert ingest("WMT") == 0

    for fiscal_year in range(2010, 2027):
        fact = await lookup(ticker="WMT", metric="revenue", fiscal_year=fiscal_year)
        assert fact["period_end"] == f"{fiscal_year}-01-31"


async def test_revenue_is_the_total_not_only_revenue_from_customer_contracts(ingest):
    """Berkshire's 10-K tags both; the narrower concept leaves out insurance premiums."""
    assert ingest("BRK.B") == 0

    fact = await lookup(ticker="BRK.B", metric="revenue", fiscal_year=2018)

    assert fact["value"] == 247_837_000_000


async def test_a_ticker_with_a_dot_resolves_although_the_sec_writes_a_dash(ingest):
    """The SEC's ticker file has BRK-B; people write BRK.B."""
    assert ingest("BRK.B") == 0

    fact = await lookup(ticker="BRK.B", metric="net_income", fiscal_year=2025)

    assert (fact["ticker"], fact["value"]) == ("BRK.B", 66_968_000_000)
    assert (await lookup(ticker="brk-b", metric="net_income"))["ticker"] == "BRK.B"


@pytest.mark.parametrize(
    ("metric", "value"), [("revenue", 182_447_000_000), ("net_income", 57_048_000_000)]
)
async def test_a_banks_revenue_is_its_total_net_revenue(ingest, metric, value):
    assert ingest("JPM") == 0

    assert (await lookup(ticker="JPM", metric=metric, fiscal_year=2025))["value"] == value


async def test_a_financial_metric_with_no_listed_concept_is_skipped_and_reported(
    ingest, sec_responses, capsys
):
    serve_hand_made_msft(
        sec_responses,
        (2025, "2025-07-30", {"NetIncomeLoss": [("2024-07-01", "2025-06-30", 100)]}),
    )

    assert ingest("MSFT") == 0

    assert capsys.readouterr().out == (
        "MSFT: stored 1 Financial Facts\n"
        "MSFT: skipped revenue: no annual 10-K value under Revenues, "
        "RevenueFromContractWithCustomerExcludingAssessedTax or SalesRevenueNet\n"
    )
    with pytest.raises(ToolError):
        await lookup(ticker="MSFT", metric="revenue")


async def test_two_periods_in_one_fiscal_year_keep_the_later_and_say_so(
    ingest, sec_responses, capsys
):
    """A Company moving its year end from June to December reports two 2019 years."""
    serve_hand_made_msft(
        sec_responses,
        (2019, "2019-08-01", {"Revenues": [("2018-07-01", "2019-06-30", 100)]}),
        (2019, "2020-02-20", {"Revenues": [("2019-01-01", "2019-12-31", 110)]}),
    )

    assert ingest("MSFT") == 0

    assert (
        "MSFT: revenue has two periods in fiscal year 2019 (ending 2019-06-30 and "
        "2019-12-31); kept the one ending 2019-12-31\n"
    ) in capsys.readouterr().out
    assert (await lookup(ticker="MSFT", metric="revenue", fiscal_year=2019))["value"] == 110


async def test_two_periods_under_different_concepts_are_a_clash_too(ingest, sec_responses, capsys):
    serve_hand_made_msft(
        sec_responses,
        (2019, "2019-08-01", {"Revenues": [("2018-07-01", "2019-06-30", 100)]}),
        (
            2019,
            "2020-02-20",
            {"SalesRevenueNet": [("2019-01-01", "2019-12-31", 110)]},
        ),
    )

    assert ingest("MSFT") == 0

    assert capsys.readouterr().out.count("revenue has two periods in fiscal year 2019") == 1
    assert (await lookup(ticker="MSFT", metric="revenue", fiscal_year=2019))["value"] == 110


def test_an_sec_value_ingestion_cannot_read_fails_that_company_only(
    empty_database, sec, sec_responses, capsys
):
    serve_hand_made_msft(
        sec_responses,
        (2025, "2025-07-30", {"NetIncomeLoss": [("2024-07-01", "2025-06-30", 100)]}),
    )
    broken = json.loads(sec_responses[ingestion.COMPANY_FACTS_URL.format(cik=789019)])
    broken["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"][0]["val"] = "n/a"
    sec_responses[ingestion.COMPANY_FACTS_URL.format(cik=789019)] = json.dumps(broken).encode()

    exit_code = ingestion.main(["MSFT", "AAPL"], transport=sec)

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == (
        "stock-ingest: MSFT: the SEC's NetIncomeLoss data has a value Ingestion cannot "
        "read, so nothing was stored for it\n"
    )
    assert "AAPL: stored " in captured.out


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
