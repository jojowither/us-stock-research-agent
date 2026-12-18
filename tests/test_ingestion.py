"""Seam 1: run stock-ingest against SEC samples, then look up through the MCP tool."""

import itertools
import json
import time

import httpx
import pytest
from conftest import CountingEmbeddingModel, ingest_settings
from fastmcp import Client
from fastmcp.exceptions import ToolError

from stock_agent import db, ingestion
from stock_agent.facts import FinancialMetric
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
        "MSFT: stored 1 Financial Facts, skipped 1 Financial Metrics\n"
        "MSFT: skipped revenue: no annual 10-K value under Revenues, "
        "RevenueFromContractWithCustomerExcludingAssessedTax or SalesRevenueNet\n"
        "MSFT: stored 5 Passages of Item 1A from the 10-K filed 2026-02-01 (5 newly embedded)\n"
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

    exit_code = ingestion.main(
        ["MSFT", "AAPL"],
        transport=sec,
        settings=ingest_settings(),
        embedding_model=CountingEmbeddingModel(),
    )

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
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")

    exit_code = ingestion.main(["AAPL"], transport=sec, embedding_model=CountingEmbeddingModel())

    assert exit_code == 2
    assert capsys.readouterr().err == (
        "stock-ingest: SEC_USER_AGENT is not set. The SEC requires a name and contact email "
        "in every request, e.g. SEC_USER_AGENT='Jane Doe jane@example.com'.\n"
    )


async def test_an_unknown_company_is_named_alone(ingest):
    assert ingest("AAPL", "WMT") == 0

    with pytest.raises(ToolError) as error:
        await lookup(ticker="TSLA", metric="revenue")

    assert str(error.value) == (
        "No Financial Facts for TSLA: no Company with this ticker has been ingested."
    )


async def test_a_missing_fiscal_year_lists_that_companys_fiscal_years(ingest):
    assert ingest("AAPL", "WMT") == 0

    with pytest.raises(ToolError) as error:
        await lookup(ticker="AAPL", metric="net_income", fiscal_year=1990)

    # Apple's XBRL 10-Ks cover FY2009 to FY2026.
    years = ", ".join(str(year) for year in range(2009, 2027))
    assert str(error.value) == (
        f"No net_income Financial Fact for AAPL in fiscal year 1990. "
        f"AAPL has net_income for fiscal years {years}."
    )


@pytest.mark.parametrize("fiscal_year", [2025, None])
async def test_a_financial_metric_the_company_lacks_is_named_as_not_available(
    ingest, sec_responses, fiscal_year
):
    serve_hand_made_msft(
        sec_responses,
        (2025, "2025-07-30", {"NetIncomeLoss": [("2024-07-01", "2025-06-30", 100)]}),
    )
    assert ingest("MSFT", "AAPL") == 0

    with pytest.raises(ToolError) as error:
        await lookup(ticker="MSFT", metric="revenue", fiscal_year=fiscal_year)

    assert str(error.value) == (
        "No revenue Financial Facts for MSFT: revenue is not available for this Company."
    )


async def test_unsupported_financial_metric_is_rejected(ingest):
    assert ingest("AAPL") == 0

    with pytest.raises(ToolError, match="Input should be 'revenue' or 'net_income'"):
        await lookup(ticker="AAPL", metric="ebitda")


# Batches and re-runs


def stored_facts(database_url: str, *tickers: str) -> list:
    with db.connect(database_url) as conn:
        return [
            fact
            for ticker in tickers
            for metric in FinancialMetric
            for fact in db.find_facts(conn, metric, ticker)
        ]


def test_an_unknown_ticker_in_a_batch_fails_alone(ingest, empty_database, capsys):
    assert ingest("AAPL", "ZZZZ", "WMT") == 1

    captured = capsys.readouterr()
    assert captured.err == "stock-ingest: ZZZZ: no SEC Company has this ticker\n"
    assert {f.ticker for f in stored_facts(empty_database, "AAPL", "ZZZZ", "WMT")} == {
        "AAPL",
        "WMT",
    }


def test_running_ingestion_twice_stores_the_same_financial_facts(ingest, empty_database):
    assert ingest("AAPL", "WMT") == 0
    first = stored_facts(empty_database, "AAPL", "WMT")

    assert ingest("AAPL", "WMT") == 0

    assert stored_facts(empty_database, "AAPL", "WMT") == first


def test_with_no_tickers_ingestion_loads_the_default_list(ingest, sec_responses, capsys):
    # The samples hold facts for four of the ten; the rest answer with one hand-made 10-K.
    one_10k = {"start": "2024-07-01", "end": "2025-06-30", "val": 100, "accn": "1", "fy": 2025,
               "form": "10-K", "filed": "2025-07-30"}  # fmt: skip
    companyfacts = {"facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": [one_10k]}}}}}
    for cik in (789019, 1045810, 1652044, 1018724, 1326801, 1318605):
        sec_responses[ingestion.COMPANY_FACTS_URL.format(cik=cik)] = json.dumps(
            companyfacts
        ).encode()

    assert ingest() == 0

    stored = [line.split(":")[0] for line in capsys.readouterr().out.splitlines()
              if " Financial Facts, " in line]  # fmt: skip
    assert stored == [
        "AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "WMT", "JPM", "BRK.B"
    ]  # fmt: skip


