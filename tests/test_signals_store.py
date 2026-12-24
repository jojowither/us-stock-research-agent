from datetime import UTC, date, datetime
from decimal import Decimal

import psycopg

from earnings_signals import store
from earnings_signals.calls import Transcript
from earnings_signals.validation_report import ValidationReport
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
    price = DailyPrice(date(2026, 11, 17), Decimal("10.5"), Decimal("10.25"))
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
            round_trip_cost_percent=0.2,
            models=[],
            results=[],
            improvements=[],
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


def test_the_last_time_eps_was_asked_for_is_kept(earnings_database):
    earlier = datetime(2026, 12, 1, tzinfo=UTC)
    with psycopg.connect(earnings_database) as conn:
        assert store.last_eps_check(conn, "NVDA") is None
        store.save_eps_check(conn, 1, earlier)
        store.save_eps_check(conn, 1, NOW)

        assert store.last_eps_check(conn, "NVDA") == NOW
