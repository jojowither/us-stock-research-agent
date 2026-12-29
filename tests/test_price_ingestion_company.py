"""Seam: one Company's price Ingestion, as an Airflow task runs it. Its failure says
whether waiting could help: a passing one is retried, a lasting one is not."""

from datetime import date
from decimal import Decimal

import httpx
import psycopg
import pytest
from conftest import AAPL_PRICES, about_companies, tiingo_day
from fastmcp import Client
from test_price_ingestion import share_price

from stock_agent import db, price_ingestion
from stock_agent.db import DailyPrice
from stock_agent.mcp_server import mcp
from stock_agent.prices import GET_SHARE_PRICE_TOOL

pytestmark = pytest.mark.anyio


@pytest.fixture
def apple(ingest, tiingo_prices):
    """AAPL is a stored Company, and Tiingo has prices for it."""
    assert ingest("AAPL") == 0
    tiingo_prices["AAPL"] = [tiingo_day("2026-06-30", 205.25, 205.25)]


def test_a_company_is_ingested_and_the_summary_returned(apple, tiingo):
    summary = price_ingestion.ingest_company("AAPL", transport=tiingo)

    assert summary == "AAPL: stored the prices of 1 Trading Days"


def _unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("no route to host", request=request)


def _answering(status: int):
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status)

    respond.__name__ = f"answering_{status}"
    return respond


@pytest.mark.parametrize(
    ("respond", "reason"),
    [
        (_answering(429), "Tiingo answered 429 Too Many Requests"),
        (_answering(500), "Tiingo answered 500 Internal Server Error"),
        (_answering(503), "Tiingo answered 503 Service Unavailable"),
        (_unreachable, "could not reach Tiingo (no route to host)"),
    ],
    ids=lambda value: getattr(value, "__name__", "reason"),
)
async def test_a_failure_waiting_can_fix_is_passing_and_keeps_the_previous_prices(
    apple, tiingo, respond, reason
):
    price_ingestion.ingest_company("AAPL", transport=tiingo)

    with pytest.raises(price_ingestion.PriceIngestionFailure) as failure:
        price_ingestion.ingest_company("AAPL", transport=httpx.MockTransport(respond))

    assert str(failure.value) == f"AAPL: {reason}, so its previous prices were kept"
    assert failure.value.passing
    assert await share_price("AAPL", "2026-06-30") == "205.25"


def _not_json(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text="<html>maintenance</html>")


@pytest.mark.parametrize(
    ("respond", "reason"),
    [
        (_answering(401), "Tiingo answered 401 Unauthorized"),
        (_answering(403), "Tiingo answered 403 Forbidden"),
        (_answering(404), "Tiingo answered 404 Not Found"),
        (_not_json, "Tiingo answered with something other than JSON"),
    ],
    ids=lambda value: getattr(value, "__name__", "reason"),
)
async def test_a_failure_waiting_cannot_fix_is_lasting_and_keeps_the_previous_prices(
    apple, tiingo, respond, reason
):
    price_ingestion.ingest_company("AAPL", transport=tiingo)

    with pytest.raises(price_ingestion.PriceIngestionFailure) as failure:
        price_ingestion.ingest_company("AAPL", transport=httpx.MockTransport(respond))

    assert str(failure.value) == f"AAPL: {reason}, so its previous prices were kept"
    assert not failure.value.passing
    assert await share_price("AAPL", "2026-06-30") == "205.25"


@pytest.mark.parametrize(
    ("ticker", "message"),
    [
        ("MSFT", "MSFT: not ingested yet; run `uv run stock-ingest MSFT` first"),
        ("not a ticker", "not a ticker: not a ticker"),
    ],
)
def test_a_ticker_with_no_stored_company_is_lasting_and_never_asks_tiingo(
    apple, tiingo, ticker, message
):
    with pytest.raises(price_ingestion.PriceIngestionFailure) as failure:
        price_ingestion.ingest_company(ticker, transport=tiingo)

    assert str(failure.value) == message
    assert not failure.value.passing
    assert tiingo.requests == []


