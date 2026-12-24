"""Seam: stock-ingest-prices against a fake Tiingo, in every case a scheduled run meets."""

import httpx
import pytest
from conftest import AAPL_PRICES, TEST_TIINGO_TOKEN, tiingo_day
from fastmcp import Client
from fastmcp.exceptions import ToolError

from stock_agent import db, price_ingestion
from stock_agent.mcp_server import mcp
from stock_agent.prices import GET_SHARE_PRICE_TOOL

pytestmark = pytest.mark.anyio

WMT_PRICES = [tiingo_day("2026-06-30", 95.5, 94.25)]


async def share_price(ticker: str, date: str) -> str:
    async with Client(mcp) as client:
        result = await client.call_tool(GET_SHARE_PRICE_TOOL, {"ticker": ticker, "date": date})
    assert result.structured_content is not None
    return result.structured_content["share_price"]


@pytest.fixture
def apple_and_walmart(ingest, tiingo_prices):
    """AAPL and WMT are stored Companies, and Tiingo has prices for both."""
    assert ingest("AAPL", "WMT") == 0
    tiingo_prices["WMT"] = list(WMT_PRICES)


async def test_with_no_tickers_every_stored_company_is_ingested(
    apple_and_walmart, ingest_prices, capsys
):
    capsys.readouterr()

    assert ingest_prices() == 0

    assert capsys.readouterr().out.splitlines() == [
        "AAPL: stored the prices of 6 Trading Days",
        "WMT: stored the prices of 1 Trading Days",
    ]
    assert await share_price("WMT", "2026-06-30") == "95.5"


def _limited_to(tiingo: httpx.MockTransport, requests: int) -> httpx.MockTransport:
    """Tiingo with `requests` left in the hour; after them it answers 429."""
    left = iter(range(requests))

    def respond(request: httpx.Request) -> httpx.Response:
        if next(left, None) is None:
            return httpx.Response(429)
        return tiingo.handle_request(request)

    return httpx.MockTransport(respond)


async def test_at_the_hourly_limit_the_run_stops_and_the_next_one_starts_with_the_rest(
    ingest, tiingo, tiingo_prices, capsys
):
    assert ingest("AAPL", "JPM", "WMT") == 0
    for ticker in ("AAPL", "JPM", "WMT"):
        tiingo_prices[ticker] = list(WMT_PRICES)
    capsys.readouterr()

    assert price_ingestion.main([], transport=_limited_to(tiingo, 1)) == 1

    captured = capsys.readouterr()
    assert captured.out == "AAPL: stored the prices of 1 Trading Days\n"
    assert captured.err == (
        "stock-ingest-prices: Tiingo's hourly limit is reached with 2 Companies left; run "
        "`uv run stock-ingest-prices` again in an hour\n"
    )

    assert price_ingestion.main([], transport=_limited_to(tiingo, 2)) == 1

    assert capsys.readouterr().out.splitlines() == [
        "JPM: stored the prices of 1 Trading Days",
        "WMT: stored the prices of 1 Trading Days",
    ]


async def test_the_companies_whose_prices_are_oldest_go_first(
    ingest, ingest_prices, tiingo_prices, capsys
):
    assert ingest("AAPL", "JPM", "WMT") == 0
    tiingo_prices["AAPL"] = [tiingo_day("2026-07-02", 10.0, 10.0)]
    tiingo_prices["WMT"] = [tiingo_day("2026-07-01", 10.0, 10.0)]
    assert ingest_prices("AAPL", "WMT") == 0
    tiingo_prices["JPM"] = list(WMT_PRICES)
    capsys.readouterr()

    assert ingest_prices() == 0

    lines = capsys.readouterr().out.splitlines()
    assert [line.split(":")[0] for line in lines] == ["JPM", "WMT", "AAPL"]


TICKERS = ("AAPL", "BRK.B", "JPM", "WMT")


