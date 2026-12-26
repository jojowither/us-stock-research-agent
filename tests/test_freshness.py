"""How old the stored announcements and prices are. Every Company, day and price is made up."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from signals_api_fixtures import get

from earnings_signals import freshness, store
from earnings_signals.calls import EASTERN
from earnings_signals.freshness import find_freshness, prices_due_until
from stock_agent import db
from stock_agent.db import Company, DailyPrice
from stock_agent.passing import Failure

# A Tuesday, 21:00 in Taiwan, so that Monday's prices are due.
NOW = datetime(2026, 12, 15, 13, tzinfo=UTC)
MONDAY = date(2026, 12, 14)
CIKS = {"NVDA": 1, "AMD": 2, "OKLO": 3}


def in_new_york(*moment: int) -> datetime:
    return datetime(*moment, tzinfo=EASTERN)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("now", "until"),
    [
        # Tuesday evening: the run that stores that day's prices may still be under way.
        pytest.param(in_new_york(2026, 12, 15, 16, 0), MONDAY, id="after the close"),
        pytest.param(in_new_york(2026, 12, 15, 23, 59), MONDAY, id="during the evening run"),
        pytest.param(in_new_york(2026, 12, 16, 0, 0), date(2026, 12, 15), id="midnight"),
        # 08:00 on Wednesday in Taiwan is 19:00 on Tuesday in New York.
        pytest.param(datetime(2026, 12, 16, 0, 0, tzinfo=UTC), MONDAY, id="morning in Taiwan"),
        pytest.param(in_new_york(2026, 12, 13, 12, 0), date(2026, 12, 11), id="Sunday"),
        pytest.param(in_new_york(2026, 12, 14, 12, 0), date(2026, 12, 11), id="Monday"),
        # Labor Day is Monday 2026-09-07, and Good Friday 2026-04-03.
        pytest.param(in_new_york(2026, 9, 8, 12, 0), date(2026, 9, 4), id="after a Monday off"),
        pytest.param(in_new_york(2026, 4, 6, 12, 0), date(2026, 4, 2), id="after a Friday off"),
        # In winter New York is an hour further from Taiwan and UTC.
        pytest.param(datetime(2026, 7, 15, 4, 0, tzinfo=UTC), date(2026, 7, 14), id="summer"),
        pytest.param(datetime(2026, 12, 16, 4, 0, tzinfo=UTC), MONDAY, id="winter"),
    ],
)
def test_prices_are_due_from_the_midnight_after_a_trading_day(now, until):
    assert prices_due_until(now) == until


def test_a_year_without_listed_holidays_is_said():
    with pytest.raises(Failure, match="add that year first"):
        prices_due_until(datetime(2029, 1, 10, tzinfo=UTC))


@pytest.fixture
def conn(empty_database, monkeypatch):
    """Three Companies are in the groups and stored, with nothing known of them."""
    listed = {"validation": ["NVDA", "AMD"], "watch": ["OKLO"]}
    monkeypatch.setattr(freshness, "companies", listed.__getitem__)
    with psycopg.connect(empty_database, autocommit=True) as conn:
        store.apply_schema(conn)
        for ticker, cik in CIKS.items():
            store.add_company(conn, Company(cik=cik, ticker=ticker, name=f"{ticker} (made up)"))
        yield conn


def look(conn: psycopg.Connection, moment: datetime, *tickers: str) -> None:
    for ticker in tickers or CIKS:
        store.save_look(conn, CIKS[ticker], moment)


def price(conn: psycopg.Connection, day: date, *tickers: str) -> None:
    for ticker in tickers or CIKS:
        db.save_share_prices(
            conn, CIKS[ticker], [DailyPrice(day, Decimal(10), Decimal(10), None, None)]
        )


def test_fresh_data_names_no_company(conn):
    look(conn, NOW - timedelta(hours=2))
    price(conn, MONDAY)

    found = find_freshness(conn, NOW)

    assert (found.companies, found.looked_for_at) == (3, NOW - timedelta(hours=2))
    assert (found.prices_until, found.prices_due_until) == (MONDAY, MONDAY)
    assert (found.not_looked_for, found.prices_behind) == ([], [])


def test_a_look_is_old_after_more_than_24_hours(conn):
    look(conn, NOW - timedelta(hours=24), "NVDA")
    look(conn, NOW - timedelta(hours=24, microseconds=1), "OKLO")

    found = find_freshness(conn, NOW)

    # Nobody ever looked for AMD's.
    assert found.not_looked_for == ["AMD", "OKLO"]
    assert found.looked_for_at == NOW - timedelta(hours=24)


def test_each_company_whose_prices_end_too_early_is_named(conn):
    price(conn, MONDAY - timedelta(days=3))
    price(conn, MONDAY, "NVDA")
    # Tonight's prices came early for one.
    price(conn, MONDAY + timedelta(days=1), "NVDA")
    conn.execute("DELETE FROM share_prices WHERE cik = %s", (CIKS["OKLO"],))

    found = find_freshness(conn, NOW)

    assert found.prices_behind == ["AMD", "OKLO"]
    assert found.prices_until == MONDAY + timedelta(days=1)


def days_of(conn: psycopg.Connection, ticker: str, *days: date) -> None:
    prices = [DailyPrice(day, Decimal(10), Decimal(10), None, None) for day in days]
    db.save_share_prices(conn, CIKS[ticker], prices)


def test_prices_with_a_gap_are_not_called_complete(conn):
    look(conn, NOW)
    price(conn, MONDAY)
    # Thursday, then Monday: the Friday between is missing.
    days_of(conn, "AMD", MONDAY - timedelta(days=4), MONDAY)

    found = find_freshness(conn, NOW)

    assert (found.prices_behind, found.prices_with_gaps) == ([], ["AMD"])
    assert freshness.describe(found)[1:] == [
        "Share prices are stored up to 2026-12-14.",
        "Warning: share prices of 1 of 3 Companies lack a Trading Day since 2026-01-01: AMD; "
        "`uv run stock-ingest-prices TICKER` names the days.",
    ]


def test_a_gap_before_2026_and_a_weekend_are_no_gaps(conn):
    price(conn, MONDAY)
    days_of(
        conn,
        "AMD",
        date(2025, 6, 2),
        date(2025, 6, 27),
        *(MONDAY - timedelta(days=n) for n in (4, 3, 0)),
    )

    assert find_freshness(conn, NOW).prices_with_gaps == []


def test_with_nothing_stored_every_company_is_named_and_no_time_made_up(conn):
    conn.execute("DELETE FROM companies")

    found = find_freshness(conn, NOW)

    assert (found.looked_for_at, found.prices_until) == (None, None)
    assert found.not_looked_for == found.prices_behind == ["NVDA", "AMD", "OKLO"]


def test_a_database_from_before_the_looks_were_kept_knows_of_none(conn):
    price(conn, MONDAY)
    conn.execute("DROP TABLE earnings.announcement_looks")

    found = find_freshness(conn, NOW)

    assert (found.looked_for_at, found.prices_behind) == (None, [])
    assert found.not_looked_for == ["NVDA", "AMD", "OKLO"]


def test_an_earlier_look_never_replaces_a_later_one(conn):
    look(conn, NOW)
    look(conn, NOW - timedelta(days=3))

    assert find_freshness(conn, NOW).looked_for_at == NOW


def test_the_address_serves_it(conn):
    look(conn, datetime.now(UTC))

    body = get("/signals/freshness").json()

    assert (body["companies"], body["not_looked_for"]) == (3, [])
    assert body["prices_behind"] == ["NVDA", "AMD", "OKLO"]


def test_without_the_tables_the_address_is_a_503(empty_database):
    assert get("/signals/freshness").status_code == 503


@pytest.mark.parametrize(
    ("looked", "priced", "lines"),
    [
        pytest.param(
            CIKS,
            CIKS,
            [
                "Announcements were last looked for on 2026-12-15 07:00 US Eastern "
                "(2026-12-15 20:00 Taiwan).",
                "Share prices since 2026-01-01 are complete up to 2026-12-14.",
            ],
            id="fresh",
        ),
        pytest.param(
            [],
            [],
            [
                "Warning: when announcements were last looked for is not known, so new ones may "
                "be missing.",
                "Warning: no share prices are stored; run `uv run stock-ingest-prices`.",
            ],
            id="nothing known",
        ),
        pytest.param(
            ["NVDA"],
            ["NVDA", "AMD"],
            [
                "Warning: announcements of 2 of 3 Companies were not looked for in the last 24 "
                "hours, so new ones may be missing: AMD, OKLO. The last look was on 2026-12-15 "
                "07:00 US Eastern (2026-12-15 20:00 Taiwan).",
                "Warning: share prices of 1 of 3 Companies end before 2026-12-14, the last "
                "finished Trading Day: OKLO; run `uv run stock-ingest-prices`.",
            ],
            id="some",
        ),
    ],
)
def test_the_command_says_both_and_warns_of_what_is_old(conn, looked, priced, lines):
    if looked:
        look(conn, NOW - timedelta(hours=1), *looked)
    if priced:
        price(conn, MONDAY, *priced)

    assert freshness.describe(find_freshness(conn, NOW)) == lines


def test_when_all_are_old_the_command_says_since_when(conn):
    look(conn, NOW - timedelta(days=2))
    price(conn, MONDAY - timedelta(days=3))

    assert freshness.describe(find_freshness(conn, NOW)) == [
        "Warning: announcements were last looked for on 2026-12-13 08:00 US Eastern "
        "(2026-12-13 21:00 Taiwan), more than 24 hours ago, so new ones may be missing.",
        "Warning: share prices end on 2026-12-11, but 2026-12-14 was the last finished Trading "
        "Day; run `uv run stock-ingest-prices`.",
    ]


def test_a_row_for_a_holiday_is_no_price_day(conn):
    christmas = date(2026, 12, 25)
    for ticker in CIKS:
        days_of(conn, ticker, christmas - timedelta(days=1), christmas)

    found = find_freshness(conn, datetime(2026, 12, 26, 12, tzinfo=UTC))

    assert found.prices_until == date(2026, 12, 24)
    assert freshness.describe(found)[1] == (
        "Share prices since 2026-01-01 are complete up to 2026-12-24."
    )
