"""Seam: the log of expectations as the API writes and serves it. Companies, dates, notes and
numbers are made up."""

import json
import socket
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
import uvicorn
from fastapi.testclient import TestClient
from pydantic import SecretStr
from pydantic_ai.models.function import FunctionModel
from signals_api_fixtures import must_not_be_called

from earnings_signals import store
from earnings_signals.calls import EpsResult, previous_quarter
from earnings_signals.expectation_log import find_expectations
from earnings_signals.expectations import NewExpectation
from stock_agent import api
from stock_agent.db import Company
from stock_agent.settings import Settings

PATH = "/signals/expectations"
PAGE = "http://localhost:8000"
ENTRY = {
    "ticker": "INTC",
    "fiscal_quarter": "2026Q4",
    "results": "above",
    "next_outlook": "worse",
    "confidence": "medium",
    "note": "Orders looked <b>strong</b>.",
}


def client(base_url: str = PAGE) -> TestClient:
    settings = Settings(google_api_key=SecretStr("test-key"))
    return TestClient(
        api.create_app(settings, FunctionModel(must_not_be_called)), base_url=base_url
    )


def post(changes: dict[str, Any] | None = None, **headers: str):
    return client().post(PATH, json=ENTRY | (changes or {}), headers=headers)


def logged() -> list[dict]:
    response = client().get(PATH)
    assert response.status_code == 200, response.text
    return response.json()["calls"]


def entries() -> list[dict]:
    return [entry for call in logged() for entry in call["entries"]]


@pytest.fixture
def coming(earnings_database, announcement):
    """Store a Company whose 2026Q4 is expected `days` from now, and the releases before it."""

    def run(days: int = 3, ticker: str = "INTC", cik: int = 2) -> None:
        expected = datetime.now(UTC) + timedelta(days=days)
        quarter = "2025Q4"
        with psycopg.connect(earnings_database) as conn:
            store.add_company(conn, Company(cik=cik, ticker=ticker, name=f"{ticker} (made up)"))
            for weeks in (52, 39, 26, 13):
                at = expected - timedelta(weeks=weeks)
                stored = {
                    "ticker": ticker,
                    "fiscal_quarter": quarter,
                    "announced_at": at,
                    "period_end": (at - timedelta(days=30)).date(),
                    "accession_number": f"{cik}-{quarter}",
                }
                store.save_announcement(conn, cik, announcement.model_copy(update=stored))
                year, number = int(quarter[:4]), int(quarter[-1])
                quarter = f"{year + 1}Q1" if number == 4 else f"{year}Q{number + 1}"
        assert previous_quarter(quarter) == "2026Q3"

    return run


def announce(database: str, announcement, at: datetime) -> None:
    stored = {
        "ticker": "INTC",
        "fiscal_quarter": "2026Q4",
        "announced_at": at,
        "period_end": (at - timedelta(days=30)).date(),
        "accession_number": "2-2026Q4",
    }
    with psycopg.connect(database) as conn:
        store.save_announcement(conn, 2, announcement.model_copy(update=stored))


def test_an_entry_is_stored_at_the_servers_time_and_served_as_it_was_written(coming):
    coming()
    before = datetime.now(UTC)

    response = post()

    assert response.status_code == 201, response.text
    [call] = logged()
    assert response.json() == call
    assert (call["ticker"], call["name"]) == ("INTC", "INTC (made up)")
    assert (call["fiscal_quarter"], call["group"], call["call"]) == ("2026Q4", "validation", None)
    [entry] = call["entries"]
    written_at = datetime.fromisoformat(entry.pop("written_at"))
    assert before <= written_at <= datetime.now(UTC)
    given = {name: ENTRY[name] for name in ("results", "next_outlook", "confidence", "note")}
    assert entry == given | {"standing": "counts"}


def test_a_changed_mind_adds_an_entry(coming):
    coming()
    post()

    post({"results": "below"})

    assert [(e["results"], e["standing"]) for e in entries()] == [
        ("below", "counts"),
        ("above", "replaced"),
    ]