@pytest.fixture
def four_companies(ingest, tiingo_prices, capsys):
    """Four stored Companies. `close(day, *tickers)` adds a Trading Day to Tiingo's prices, for
    all of them or only for those given."""
    assert ingest(*TICKERS) == 0
    capsys.readouterr()
    tiingo_prices.clear()

    def close(day: str, *tickers: str) -> None:
        for ticker in tickers or TICKERS:
            history = tiingo_prices.setdefault(ticker.replace(".", "-"), [])
            history.append(tiingo_day(day, 10.0, 10.0))

    return close


def _fetched(tiingo) -> list[str]:
    """The tickers requested since the last call."""
    tickers = [request.url.path.split("/")[3] for request in tiingo.requests]
    tiingo.requests.clear()
    return tickers


async def test_companies_already_up_to_date_are_not_fetched_again(
    four_companies, ingest_prices, tiingo, capsys
):
    four_companies("2026-07-02")
    assert ingest_prices() == 0
    assert len(_fetched(tiingo)) == 4
    capsys.readouterr()

    # No newer Trading Day exists, as on a weekend: three Companies are asked to be sure.
    assert ingest_prices() == 0
    assert _fetched(tiingo) == ["AAPL", "BRK-B", "JPM"]
    assert capsys.readouterr().out.splitlines()[-1] == (
        "1 Companies already had the prices up to 2026-07-02"
    )

    four_companies("2026-07-06")
    assert ingest_prices() == 0
    assert _fetched(tiingo) == ["AAPL", "BRK-B", "JPM", "WMT"]


async def test_after_the_hourly_limit_the_next_run_fetches_only_the_rest_and_succeeds(
    four_companies, tiingo, capsys
):
    four_companies("2026-07-02")
    assert price_ingestion.main([], transport=_limited_to(tiingo, 1)) == 1
    assert _fetched(tiingo) == ["AAPL"]
    capsys.readouterr()

    assert price_ingestion.main([], transport=_limited_to(tiingo, 3)) == 0

    assert _fetched(tiingo) == ["BRK-B", "JPM", "WMT"]
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.splitlines()[-1] == "1 Companies already had the prices up to 2026-07-02"


async def test_a_company_that_stopped_trading_does_not_keep_the_others_from_new_prices(
    four_companies, ingest_prices, tiingo
):
    four_companies("2026-07-02")
    assert ingest_prices() == 0
    _fetched(tiingo)

    # AAPL, the first one asked, has its last prices on the day all others are at too.
    others = TICKERS[1:]
    for day in ("2026-07-06", "2026-07-07"):
        four_companies(day, *others)
        assert ingest_prices() == 0
        assert sorted(_fetched(tiingo)) == ["AAPL", "BRK-B", "JPM", "WMT"]


async def test_given_tickers_are_fetched_even_when_up_to_date(
    four_companies, ingest_prices, tiingo
):
    four_companies("2026-07-02")
    assert ingest_prices() == 0
    _fetched(tiingo)

    assert ingest_prices(*TICKERS) == 0

    assert len(_fetched(tiingo)) == 4


async def test_at_the_hourly_limit_given_tickers_are_named_for_the_next_run(
    apple_and_walmart, tiingo, capsys
):
    capsys.readouterr()

    assert price_ingestion.main(["WMT", "AAPL"], transport=_limited_to(tiingo, 1)) == 1

    assert capsys.readouterr().err == (
        "stock-ingest-prices: Tiingo's hourly limit is reached with 1 Companies left; run "
        "`uv run stock-ingest-prices AAPL` again in an hour\n"
    )


async def test_a_rerun_replaces_the_companys_prices(ingest, ingest_prices, tiingo_prices):
    assert ingest("AAPL") == 0
    assert ingest_prices("AAPL") == 0
    # A correction changes one close, and Tiingo no longer returns 2026-06-26.
    tiingo_prices["AAPL"] = [
        tiingo_day("2026-06-29", 203.75, 202.5),
        tiingo_day("2026-06-30", 205.5, 204.25),
    ]

    assert ingest_prices("AAPL") == 0

    assert await share_price("AAPL", "2026-06-30") == "205.5"
    with pytest.raises(ToolError):
        await share_price("AAPL", "2026-06-26")


