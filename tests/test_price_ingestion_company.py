"""Seam: one Company's price Ingestion, as an Airflow task runs it. Its failure says
whether waiting could help: a passing one is retried, a lasting one is not."""

import httpx
import psycopg
import pytest
from conftest import AAPL_PRICES, tiingo_day
from test_price_ingestion import share_price

from stock_agent import db, price_ingestion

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

    assert capsys.readouterr().out == "AAPL: stored the prices of 5 Trading Days\n"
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
    assert captured.out == "AAPL: stored the prices of 5 Trading Days\n"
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
