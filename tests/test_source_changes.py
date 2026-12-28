"""Seam: which versions of a source count as a change. Every figure is made up."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime

import psycopg
import pytest

from earnings_signals import source_changes, store
from earnings_signals.source_changes import changes_to_list, find_changes
from earnings_signals.store import SourceVersion
from stock_agent.db import Company

type Value = dict[str, object] | None

ESTIMATE: Value = {"reported_eps": None, "estimated_eps": 1.0}
MOVED: Value = {"reported_eps": None, "estimated_eps": 1.1}
FIRST: Value = {"reported_eps": 1.2, "estimated_eps": 1.1}
SECOND: Value = {"reported_eps": 0.9, "estimated_eps": 1.1}


def changes(known: list[Value], later: list[Value]) -> list[tuple[object, object]]:
    versions = [
        SourceVersion(number, "2026-03-31", value, datetime.now(UTC))
        for number, value in enumerate([*known, *later])
    ]
    found = find_changes(versions, lambda version: version.id < len(known))
    return [(dict(change.old), change.new and dict(change.new)) for change in found]


@pytest.mark.parametrize(
    ("known", "later", "expected"),
    [
        pytest.param([FIRST], [], [], id="nothing new"),
        pytest.param([FIRST], [SECOND], [(FIRST, SECOND)], id="another figure"),
        pytest.param([FIRST], [SECOND, FIRST], [], id="changed and changed back"),
        pytest.param([ESTIMATE], [MOVED, FIRST], [], id="an estimate that becomes a result"),
        pytest.param([ESTIMATE], [FIRST, SECOND], [(FIRST, SECOND)], id="came, then changed"),
        pytest.param([], [FIRST, SECOND], [(FIRST, SECOND)], id="nothing was known before"),
        pytest.param([FIRST], [None], [(FIRST, None)], id="removed"),
        pytest.param([FIRST, None], [], [], id="removed before"),
        pytest.param([FIRST, None], [SECOND], [(FIRST, SECOND)], id="removed, then another"),
        pytest.param([FIRST, None], [FIRST], [], id="removed, then the same"),
        pytest.param([FIRST], [None, FIRST], [], id="stored again"),
        pytest.param([FIRST], [ESTIMATE], [(FIRST, ESTIMATE)], id="the figure was withdrawn"),
    ],
)
def test_only_a_result_that_differs_from_the_known_one_is_a_change(known, later, expected):
    assert changes(known, later) == expected


def test_announcements_and_items_are_told_apart():
    at = datetime.now(UTC)
    versions = [
        SourceVersion(1, "2026Q1", {"announced_at": "a"}, at),
        SourceVersion(2, "2026Q2", {"announced_at": "b"}, at),
        SourceVersion(3, "2026Q2", {"announced_at": "c"}, at),
    ]

    [change] = find_changes(versions, lambda version: version.id < 3)

    assert (change.item, change.old, change.new) == (
        "2026Q2",
        {"announced_at": "b"},
        {"announced_at": "c"},
    )


def store_eps(conn: psycopg.Connection, day: int, reported: str) -> None:
    conn.execute(
        """
        INSERT INTO earnings.eps_results
            (cik, period_end, reported_on, report_time, reported_eps, estimated_eps, fetched_at)
        VALUES (1, %s, '2026-05-01', 'pre-market', %s, 1, now())
        ON CONFLICT (cik, period_end) DO UPDATE SET reported_eps = excluded.reported_eps
        """,
        (date(2026, 3, day), reported),
    )


def list_changes(database: str) -> list[str]:
    """What one run lists, and that it did."""
    with psycopg.connect(database) as conn:
        lines, until = changes_to_list(conn, will_save=True)
        if until is not None:
            store.save_listed_changes(conn, until)
    return lines


@pytest.fixture
def two_results(empty_database) -> str:
    with psycopg.connect(empty_database) as conn:
        store.apply_schema(conn)
        store.add_company(conn, Company(cik=1, ticker="NVDA", name="Chipco"))
        for day in (30, 31):
            store_eps(conn, day, "1.10")
        store.save_listed_changes(conn, store.history_end(conn))
    return empty_database


def periods(lines: list[str]) -> list[str]:
    return [line.split(":")[0] for line in lines]


def test_a_change_stored_first_and_committed_last_is_still_listed(two_results, monkeypatch):
    monkeypatch.setattr(source_changes, "WAIT_FOR_WRITERS", "100ms")
    with psycopg.connect(two_results) as slow, psycopg.connect(two_results) as fast:
        store_eps(slow, 30, "1.20")
        store_eps(fast, 31, "1.30")
        fast.commit()

        assert list_changes(two_results) == [
            "What the sources changed is not listed, as another command is storing; the next run "
            "lists it."
        ]
        slow.commit()

    assert periods(list_changes(two_results)) == [
        "NVDA quarter to 2026-03-30",
        "NVDA quarter to 2026-03-31",
    ]
    assert list_changes(two_results) == []


def test_a_listing_waits_for_a_change_about_to_be_committed(two_results):
    with psycopg.connect(two_results) as slow, ThreadPoolExecutor() as pool:
        store_eps(slow, 30, "1.20")
        listing = pool.submit(list_changes, two_results)
        with pytest.raises(TimeoutError):
            listing.result(timeout=0.5)
        slow.commit()

        assert periods(listing.result(timeout=10)) == ["NVDA quarter to 2026-03-30"]


def test_results_of_an_earlier_company_that_are_no_longer_stored_are_no_change(two_results):
    with psycopg.connect(two_results) as conn:
        conn.execute(
            "INSERT INTO earnings.eps_results (cik, period_end, reported_on, reported_eps)"
            " VALUES (1, '2019-12-31', '2020-01-30', 5)"
        )
        store.save_listed_changes(conn, store.history_end(conn))
        conn.execute("DELETE FROM earnings.eps_results WHERE period_end <> '2026-03-30'")

    assert periods(list_changes(two_results)) == ["NVDA quarter to 2026-03-31"]