def _not_found(request: httpx.Request) -> httpx.Response:
    return httpx.Response(404, json={"detail": "Error: Ticker 'AAPL' not found"})


def _server_error(request: httpx.Request) -> httpx.Response:
    return httpx.Response(500, text="Internal Server Error")


def _not_json(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text="<html>Busy</html>")


def _unexpected_shape(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=[{"date": "2026-06-30T00:00:00.000Z", "close": "n/a"}])


def _no_prices(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=[])


def _a_trading_day_twice(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=[AAPL_PRICES[2], AAPL_PRICES[2]])


def _unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("no route to host", request=request)


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (_not_found, "Tiingo answered 404 Not Found"),
        (_server_error, "Tiingo answered 500 Internal Server Error"),
        (_not_json, "Tiingo answered with something other than JSON"),
        (_unexpected_shape, "Tiingo sent a Trading Day Ingestion cannot read"),
        (_no_prices, "Tiingo has no prices for it"),
        (
            _a_trading_day_twice,
            "the database refused its prices (duplicate key value violates unique "
            'constraint "share_prices_pkey")',
        ),
        (_unreachable, "could not reach Tiingo (no route to host)"),
    ],
    ids=lambda value: getattr(value, "__name__", "reason"),
)
async def test_a_company_tiingo_cannot_serve_keeps_its_previous_prices_and_fails_alone(
    apple_and_walmart, ingest_prices, tiingo, capsys, answer, reason
):
    assert ingest_prices("AAPL") == 0
    capsys.readouterr()

    def respond(request: httpx.Request) -> httpx.Response:
        if "/AAPL/" in request.url.path:
            return answer(request)
        return tiingo.handle_request(request)

    exit_code = price_ingestion.main(["AAPL", "WMT"], transport=httpx.MockTransport(respond))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == (
        f"stock-ingest-prices: AAPL: {reason}, so its previous prices were kept\n"
    )
    assert captured.out == "WMT: stored the prices of 1 Trading Days\n"
    assert await share_price("AAPL", "2026-06-30") == "205.125"


async def test_a_ticker_never_ingested_fails_alone_with_a_hint(
    apple_and_walmart, ingest_prices, capsys
):
    capsys.readouterr()

    assert ingest_prices("MSFT", "WMT") == 1

    captured = capsys.readouterr()
    assert captured.err == (
        "stock-ingest-prices: MSFT: not ingested yet; run `uv run stock-ingest MSFT` first\n"
    )
    assert captured.out == "WMT: stored the prices of 1 Trading Days\n"


async def test_with_no_company_stored_the_hint_is_to_ingest_first(
    empty_database, ingest_prices, tiingo, capsys
):
    assert ingest_prices() == 1

    assert capsys.readouterr().err == (
        "stock-ingest-prices: no Companies are stored yet; ingest them with "
        "`uv run stock-ingest` first\n"
    )
    assert tiingo.requests == []


async def test_a_share_class_ticker_is_requested_as_tiingo_writes_it(
    ingest, ingest_prices, tiingo, tiingo_prices
):
    assert ingest("BRK.B") == 0
    tiingo_prices["BRK-B"] = [tiingo_day("2026-06-30", 480.0, 480.0)]

    assert ingest_prices("BRK.B") == 0

    assert [r.url.path for r in tiingo.requests] == ["/tiingo/daily/BRK-B/prices"]
    assert await share_price("BRK.B", "2026-06-30") == "480.0"


