"""Seam: stock-ingest-task, the command an Airflow task runs in the package's own
environment. Its exit code tells Airflow whether to retry: 75 (EX_TEMPFAIL) for a passing
failure, 1 for a lasting one."""

import os
import threading

import httpx
import psycopg
import pytest
from conftest import ingest_settings, tiingo_day

from earnings_signals import store
from stock_agent import db, ingest_task


@pytest.fixture
def apple(ingest, tiingo_prices):
    """AAPL is a stored Company, and Tiingo has prices for it."""
    assert ingest("AAPL") == 0
    tiingo_prices["AAPL"] = [tiingo_day("2026-06-30", 205.25, 205.25)]


def _answering(status: int) -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(status))


def test_a_companys_prices_are_ingested_and_reported(apple, tiingo, capsys):
    assert ingest_task.main(["prices", "AAPL"], transport=tiingo) == 0

    assert capsys.readouterr().out == "AAPL: stored the prices of 1 Trading Days\n"


def test_a_passing_price_failure_exits_75(apple, tiingo, capsys):
    assert ingest_task.main(["prices", "AAPL"], transport=_answering(503)) == 75

    assert capsys.readouterr().err == (
        "stock-ingest-task: AAPL: Tiingo answered 503 Service Unavailable, so its previous "
        "prices were kept\n"
    )


def test_a_lasting_price_failure_exits_1(apple, tiingo, capsys):
    assert ingest_task.main(["prices", "MSFT"], transport=tiingo) == 1

    assert capsys.readouterr().err == (
        "stock-ingest-task: MSFT: not ingested yet; run `uv run stock-ingest MSFT` first\n"
    )