def test_of_two_entries_at_the_same_moment_the_one_stored_later_counts(coming, earnings_database):
    coming()
    now = datetime.now(UTC)
    with psycopg.connect(earnings_database) as conn:
        for note in ("First.", "Second."):
            new = NewExpectation.model_validate(ENTRY | {"note": note})
            store.save_expectation(conn, 2, new, now)

    assert [(e["note"], e["standing"]) for e in entries()] == [
        ("Second.", "counts"),
        ("First.", "replaced"),
    ]


def test_a_release_found_days_later_makes_an_entry_late(coming, earnings_database, announcement):
    coming(days=-3)
    post()
    announce(earnings_database, announcement, datetime.now(UTC) - timedelta(days=2))

    [call] = logged()

    assert [e["standing"] for e in call["entries"]] == ["late"]
    # What came stands beside it all the same.
    assert (call["call"]["fiscal_quarter"], call["call"]["state"]) == ("2026Q4", "not_asked_yet")


@pytest.mark.parametrize(("days_ago", "standing"), [(1, "late"), (-2, "counts")])
def test_the_sources_report_day_decides_before_the_release_is_stored(
    coming, earnings_database, days_ago, standing
):
    coming()
    now = datetime.now(UTC)
    # The other rows are the quarters before, which say nothing about this one.
    results = [
        EpsResult(
            ticker="INTC",
            # A month's last day, some days off the Period End.
            period_end=(now + timedelta(days=9) - timedelta(days=30 + 91 * back)).date(),
            reported_on=(now - timedelta(days=days_ago + 91 * back)).date(),
            report_time=None,
            reported_eps=None,
            estimated_eps=None,
        )
        for back in range(3)
    ]
    with psycopg.connect(earnings_database) as conn:
        store.save_eps_results(conn, 2, results, now)

    assert [e["standing"] for e in post().json()["entries"]] == [standing]


def test_an_announced_call_takes_no_entry(coming, earnings_database, announcement):
    coming()
    announce(earnings_database, announcement, datetime.now(UTC) - timedelta(hours=1))

    response = post()

    assert response.status_code == 409
    assert "INTC has announced 2026Q4 already" in response.json()["detail"]
    assert entries() == []


@pytest.mark.parametrize(
    ("days", "changes"),
    [
        (15, {}),
        (-15, {}),
        (3, {"fiscal_quarter": "2027Q1"}),
        (3, {"ticker": "AMD"}),  # In a group, but never ingested.
        (3, {"ticker": "ZZZZ"}),
    ],
)
def test_only_a_coming_call_takes_an_entry(coming, days, changes):
    coming(days)

    assert post(changes).status_code == 409
    assert entries() == []


@pytest.mark.parametrize(
    "changes",
    [
        {"results": "maybe"},
        {"next_outlook": None},
        {"confidence": ""},
        {"note": "x" * 501},
        {"note": "a\x00b"},
        {"note": "\ud800"},
        {"fiscal_quarter": "2026Q5"},
        {"written_at": "2020-01-01T00:00:00Z"},
    ],
    ids=lambda changes: next(iter(changes)),
)
def test_an_entry_that_is_not_one_is_refused(coming, changes):
    coming()

    body = json.dumps(ENTRY | changes)
    response = client().post(PATH, content=body, headers={"Content-Type": "application/json"})

    assert response.status_code == 422, response.text
    assert "input" not in response.json()["detail"][0]
    assert entries() == []


def test_a_note_of_500_characters_fits_whatever_they_are(coming):
    coming()

    assert post({"note": "\N{CHART WITH UPWARDS TREND}" * 500}).status_code == 201
    assert len(entries()[0]["note"]) == 500


@pytest.mark.parametrize(
    "origin",
    ["https://example.com", "null", "http://localhost:3000", "http://localhost:8000.example.com"],
)
def test_another_website_cannot_write(coming, origin):
    coming()

    assert post(Origin=origin).status_code == 403
    assert entries() == []


@pytest.mark.parametrize("host", ["localhost:8000", "127.0.0.1:8000", "[::1]:8000", "localhost"])
def test_the_page_itself_can_write(coming, host):
    coming()

    assert post(Host=host, Origin=f"http://{host}").status_code == 201