async def test_the_token_is_sent_only_in_the_authorization_header(
    apple_and_walmart, ingest_prices, tiingo, capsys
):
    assert ingest_prices("AAPL") == 0

    [request] = tiingo.requests
    assert request.headers["Authorization"] == f"Token {TEST_TIINGO_TOKEN}"
    assert TEST_TIINGO_TOKEN not in str(request.url)
    captured = capsys.readouterr()
    assert TEST_TIINGO_TOKEN not in captured.out + captured.err


async def test_a_rejected_token_fails_without_echoing_it(
    apple_and_walmart, ingest_prices, monkeypatch, capsys
):
    monkeypatch.setenv("TIINGO_API_KEY", "wrong-token")
    capsys.readouterr()

    assert ingest_prices("AAPL") == 1

    err = capsys.readouterr().err
    assert err == (
        "stock-ingest-prices: AAPL: Tiingo answered 401 Unauthorized, so its previous "
        "prices were kept\n"
    )


async def test_a_missing_token_is_a_setup_problem_found_before_any_request(
    apple_and_walmart, tiingo, monkeypatch, capsys
):
    monkeypatch.delenv("TIINGO_API_KEY")
    capsys.readouterr()

    assert price_ingestion.main(["AAPL"], transport=tiingo) == 2

    assert capsys.readouterr().err.startswith("stock-ingest-prices: TIINGO_API_KEY is not set.")
    assert tiingo.requests == []


async def test_an_unreachable_database_is_a_setup_problem(tiingo, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@localhost:1/stock")

    assert price_ingestion.main(["AAPL"], transport=tiingo) == 2

    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("stock-ingest-prices: cannot connect to the database at localhost:1 (")
    assert "secret" not in line
    assert tiingo.requests == []


def test_a_database_refusing_the_schema_is_a_setup_problem(
    empty_database, ingest_prices, tiingo, capsys
):
    with db.connect(empty_database) as conn:
        conn.execute("CREATE VIEW companies AS SELECT 1::bigint AS cik")
    try:
        assert ingest_prices("AAPL") == 2
    finally:
        with db.connect(empty_database) as conn:
            conn.execute("DROP VIEW companies")

    assert capsys.readouterr().err == (
        'stock-ingest-prices: the database refused the schema (referenced relation "companies" '
        "is not a table)\n"
    )
    assert tiingo.requests == []


@pytest.fixture
def unreadable_companies(empty_database):
    """A companies table from before its name column: the schema keeps it, reads fail."""
    with db.connect(empty_database) as conn:
        conn.execute("CREATE TABLE companies (cik bigint PRIMARY KEY, ticker text)")
        conn.execute("INSERT INTO companies VALUES (320193, 'AAPL')")


def test_stored_companies_that_cannot_be_listed_are_a_setup_problem(
    empty_database, ingest_prices, tiingo, capsys
):
    # Kept by the schema, as any existing table is.
    with db.connect(empty_database) as conn:
        conn.execute("CREATE TABLE companies (cik bigint PRIMARY KEY, name text)")

    assert ingest_prices() == 2

    assert capsys.readouterr().err == (
        "stock-ingest-prices: the database could not list the stored Companies "
        '(column "ticker" does not exist)\n'
    )
    assert tiingo.requests == []


def test_a_company_that_cannot_be_looked_up_fails_without_a_traceback(
    unreadable_companies, ingest_prices, tiingo, capsys
):
    assert ingest_prices("AAPL", "MSFT") == 1

    assert capsys.readouterr().err.splitlines() == [
        'stock-ingest-prices: AAPL: the database could not look it up (column "name" does '
        "not exist), so its previous prices were kept",
        'stock-ingest-prices: MSFT: the database could not look it up (column "name" does '
        "not exist), so its previous prices were kept",
    ]
    assert tiingo.requests == []


async def test_a_malformed_ticker_is_reported_as_such(apple_and_walmart, ingest_prices, capsys):
    capsys.readouterr()

    assert ingest_prices("NOT A TICKER") == 1

    assert capsys.readouterr().err == "stock-ingest-prices: NOT A TICKER: not a ticker\n"