def test_a_rerun_drops_financial_facts_the_sec_no_longer_reports(
    ingest, empty_database, sec_responses
):
    serve_hand_made_msft(
        sec_responses,
        (2019, "2019-08-01", {"Revenues": [("2018-07-01", "2019-06-30", 100)]}),
        (2020, "2020-08-01", {"Revenues": [("2019-07-01", "2020-06-30", 110)]}),
    )
    assert ingest("MSFT") == 0
    serve_hand_made_msft(
        sec_responses,
        (2020, "2020-08-01", {"Revenues": [("2019-07-01", "2020-06-30", 110)]}),
    )

    assert ingest("MSFT") == 0

    assert [f.fiscal_year for f in stored_facts(empty_database, "MSFT")] == [2020]


def test_an_sec_error_for_one_company_keeps_its_previous_data(
    ingest, empty_database, sec_responses, capsys
):
    assert ingest("AAPL") == 0
    before = stored_facts(empty_database, "AAPL", "WMT")
    del sec_responses[ingestion.COMPANY_FACTS_URL.format(cik=320193)]
    capsys.readouterr()

    assert ingest("AAPL", "WMT") == 1

    assert capsys.readouterr().err == (
        "stock-ingest: AAPL: the SEC answered 404 Not Found, so nothing was stored for it\n"
    )
    after = stored_facts(empty_database, "AAPL", "WMT")
    assert [f for f in after if f.ticker == "AAPL"] == before
    assert any(f.ticker == "WMT" for f in after)


def test_an_unreachable_sec_fails_the_company_without_a_traceback(empty_database, sec, capsys):
    def respond(request: httpx.Request) -> httpx.Response:
        if "companyfacts" in str(request.url):
            raise httpx.ConnectError("no route to host", request=request)
        return sec.handle_request(request)

    assert (
        ingestion.main(
            ["AAPL"],
            transport=httpx.MockTransport(respond),
            settings=ingest_settings(),
            embedding_model=CountingEmbeddingModel(),
        )
        == 1
    )

    assert capsys.readouterr().err == (
        "stock-ingest: AAPL: could not reach the SEC (no route to host), so nothing was "
        "stored for it\n"
    )


def test_without_the_secs_tickers_file_nothing_is_ingested(ingest, sec_responses, capsys):
    del sec_responses[ingestion.COMPANY_TICKERS_URL]

    assert ingest("AAPL") == 1

    assert capsys.readouterr().err == (
        "stock-ingest: the SEC answered 404 Not Found for its tickers file, so nothing "
        "was ingested\n"
    )


@pytest.mark.parametrize(
    ("database_url", "reason"),
    [
        ("postgresql://stock:secret@localhost:1/stock", "Connection refused"),
        (
            "postgresql://stock:wrong@localhost:5432/stock",
            'password authentication failed for user "stock"',
        ),
    ],
)
def test_an_unreachable_database_is_a_setup_problem(sec, monkeypatch, capsys, database_url, reason):
    monkeypatch.setenv("DATABASE_URL", database_url)

    assert (
        ingestion.main(
            ["AAPL"],
            transport=sec,
            settings=ingest_settings(),
            embedding_model=CountingEmbeddingModel(),
        )
        == 2
    )

    [line] = capsys.readouterr().err.splitlines()
    port = database_url.rsplit(":", 1)[1].split("/")[0]
    assert line.startswith(f"stock-ingest: cannot connect to the database at localhost:{port} (")
    assert reason in line
    assert line.endswith("); is it running? Start it with `docker compose up -d`")
    assert "secret" not in line and "wrong" not in line