@pytest.mark.parametrize("host", ["example.com", "localhost.example.com", "192.168.0.7:8000", ""])
def test_a_name_made_to_point_at_this_machine_can_neither_read_nor_write(coming, host):
    coming()
    post()

    assert client().get(PATH, headers={"Host": host}).status_code == 403
    assert post(Host=host, Origin=f"http://{host}").status_code == 403
    assert len(entries()) == 1


@pytest.mark.parametrize(
    "content_type",
    ["text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x", None],
)
def test_only_json_is_taken(coming, content_type):
    coming()
    headers = {} if content_type is None else {"Content-Type": content_type}

    response = client().post(PATH, content=json.dumps(ENTRY), headers=headers)

    assert response.status_code == 415
    assert entries() == []


def test_a_long_body_is_refused_unread(coming):
    coming()

    assert post({"note": "x" * 10_001}).status_code == 413
    chunks = client().post(
        PATH, content=iter([b"{}"]), headers={"Content-Type": "application/json"}
    )
    assert chunks.status_code == 411


@pytest.fixture
def served(coming):
    """The API behind a real server, whose address this gives."""
    coming()
    app = api.create_app(
        Settings(google_api_key=SecretStr("test-key")), FunctionModel(must_not_be_called)
    )
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    with socket.create_server(("127.0.0.1", 0)) as listener:
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]})
        thread.start()
        yield listener.getsockname()
        server.should_exit = True
        thread.join()


@pytest.mark.parametrize("named", ["", "Content-Length: 5\r\n"], ids=["alone", "with-a-length"])
def test_a_body_in_chunks_is_refused_before_it_is_sent(served, named):
    """Over a real connection: only the headers are sent, so an answer means that the body was not
    waited for."""
    head = (
        "POST /signals/expectations HTTP/1.1\r\nHost: localhost\r\n"
        f"Content-Type: application/json\r\n{named}Transfer-Encoding: chunked\r\n\r\n"
    )
    with socket.create_connection(served, timeout=5) as conn:
        conn.sendall(head.encode())
        assert conn.recv(1000).startswith(b"HTTP/1.1 411 ")
    assert entries() == []


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE earnings.expectations SET results = 'below'",
        "DELETE FROM earnings.expectations",
        "TRUNCATE earnings.expectations",
    ],
)
def test_the_database_refuses_to_change_or_delete_an_entry(coming, earnings_database, statement):
    coming()
    post()

    with (
        psycopg.connect(earnings_database) as conn,
        pytest.raises(psycopg.errors.RaiseException, match="never changed or deleted"),
    ):
        conn.execute(statement)

    assert len(entries()) == 1


def test_a_database_from_before_the_log_says_what_makes_it(coming, earnings_database):
    coming()
    with psycopg.connect(earnings_database) as conn:
        conn.execute("DROP TABLE earnings.expectations")

    assert logged() == []
    response = post()
    assert response.status_code == 503
    assert "run `uv run signals-update`" in response.json()["detail"]


def test_the_schema_protects_the_log_when_the_function_is_there_already(coming, earnings_database):
    """As in a database that has the logs of readings, but not this one yet."""
    with psycopg.connect(earnings_database) as conn:
        conn.execute("DROP TABLE earnings.expectations")
        store.apply_schema(conn)
        store.apply_schema(conn)
    test_the_database_refuses_to_change_or_delete_an_entry(
        coming, earnings_database, "DELETE FROM earnings.expectations"
    )


def test_a_database_without_the_tables_is_a_503(empty_database):
    assert client().get(PATH).status_code == 503


def test_calls_not_announced_come_first_then_the_newest(coming, earnings_database, announcement):
    coming()
    coming(ticker="AMD", cik=3)
    now = datetime.now(UTC)
    with psycopg.connect(earnings_database) as conn:
        for cik, ticker, quarter in (
            (2, "INTC", "2026Q2"),
            (2, "INTC", "2026Q3"),
            (3, "AMD", "2026Q4"),
        ):
            fields = ENTRY | {"ticker": ticker, "fiscal_quarter": quarter}
            store.save_expectation(conn, cik, NewExpectation.model_validate(fields), now)
        found = find_expectations(conn).calls

    assert [(c.ticker, c.fiscal_quarter) for c in found] == [
        ("AMD", "2026Q4"),
        ("INTC", "2026Q3"),
        ("INTC", "2026Q2"),
    ]