def test_an_unreachable_database_is_passing(tiingo, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@localhost:1/stock")

    with pytest.raises(price_ingestion.PriceIngestionFailure) as failure:
        price_ingestion.ingest_company("AAPL", transport=tiingo)

    assert str(failure.value).startswith("AAPL: cannot connect to the database at localhost:1 (")
    assert "secret" not in str(failure.value)
    assert failure.value.passing


def test_a_missing_token_is_lasting_and_found_before_any_request(apple, tiingo, monkeypatch):
    monkeypatch.delenv("TIINGO_API_KEY")

    with pytest.raises(price_ingestion.PriceIngestionFailure) as failure:
        price_ingestion.ingest_company("AAPL", transport=tiingo)

    assert str(failure.value).startswith("AAPL: TIINGO_API_KEY is not set.")
    assert not failure.value.passing
    assert tiingo.requests == []


@pytest.mark.parametrize(
    ("error", "passing"),
    [
        (psycopg.OperationalError("server closed the connection unexpectedly"), True),
        (psycopg.errors.CheckViolation("new row violates check constraint"), False),
    ],
    ids=["connection-lost", "statement-refused"],
)
def test_a_database_error_while_storing_passes_only_if_the_connection_failed(
    apple, tiingo, monkeypatch, error, passing
):
    def fail(*args):
        raise error

    monkeypatch.setattr(db, "save_share_prices", fail)

    with pytest.raises(price_ingestion.PriceIngestionFailure) as failure:
        price_ingestion.ingest_company("AAPL", transport=tiingo)

    assert str(failure.value).startswith("AAPL: the database refused its prices (")
    assert failure.value.passing is passing


@pytest.fixture
def six_days(apple, tiingo_prices):
    tiingo_prices["AAPL"] = list(AAPL_PRICES)


def _without(days: list[dict], *lacking: str) -> list[dict]:
    return [day for day in days if day["date"][:10] not in lacking]


@pytest.mark.parametrize(
    ("lacking", "what"),
    [
        (["2026-06-30"], "1 of the 6 stored Trading Days, 2026-06-30"),
        (
            ["2026-06-26", "2026-06-29", "2026-06-30", "2026-07-01"],
            "4 of the 6 stored Trading Days, 2026-06-26 to 2026-07-01",
        ),
    ],
    ids=["a gap", "a shorter history"],
)
async def test_a_history_that_lost_stored_days_is_refused_and_not_tried_again(
    six_days, tiingo, tiingo_prices, lacking, what
):
    price_ingestion.ingest_company("AAPL", transport=tiingo)
    tiingo_prices["AAPL"] = [
        *_without(tiingo_prices["AAPL"], *lacking),
        tiingo_day("2026-07-07", 300.0, 300.0),
    ]

    with pytest.raises(price_ingestion.PriceIngestionFailure) as failure:
        price_ingestion.ingest_company("AAPL", transport=tiingo)

    assert str(failure.value) == (
        f"AAPL: Tiingo's new history lacks {what} (to store it anyway, run `uv run "
        "stock-ingest-prices AAPL --accept-lost-days`), so its previous prices were kept"
    )
    assert not failure.value.passing
    assert await share_price("AAPL", "2026-07-07") == "208.0"
    assert await share_price("AAPL", "2026-06-30") == "205.125"


async def test_a_person_can_accept_the_lost_days(six_days, tiingo, tiingo_prices, capsys):
    price_ingestion.ingest_company("AAPL", transport=tiingo)
    tiingo_prices["AAPL"] = _without(tiingo_prices["AAPL"], "2026-06-30")
    capsys.readouterr()

    assert price_ingestion.main(["AAPL", "--accept-lost-days"], transport=tiingo) == 0

    assert about_companies(capsys.readouterr().out) == ["AAPL: stored the prices of 5 Trading Days"]
    assert await share_price("AAPL", "2026-06-30") == "203.75"


def test_lost_days_are_never_accepted_for_every_company_at_once(apple, tiingo):
    with pytest.raises(SystemExit) as stopped:
        price_ingestion.main(["--accept-lost-days"], transport=tiingo)

    assert stopped.value.code == 2
    assert tiingo.requests == []


async def test_a_gap_and_a_jump_are_stored_with_a_warning_each(
    six_days, tiingo, tiingo_prices, capsys
):
    days = _without(tiingo_prices["AAPL"], "2026-07-01")
    days[2] = tiingo_day("2026-06-30", 205.125, 2038.75)
    tiingo_prices["AAPL"] = days
    warnings = [
        "AAPL: warning: check the adjusted close of 2026-06-30: it jumps where the close does "
        "not, jumps back the next day, or was not restated for a split; returns that need it are "
        "not shown",
        "AAPL: warning: Tiingo has no price for 2026-07-01",
    ]

    stored = price_ingestion.ingest_company("AAPL", transport=tiingo)

    # The task's log shows them, and the task succeeds.
    assert stored.splitlines() == ["AAPL: stored the prices of 5 Trading Days", *warnings]
    capsys.readouterr()

    assert price_ingestion.main(["AAPL"], transport=tiingo) == 0

    captured = capsys.readouterr()
    assert about_companies(captured.out) == ["AAPL: stored the prices of 5 Trading Days"]
    assert captured.err.splitlines() == [f"stock-ingest-prices: {line}" for line in warnings]


def test_errors_from_before_2026_give_no_warning(apple, tiingo, tiingo_prices):
    tiingo_prices["AAPL"] = [
        tiingo_day("2000-03-01", 10.0, 10.0),
        tiingo_day("2000-03-02", 10.0, 100.0),
        # Weeks are missing here.
        tiingo_day("2000-04-28", 10.0, 10.0),
    ]

    stored = price_ingestion.ingest_company("AAPL", transport=tiingo)

    assert stored == "AAPL: stored the prices of 3 Trading Days"


def test_many_missing_days_are_counted(apple, tiingo, tiingo_prices):
    tiingo_prices["AAPL"] = [
        tiingo_day("2026-06-30", 10.0, 10.0),
        tiingo_day("2026-07-10", 10.0, 10.0),
    ]

    stored = price_ingestion.ingest_company("AAPL", transport=tiingo)

    # 3 July was the holiday.
    assert stored.splitlines()[1:] == [
        "AAPL: warning: Tiingo has no price for 6 Trading Days from 2026-07-01 to 2026-07-09"
    ]


def test_a_swing_of_both_closes_is_one_warning_and_a_doubted_day_not_two(
    apple, tiingo, tiingo_prices
):
    def stored(close: float) -> list[str]:
        tiingo_prices["AAPL"] = [
            tiingo_day("2026-06-30", 100.0, 100.0),
            tiingo_day("2026-07-01", close, close),
            tiingo_day("2026-07-02", 101.0, 101.0),
        ]
        return price_ingestion.ingest_company("AAPL", transport=tiingo).splitlines()[1:]

    assert stored(70.0) == [
        "AAPL: warning: check the closes of 2026-07-01: they moved by a quarter or more and back "
        "the next day, which a real share can do; nothing is left out"
    ]
    [doubted] = stored(1000.0)
    assert "check the adjusted close of 2026-07-01" in doubted


def test_a_split_not_restated_is_doubted_when_named_and_only_a_warning_when_not(
    apple, tiingo, tiingo_prices
):
    def stored(factor: float) -> list[str]:
        tiingo_prices["AAPL"] = [
            tiingo_day("2026-06-30", 100.0, 100.0),
            tiingo_day("2026-07-01", 10.0, 10.0) | {"splitFactor": factor},
            tiingo_day("2026-07-02", 10.5, 10.5),
        ]
        return price_ingestion.ingest_company("AAPL", transport=tiingo).splitlines()[1:]

    [named] = stored(10.0)
    assert named.startswith("AAPL: warning: check the adjusted close of 2026-07-01")
    assert stored(1.0) == [
        "AAPL: warning: check the closes of 2026-07-01: both moved by more than a factor of 2, as "
        "in a split that the source names nowhere or in a real crash; nothing is left out"
    ]


def test_an_odd_split_factor_costs_nothing(apple, tiingo, tiingo_prices):
    tiingo_prices["AAPL"] = [tiingo_day("2026-06-30", 10.0, 10.0) | {"splitFactor": "n/a"}]

    assert price_ingestion.ingest_company("AAPL", transport=tiingo).endswith("1 Trading Days")


CHRISTMAS_EVE = tiingo_day("2026-12-24", 11.0, 11.0)
# As Tiingo sent it for half of the Companies.
CHRISTMAS = tiingo_day("2026-12-25", 11.0, 11.0) | {"volume": 0}


def stored_rows(database: str) -> list[date]:
    """Every row there is, whatever the readers make of it."""
    with psycopg.connect(database) as conn:
        rows = conn.execute("SELECT trading_day FROM share_prices ORDER BY 1").fetchall()
    return [day for (day,) in rows]


def test_a_row_for_a_day_the_market_was_closed_is_not_stored(
    apple, empty_database, tiingo, tiingo_prices
):
    tiingo_prices["AAPL"] = [
        CHRISTMAS_EVE,
        CHRISTMAS,
        tiingo_day("2026-12-26", 11.0, 11.0),  # a Saturday
    ]

    stored = price_ingestion.ingest_company("AAPL", transport=tiingo)

    assert stored == "AAPL: stored the prices of 1 Trading Days"
    assert stored_rows(empty_database) == [date(2026, 12, 24)]


def test_only_rows_of_closed_days_are_no_prices(apple, tiingo, tiingo_prices):
    tiingo_prices["AAPL"] = [CHRISTMAS]

    with pytest.raises(price_ingestion.PriceIngestionFailure, match="Tiingo has no prices for it"):
        price_ingestion.ingest_company("AAPL", transport=tiingo)


@pytest.fixture
def christmas_stored(apple, empty_database):
    """The closed day is in the table, as an earlier version left it."""
    with psycopg.connect(empty_database) as conn:
        [cik] = conn.execute("SELECT cik FROM companies").fetchone() or [None]
        assert cik is not None
        eleven = Decimal("11.0")
        prices = [
            DailyPrice(date(2026, 12, 24), eleven, eleven, eleven, 1000),
            DailyPrice(date(2026, 12, 25), eleven, eleven, eleven, 0),
        ]
        db.save_share_prices(conn, cik, prices)


@pytest.mark.parametrize("still_sent", [True, False])
def test_the_next_ingestion_removes_a_closed_day_and_misses_nothing(
    christmas_stored, empty_database, tiingo, tiingo_prices, still_sent
):
    tiingo_prices["AAPL"] = [
        CHRISTMAS_EVE,
        *([CHRISTMAS] if still_sent else []),
        tiingo_day("2026-12-28", 12.0, 12.0),
    ]

    stored = price_ingestion.ingest_company("AAPL", transport=tiingo)

    assert stored == "AAPL: stored the prices of 2 Trading Days"
    assert stored_rows(empty_database) == [date(2026, 12, 24), date(2026, 12, 28)]


async def test_a_closed_day_stored_before_is_never_read(christmas_stored, empty_database):
    async with Client(mcp) as client:
        latest = await client.call_tool(GET_SHARE_PRICE_TOOL, {"ticker": "AAPL"})
    assert latest.structured_content is not None
    assert latest.structured_content["trading_day"] == "2026-12-24"
    with psycopg.connect(empty_database) as conn:
        assert db.stored_trading_days(conn, "AAPL") == (date(2026, 12, 24), date(2026, 12, 24))
        [history] = db.newest_trading_days(conn)
    assert history.newest == date(2026, 12, 24)


@pytest.mark.parametrize(
    ("close", "volume", "is_refused"),
    [
        pytest.param(11.0, 0, False, id="nothing was traded"),
        pytest.param(11.0, 5, True, id="traded at the same close"),
        pytest.param(11.5, 0, True, id="another close"),
    ],
)
def test_a_row_without_any_trade_can_be_taken_back(
    apple, tiingo, tiingo_prices, close, volume, is_refused
):
    """As after a closure nobody planned, which the calendar does not have."""
    idle = tiingo_day("2026-12-23", close, close) | {"volume": volume}
    others = [tiingo_day("2026-12-22", 11.0, 11.0), CHRISTMAS_EVE]
    tiingo_prices["AAPL"] = [others[0], idle, others[1]]
    price_ingestion.ingest_company("AAPL", transport=tiingo)
    tiingo_prices["AAPL"] = others

    if is_refused:
        with pytest.raises(price_ingestion.PriceIngestionFailure, match="lacks 1 of the 3"):
            price_ingestion.ingest_company("AAPL", transport=tiingo)
    else:
        stored = price_ingestion.ingest_company("AAPL", transport=tiingo)
        assert stored.splitlines()[0] == "AAPL: stored the prices of 2 Trading Days"


def test_an_old_day_without_any_trade_must_not_be_lost(apple, tiingo, tiingo_prices):
    """No warning names a missing day of before the calendar, so the history is refused."""
    days = [tiingo_day(f"2025-12-{day}", 11.0, 11.0) for day in (22, 23, 24)]
    tiingo_prices["AAPL"] = [days[0], days[1] | {"volume": 0}, days[2]]
    price_ingestion.ingest_company("AAPL", transport=tiingo)
    tiingo_prices["AAPL"] = [days[0], days[2]]

    with pytest.raises(price_ingestion.PriceIngestionFailure, match="lacks 1 of the 3"):
        price_ingestion.ingest_company("AAPL", transport=tiingo)