def test_a_malformed_database_url_is_a_setup_problem(sec, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@localhost:5432/stock?bogus=1")

    assert (
        ingestion.main(
            ["AAPL"],
            transport=sec,
            settings=ingest_settings(),
            embedding_model=CountingEmbeddingModel(),
        )
        == 2
    )

    assert capsys.readouterr().err == (
        "stock-ingest: DATABASE_URL is not a valid Postgres connection URL, "
        "e.g. postgresql://stock:stock@localhost:5432/stock\n"
    )


def test_a_database_error_while_storing_keeps_that_companys_previous_data(
    ingest, empty_database, sec_responses, capsys
):
    year = [("2018-07-01", "2019-06-30", 100)]
    serve_hand_made_msft(sec_responses, (2019, "2019-08-01", {"Revenues": year}))
    assert ingest("MSFT") == 0
    before = stored_facts(empty_database, "MSFT", "AAPL")
    # FY2019 changes, then FY2020 does not fit the database's 64-bit integer: the
    # whole Company's write must roll back, FY2019 included.
    serve_hand_made_msft(
        sec_responses,
        (2019, "2019-08-01", {"Revenues": [("2018-07-01", "2019-06-30", 200)]}),
        (2020, "2020-08-01", {"Revenues": [("2019-07-01", "2020-06-30", 10**20)]}),
    )
    capsys.readouterr()

    assert ingest("MSFT", "AAPL") == 1

    assert capsys.readouterr().err == (
        "stock-ingest: MSFT: the database refused its Financial Facts (bigint out of "
        "range), so nothing was stored for it\n"
    )
    after = stored_facts(empty_database, "MSFT", "AAPL")
    assert [f for f in after if f.ticker == "MSFT"] == before
    assert any(f.ticker == "AAPL" for f in after)


def test_sec_requests_are_spaced_at_least_a_fifth_of_a_second_apart(empty_database, sec):
    sent: list[float] = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(time.monotonic())
        return sec.handle_request(request)

    assert (
        ingestion.main(
            ["AAPL", "WMT"],
            transport=httpx.MockTransport(respond),
            settings=ingest_settings(),
            embedding_model=CountingEmbeddingModel(),
        )
        == 0
    )

    # The tickers file, then per Company its companyfacts, submissions listing and 10-K.
    assert len(sent) == 7
    assert all(later - earlier >= 0.2 for earlier, later in itertools.pairwise(sent))


def test_an_sec_answer_that_is_not_json_fails_the_company_without_a_traceback(
    ingest, sec_responses, capsys
):
    sec_responses[ingestion.COMPANY_FACTS_URL.format(cik=320193)] = b"<html>Busy</html>"

    assert ingest("AAPL", "WMT") == 1

    assert capsys.readouterr().err == (
        "stock-ingest: AAPL: the SEC answered with something other than JSON, so nothing "
        "was stored for it\n"
    )


def test_a_tickers_file_entry_ingestion_cannot_read_means_nothing_is_ingested(
    ingest, sec_responses, capsys
):
    index = json.loads(sec_responses[ingestion.COMPANY_TICKERS_URL])
    del index["0"]["cik_str"]
    sec_responses[ingestion.COMPANY_TICKERS_URL] = json.dumps(index).encode()

    assert ingest("WMT") == 1

    assert capsys.readouterr().err == (
        "stock-ingest: the SEC sent an entry Ingestion cannot read for its tickers file, "
        "so nothing was ingested\n"
    )


def test_a_database_refusing_the_schema_is_a_setup_problem(empty_database, sec, capsys):
    # A view where the companies table should be: the schema cannot reference it.
    with db.connect(empty_database) as conn:
        conn.execute("CREATE VIEW companies AS SELECT 1::bigint AS cik")
    try:
        assert (
            ingestion.main(
                ["AAPL"],
                transport=sec,
                request_gap=0,
                settings=ingest_settings(),
                embedding_model=CountingEmbeddingModel(),
            )
            == 2
        )
    finally:
        with db.connect(empty_database) as conn:
            conn.execute("DROP VIEW companies")

    assert capsys.readouterr().err == (
        'stock-ingest: the database refused the schema (referenced relation "companies" '
        "is not a table)\n"
    )


def test_an_sec_answer_with_no_financial_facts_keeps_the_previous_data(
    ingest, empty_database, sec_responses, capsys
):
    """A well-formed but empty answer must not wipe a Company's stored Financial Facts."""
    assert ingest("AAPL") == 0
    before = stored_facts(empty_database, "AAPL", "WMT")
    sec_responses[ingestion.COMPANY_FACTS_URL.format(cik=320193)] = b'{"facts": {}}'
    capsys.readouterr()

    assert ingest("AAPL", "WMT") == 1

    assert capsys.readouterr().err == (
        "stock-ingest: AAPL: the SEC has no annual 10-K value for any Financial Metric, "
        "so nothing was stored for it\n"
    )
    after = stored_facts(empty_database, "AAPL", "WMT")
    assert [f for f in after if f.ticker == "AAPL"] == before
    assert any(f.ticker == "WMT" for f in after)


async def test_two_tickers_sharing_a_cik_keep_the_one_ingested_last(ingest, sec_responses):
    """BRK.A and BRK.B are one Company to the SEC; a Company has one current ticker."""
    index = json.loads(sec_responses[ingestion.COMPANY_TICKERS_URL])
    index["brk-a"] = {"cik_str": 1067983, "ticker": "BRK-A", "title": "BERKSHIRE HATHAWAY INC"}
    sec_responses[ingestion.COMPANY_TICKERS_URL] = json.dumps(index).encode()

    assert ingest("BRK.B", "BRK.A") == 0

    assert (await lookup(ticker="BRK.A", metric="revenue", fiscal_year=2018))["value"] == (
        247_837_000_000
    )
    with pytest.raises(ToolError, match="no Company with this ticker has been ingested"):
        await lookup(ticker="BRK.B", metric="revenue")


def test_the_database_ingestion_prepares_can_rank_vectors(ingest, empty_database):
    assert ingest("AAPL") == 0

    with db.connect(empty_database) as conn:
        nearest = conn.execute(
            "SELECT label FROM (VALUES ('near', '[1,0]'::vector), ('far', '[0,1]'::vector)) AS"
            " v(label, embedding) ORDER BY embedding <=> '[1,0.1]'::vector LIMIT 1"
        ).fetchone()

    assert nearest == ("near",)
