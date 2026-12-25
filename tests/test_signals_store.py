from datetime import UTC, date, datetime
from decimal import Decimal

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from earnings_signals import store
from earnings_signals.calls import Transcript
from earnings_signals.release_reading import Amount, Outlook, RevenueAmount, RevenueRange
from earnings_signals.validation_report import Improvement, ValidationReport, Weeks
from stock_agent import db
from stock_agent.db import DailyPrice

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)


def test_everything_stored_reads_back_the_same(
    earnings_database, transcript, announcement, eps_result, reading
):
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
        store.save_announcement(conn, 1, announcement)
        store.save_eps_results(conn, 1, [eps_result])
        store.save_reading(conn, 1, reading, NOW)

        assert store.find_transcript(conn, "NVDA", "2027Q3") == transcript
        assert store.find_announcements(conn, "NVDA") == [announcement]
        assert store.find_eps_results(conn, "NVDA") == [eps_result]
        assert store.find_readings(conn, "NVDA") == [reading]
        [stored] = store.stored_calls(conn)
        assert (stored.has_transcript, stored.has_reading) == (True, True)
        assert stored.announced_at == announcement.announced_at


def test_a_transcript_the_source_did_not_have_is_remembered_but_never_found(earnings_database):
    nothing = Transcript(ticker="NVDA", fiscal_quarter="2027Q3", turns=[])
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, nothing, NOW)

        assert store.find_transcript(conn, "NVDA", "2027Q3") is None
        assert store.transcript_checks(conn, "NVDA") == {"2027Q3": (False, NOW)}
        assert [c.has_transcript for c in store.stored_calls(conn)] == [False]


def test_adding_a_company_again_keeps_its_prices(earnings_database):
    price = DailyPrice(
        date(2026, 11, 17), Decimal("10.5"), Decimal("10.25"), Decimal("10.1"), 7_000_000_000
    )
    with psycopg.connect(earnings_database) as conn:
        db.save_share_prices(conn, 1, [price])
        store.add_company(conn, db.Company(cik=1, ticker="NVDA", name="Renamed (made up)"))

        assert store.daily_prices(conn, "NVDA", date(2026, 11, 17)) == [price]
        assert store.daily_prices(conn, "NVDA", date(2026, 11, 18)) == []


def test_the_latest_report_is_the_newest(earnings_database):
    def report(day: int) -> ValidationReport:
        return ValidationReport(
            created_at=datetime(2026, 12, day, tzinfo=UTC),
            announced_from=date(2026, 4, 1),
            announced_to=None,
            calls=0,
            excluded={},
            position_usd=1_000_000,
            models=[],
            results=[],
            improvements=[],
            checks=[],
            in_time_results=[],
            in_time_improvement=Improvement(
                weeks=Weeks.ALL,
                trading_days=5,
                spread_change=None,
                low=None,
                high=None,
                newly_avoided=0,
            ),
            measured=[],
            notes=[],
        )

    with psycopg.connect(earnings_database) as conn:
        assert store.latest_report(conn) is None
        store.save_report(conn, report(24))
        store.save_report(conn, report(23))

        assert store.latest_report(conn) == report(24)


def test_the_store_is_ready_only_once_its_tables_exist(empty_database):
    with psycopg.connect(empty_database) as conn:
        assert not store.is_ready(conn)
        store.apply_schema(conn)
        assert store.is_ready(conn)


def test_requests_are_counted_by_day_and_failures_since_the_last_answer(earnings_database):
    def at(day: int) -> datetime:
        return datetime(2026, 12, day, 12, tzinfo=UTC)

    with psycopg.connect(earnings_database) as conn:
        for day, item, answered in [
            (1, "eps", False),
            (2, "eps", True),
            (3, "eps", False),
            (4, "eps", False),
            (4, "2027Q3", False),
        ]:
            store.log_request(conn, 1, item, at(day), answered=answered)

        assert store.requests_since(conn, at(3)) == 3
        history = store.request_history(conn, "NVDA")
        assert history["eps"] == store.RequestHistory("eps", at(4), at(2), 2, 1, 3)
        assert history["2027Q3"] == store.RequestHistory("2027Q3", at(4), None, 1, 0, 1)
        assert store.request_history(conn, "AMD") == {}


