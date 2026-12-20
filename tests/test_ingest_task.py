"""Seam: stock-ingest-task, the command an Airflow task runs in the package's own
environment. Its exit code tells Airflow whether to retry: 75 (EX_TEMPFAIL) for a passing
failure, 1 for a lasting one."""

import httpx
import pytest
from conftest import ingest_settings, tiingo_day

from stock_agent import ingest_task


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