def test_a_companys_sec_data_is_ingested_and_reported(empty_database, sec, embedding_model, capsys):
    exit_code = ingest_task.main(
        ["sec", "AAPL"],
        transport=sec,
        request_gap=0,
        ingest_settings=ingest_settings(),
        embedding_model=embedding_model,
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert out.startswith("AAPL: stored 36 Financial Facts, skipped 0 Financial Metrics\n")


@pytest.mark.parametrize(("status", "exit_code"), [(503, 75), (404, 1)])
def test_an_sec_failure_exits_by_whether_waiting_can_fix_it(
    empty_database, sec, embedding_model, capsys, status, exit_code
):
    assert (
        ingest_task.main(
            ["sec", "AAPL"],
            transport=_answering(status),
            request_gap=0,
            ingest_settings=ingest_settings(),
            embedding_model=embedding_model,
        )
        == exit_code
    )

    assert capsys.readouterr().err.startswith("stock-ingest-task: AAPL: the SEC answered ")


def test_stored_companies_are_listed_one_per_line(ingest, empty_database, capsys):
    assert ingest("WMT", "AAPL") == 0
    capsys.readouterr()

    assert ingest_task.main(["stored-companies"]) == 0

    assert capsys.readouterr().out == "AAPL\nWMT\n"


def test_listing_from_an_unreachable_database_exits_75(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@localhost:1/stock")

    assert ingest_task.main(["stored-companies"]) == 75

    err = capsys.readouterr().err
    assert err.startswith("stock-ingest-task: cannot connect to the database at localhost:1 (")
    assert "secret" not in err


def test_the_default_companies_are_listed_one_per_line(capsys):
    assert ingest_task.main(["default-companies"]) == 0

    assert capsys.readouterr().out.split() == [
        "AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "WMT", "JPM", "BRK.B"
    ]  # fmt: skip


def test_a_setup_failure_exits_2(apple, tiingo, monkeypatch, capsys):
    monkeypatch.delenv("TIINGO_API_KEY")

    assert ingest_task.main(["prices", "AAPL"], transport=tiingo) == 2

    assert capsys.readouterr().err.startswith("stock-ingest-task: AAPL: TIINGO_API_KEY is not set.")


def test_listing_with_no_database_url_exits_2(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "")

    assert ingest_task.main(["stored-companies"]) == 2

    assert capsys.readouterr().err.startswith("stock-ingest-task: DATABASE_URL")


@pytest.mark.parametrize(
    ("error", "exit_code"),
    [
        (psycopg.OperationalError("server closed the connection unexpectedly"), 75),
        (psycopg.errors.InsufficientPrivilege("permission denied for table companies"), 2),
    ],
    ids=["connection-lost", "refused"],
)
def test_a_listing_the_database_cannot_answer_exits_by_whether_waiting_can_fix_it(
    empty_database, monkeypatch, capsys, error, exit_code
):
    def fail(conn):
        raise error

    monkeypatch.setattr(db, "stored_companies", fail)

    assert ingest_task.main(["stored-companies"]) == exit_code

    assert capsys.readouterr().err == (
        f"stock-ingest-task: the database could not list the stored Companies ({error})\n"
    )


@pytest.fixture
def announced(earnings_database, announcement, monkeypatch):
    """NVDA has one stored announcement, so its transcript and EPS results are missing."""
    monkeypatch.setenv("ALPHA_VANTAGE_KEY", "test-key")
    with psycopg.connect(earnings_database) as conn:
        store.save_announcement(conn, 1, announcement)


def _alpha_vantage(request: httpx.Request) -> httpx.Response:
    turn = {"speaker": "Pat Example", "title": "CEO", "content": "Hello.", "sentiment": "0"}
    reported = {
        "fiscalDateEnding": "2026-10-31",
        "reportedDate": "2026-11-17",
        "reportedEPS": "1.10",
        "estimatedEPS": "1.00",
    }
    return httpx.Response(
        200,
        json={
            "symbol": "NVDA",
            "quarter": "2027Q3",
            "transcript": [turn],
            "quarterlyEarnings": [reported],
        },
    )


def test_a_retry_of_the_calls_step_asks_only_for_what_failed(announced, capsys):
    asked: list[str] = []
    down = True

    def respond(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.params["function"])
        if down and asked[-1] == "EARNINGS":
            return httpx.Response(503)
        return _alpha_vantage(request)

    transport = httpx.MockTransport(respond)
    assert ingest_task.main(["calls"], transport=transport, calls_gap=0) == 75
    captured = capsys.readouterr()
    assert captured.out.startswith("stored 1 transcripts and the EPS results of 0 Companies; ")
    assert captured.err == (
        "stock-ingest-task: NVDA: EPS results: Alpha Vantage answered 503 Service Unavailable\n"
    )

    down = False
    assert ingest_task.main(["calls"], transport=transport, calls_gap=0) == 0

    assert asked == ["EARNINGS_CALL_TRANSCRIPT", "EARNINGS", "EARNINGS"]


@pytest.mark.parametrize(
    ("message", "exit_code"),
    [
        ("our standard API rate limit is 25 requests per day", 0),
        ("the parameter apikey is invalid or missing", 2),
        ("Invalid API call", 1),
        ("This is a premium endpoint", 1),
        ("Please request more sparingly (1 request per second)", 75),
    ],
)
def test_the_calls_step_exits_by_what_the_refusal_means(announced, message, exit_code):
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"Information": message})
    )

    assert ingest_task.main(["calls"], transport=transport, calls_gap=0) == exit_code


def test_the_calls_step_exits_75_when_the_source_is_down(announced):
    transport = httpx.MockTransport(lambda request: httpx.Response(503))

    assert ingest_task.main(["calls"], transport=transport, calls_gap=0) == 75


def test_the_calls_step_waits_for_another_process_that_fetches_transcripts(announced, capsys):
    """Both would otherwise plan, and pay for, the same requests."""
    transport = httpx.MockTransport(_alpha_vantage)
    codes: list[int] = []
    step = threading.Thread(
        target=lambda: codes.append(ingest_task.main(["calls"], transport=transport, calls_gap=0))
    )

    with db.only_one(os.environ["DATABASE_URL"], "transcripts", wait=True):
        step.start()
        step.join(timeout=1)
        assert step.is_alive()
    step.join(timeout=10)

    assert codes == [0]