def test_a_price_stored_without_open_and_volume_reads_as_none(earnings_database):
    price = DailyPrice(date(2026, 11, 17), Decimal("10.5"), Decimal("10.25"))
    with psycopg.connect(earnings_database) as conn:
        db.save_share_prices(conn, 1, [price])
        store.apply_schema(conn)  # Adding the columns again changes nothing.

        [stored] = store.daily_prices(conn, "NVDA", date(2026, 11, 17))

    assert (stored.adjusted_open, stored.volume) == (None, None)


def test_reading_a_call_again_moves_its_time(earnings_database, reading):
    first, again = datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 2, tzinfo=UTC)
    with psycopg.connect(earnings_database) as conn:
        assert store.reading_times(conn, "NVDA") == {}
        store.save_reading(conn, 1, reading, first)
        store.save_reading(conn, 1, reading, again)

        assert store.reading_times(conn, "NVDA") == {"2027Q3": again}


def test_applying_the_schema_does_not_wait_for_a_price_ingestion(earnings_database):
    price = DailyPrice(date(2026, 11, 17), Decimal("10.5"), Decimal("10.25"))
    with psycopg.connect(earnings_database) as running, psycopg.connect(earnings_database) as conn:
        running.execute("SELECT 1")  # Opens the transaction a whole run is made in.
        db.save_share_prices(running, 1, [price])
        conn.execute("SET lock_timeout = '1s'")

        store.apply_schema(conn)


def test_a_release_reading_reads_back_the_same_and_a_newer_one_replaces_it(
    earnings_database, release_reading
):
    full = release_reading.model_copy(
        update={
            "gives_outlook": True,
            "revenue": RevenueAmount(value=Decimal("1.25E+9"), quote="Made up."),
            "eps_gaap": Amount(value=Decimal("-0.10"), quote="Made up."),
            "year": Outlook(
                period="2027",
                revenue=RevenueRange(low=Decimal(5), high=Decimal(6), quote="Made up."),
            ),
        }
    )
    with psycopg.connect(earnings_database) as conn:
        assert store.find_release_readings(conn, "NVDA") == {}
        store.save_release_reading(conn, 1, release_reading)
        store.save_release_reading(conn, 1, full)

        assert store.find_release_readings(conn, "NVDA") == {"2027Q3": full}
        assert store.find_release_readings(conn, "AMD") == {}


def test_a_release_reading_in_an_older_format_does_not_hide_the_others(
    earnings_database, release_reading
):
    with psycopg.connect(earnings_database) as conn:
        store.save_release_reading(conn, 1, release_reading)
        conn.execute(
            "INSERT INTO earnings.release_readings VALUES (1, '2027Q2', %s)", (Jsonb({"old": 1}),)
        )

        assert store.find_release_readings(conn, "NVDA") == {
            "2027Q2": None,
            "2027Q3": release_reading,
        }


def test_a_hand_check_is_kept_for_its_model_and_instructions(earnings_database):
    first = store.HandCheck(calls=3, missed=2, checked_at=NOW)
    again = store.HandCheck(calls=20, missed=4, checked_at=NOW)
    with psycopg.connect(earnings_database) as conn:
        store.save_hand_check(conn, "test-model", "test", first)
        store.save_hand_check(conn, "test-model", "test", again)

        assert store.find_hand_check(conn, "test-model", "test") == again
        assert store.find_hand_check(conn, "test-model", "other") is None
        assert store.find_hand_check(conn, "other-model", "test") is None


@pytest.mark.parametrize("table", ["release_readings", "hand_checks"])
def test_a_database_from_before_the_newest_tables_has_nothing_in_them(earnings_database, table):
    with psycopg.connect(earnings_database) as conn:
        conn.execute(sql.SQL("DROP TABLE earnings.{}").format(sql.Identifier(table)))

        assert store.is_ready(conn)
        assert store.find_release_readings(conn, "NVDA") == {}
        assert store.find_hand_check(conn, "test-model", "test") is None
