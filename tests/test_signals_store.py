import threading
from datetime import UTC, date, datetime
from decimal import Decimal
from importlib.resources import files

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb
from signals_fixtures import as_before_the_logs, change_log

from earnings_signals import store
from earnings_signals.calls import Transcript
from earnings_signals.hand_check import HandCheck, KindAnswer, LockedAnswers
from earnings_signals.reading_log import LoggedReading
from earnings_signals.release_reading import Amount, Outlook, RevenueAmount, RevenueRange
from earnings_signals.signals import SignalKind
from earnings_signals.validation_report import Improvement, ValidationReport, Weeks
from stock_agent import db
from stock_agent.db import DailyPrice
from stock_agent.passing import Failure

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)


def test_everything_stored_reads_back_the_same(
    earnings_database, transcript, announcement, eps_result, reading
):
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
        store.save_announcement(conn, 1, announcement)
        store.save_eps_results(conn, 1, [eps_result], NOW)
        store.save_reading(conn, 1, reading, NOW)

        assert store.find_transcript(conn, "NVDA", "2027Q3") == transcript
        assert store.find_announcements(conn, "NVDA") == [announcement]
        assert store.find_eps_results(conn, "NVDA") == [eps_result]
        assert store.call_reading_log(conn) == {("NVDA", "2027Q3"): [LoggedReading(reading, NOW)]}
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


def test_reading_a_call_again_keeps_the_reading_before_and_its_time(earnings_database, reading):
    first, again = datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 2, tzinfo=UTC)
    changed = reading.model_copy(update={"signals": []})
    with psycopg.connect(earnings_database) as conn:
        assert store.call_reading_log(conn) == {}
        store.save_reading(conn, 1, changed, again)
        store.save_reading(conn, 1, reading, first)

        assert store.call_reading_log(conn, ["NVDA"]) == {
            ("NVDA", "2027Q3"): [LoggedReading(reading, first), LoggedReading(changed, again)]
        }
        assert store.call_reading_log(conn, ["AMD"]) == {}


@pytest.mark.parametrize("log", ["call_reading_log", "release_reading_log"])
@pytest.mark.parametrize(
    "change", ["UPDATE {} SET read_at = now()", "DELETE FROM {}", "TRUNCATE {}"]
)
def test_the_database_refuses_to_change_a_reading(
    earnings_database, reading, release_reading, log, change
):
    with psycopg.connect(earnings_database, autocommit=True) as conn:
        store.save_reading(conn, 1, reading, NOW)
        store.save_release_reading(conn, 1, release_reading)
        before = store.call_reading_log(conn), store.release_reading_log(conn)

        with pytest.raises(psycopg.errors.RaiseException, match="never changed or deleted"):
            conn.execute(sql.SQL(change).format(sql.Identifier("earnings", log)))

        assert (store.call_reading_log(conn), store.release_reading_log(conn)) == before


@pytest.mark.parametrize(
    "change", ["UPDATE {} SET report = '{{}}'", "DELETE FROM {}", "TRUNCATE {}"]
)
def test_the_database_refuses_to_change_a_validation_report(earnings_database, change):
    reports = sql.Identifier("earnings", "validation_reports")
    rows = sql.SQL("SELECT * FROM {}").format(reports)
    with psycopg.connect(earnings_database, autocommit=True) as conn:
        # As in a database made before the reports were protected, which holds some already.
        conn.execute(sql.SQL("DROP TRIGGER only_adds_rows ON {}").format(reports))
        conn.execute(sql.SQL("INSERT INTO {} VALUES (now(), '{{\"calls\": 1}}')").format(reports))
        store.apply_schema(conn)
        before = conn.execute(rows).fetchall()

        with pytest.raises(psycopg.errors.RaiseException, match="never changed or deleted"):
            conn.execute(sql.SQL(change).format(reports))

        assert conn.execute(rows).fetchall() == before


def test_eps_results_say_when_their_figures_were_first_fetched(earnings_database, eps_result):
    later = datetime(2026, 12, 30, tzinfo=UTC)
    other = eps_result.model_copy(update={"period_end": date(2026, 7, 31)})
    gone = eps_result.model_copy(update={"period_end": date(2026, 4, 30)})
    with psycopg.connect(earnings_database) as conn:
        store.save_eps_results(conn, 1, [eps_result, other, gone], NOW)
        conn.execute(
            "UPDATE earnings.eps_results SET fetched_at = NULL WHERE period_end = '2026-07-31'"
        )
        changed = eps_result.model_copy(update={"reported_eps": Decimal("1.11")})

        store.save_eps_results(conn, 1, [eps_result, other], later)
        assert _fetched(conn) == {date(2026, 7, 31): None, eps_result.period_end: NOW}
        store.save_eps_results(conn, 1, [changed, other], later)

        assert _fetched(conn) == {date(2026, 7, 31): None, eps_result.period_end: later}
        assert store.find_eps_results(conn, "NVDA") == [other, changed]


def test_eps_results_say_since_when_both_figures_were_there(earnings_database, eps_result):
    def saved(conn: psycopg.Connection, day: int, **changes: object) -> datetime | None:
        result = eps_result.model_copy(update=changes)
        store.save_eps_results(conn, 1, [result], datetime(2027, 1, day, tzinfo=UTC))
        return store.eps_complete_since(conn, "NVDA").get(eps_result.period_end)

    def january(day: int) -> datetime:
        return datetime(2027, 1, day, tzinfo=UTC)

    with psycopg.connect(earnings_database) as conn:
        assert saved(conn, 1, reported_eps=None) is None
        assert saved(conn, 2) == january(2)
        # Given again, and corrected: a split changes every figure the source ever gave.
        assert saved(conn, 3) == january(2)
        assert saved(conn, 4, reported_eps=Decimal("0.11")) == january(2)
        # Moved to another day, so perhaps to another announcement.
        assert saved(conn, 5, reported_on=date(2026, 11, 19)) == january(5)
        # Taken back, and given anew.
        assert saved(conn, 6, estimated_eps=None) is None
        assert saved(conn, 7) == january(7)
        assert store.eps_complete_since(conn, "AMD") == {}


def test_eps_results_stored_before_get_the_time_their_figures_were_fetched(
    earnings_database, eps_result
):
    half = eps_result.model_copy(update={"period_end": date(2026, 7, 31), "reported_eps": None})
    with psycopg.connect(earnings_database) as conn:
        store.save_eps_results(conn, 1, [eps_result, half], NOW)
        conn.execute("ALTER TABLE earnings.eps_results DROP COLUMN complete_since")
        # The validation can run before the next Ingestion adds the column.
        assert store.eps_complete_since(conn, "NVDA") == {}

        store.apply_schema(conn)
        store.apply_schema(conn)

        assert store.eps_complete_since(conn, "NVDA") == {eps_result.period_end: NOW}


def _fetched(conn: psycopg.Connection) -> dict[date, datetime | None]:
    return dict(conn.execute("SELECT period_end, fetched_at FROM earnings.eps_results").fetchall())


def test_applying_the_schema_does_not_wait_for_a_price_ingestion(earnings_database):
    price = DailyPrice(date(2026, 11, 17), Decimal("10.5"), Decimal("10.25"))
    with psycopg.connect(earnings_database) as running, psycopg.connect(earnings_database) as conn:
        running.execute("SELECT 1")  # Opens the transaction a whole run is made in.
        db.save_share_prices(running, 1, [price])
        conn.execute("SET lock_timeout = '1s'")

        store.apply_schema(conn)


def test_a_release_reading_reads_back_the_same_beside_a_newer_one(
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
    again = full.model_copy(update={"read_at": NOW})
    with psycopg.connect(earnings_database) as conn:
        assert store.release_reading_log(conn) == {}
        store.save_release_reading(conn, 1, full)
        store.save_release_reading(conn, 1, again)

        assert store.release_reading_log(conn, ["NVDA"]) == {
            ("NVDA", "2027Q3"): [LoggedReading(full, full.read_at), LoggedReading(again, NOW)]
        }
        assert store.release_reading_log(conn, ["AMD"]) == {}


def test_a_release_reading_in_an_older_format_does_not_hide_the_others(
    earnings_database, release_reading
):
    with psycopg.connect(earnings_database) as conn:
        store.save_release_reading(conn, 1, release_reading)
        conn.execute(
            "INSERT INTO earnings.release_reading_log VALUES (1, '2027Q2', %s, %s)",
            (Jsonb({"old": 1}), NOW),
        )

        assert store.release_reading_log(conn) == {
            ("NVDA", "2027Q2"): [LoggedReading(None, NOW)],
            ("NVDA", "2027Q3"): [LoggedReading(release_reading, release_reading.read_at)],
        }


def found_by_hand(calls: int) -> HandCheck:
    return HandCheck(
        calls=calls,
        agreed=calls - 1,
        flagged=3,
        flagged_agreed=2,
        missed=4,
        added=5,
        checked_at=NOW,
    )


def test_a_hand_check_is_kept_for_its_model_and_instructions(earnings_database):
    with psycopg.connect(earnings_database) as conn:
        store.save_hand_check(conn, "test-model", "test", found_by_hand(3))
        store.save_hand_check(conn, "test-model", "test", found_by_hand(20))

        assert store.find_hand_check(conn, "test-model", "test") == found_by_hand(20)
        assert store.find_hand_check(conn, "test-model", "other") is None
        assert store.find_hand_check(conn, "other-model", "test") is None


def test_the_table_of_hand_checks_before_the_blind_sheet_is_brought_up_to_date(earnings_database):
    with psycopg.connect(earnings_database) as conn:
        conn.execute("""
            DROP TABLE earnings.hand_checks, earnings.blind_answers;
            CREATE TABLE earnings.hand_checks (
                model text NOT NULL, instructions_hash text NOT NULL, calls integer NOT NULL,
                missed integer NOT NULL, checked_at timestamptz NOT NULL,
                PRIMARY KEY (model, instructions_hash)
            );
        """)
        # The page reads such a database until the next Ingestion.
        assert store.find_hand_check(conn, "test-model", "test") is None
        assert store.locked_answers(conn) == {}

        # Refused rather than deleted.
        old = "INSERT INTO earnings.hand_checks VALUES ('test-model', 'not blind', 3, 1, now())"
        conn.execute(old)
        conn.commit()
        with pytest.raises(psycopg.errors.NotNullViolation):
            store.apply_schema(conn)
        conn.rollback()
        assert conn.execute("DELETE FROM earnings.hand_checks").rowcount == 1

        store.apply_schema(conn)
        store.save_hand_check(conn, "test-model", "test", found_by_hand(20))
        store.apply_schema(conn)

        assert store.find_hand_check(conn, "test-model", "test") == found_by_hand(20)


def locked(quarter: str = "2027Q3") -> LockedAnswers:
    return LockedAnswers(
        ticker="NVDA",
        fiscal_quarter=quarter,
        texts_hash="abc",
        answers={kind: KindAnswer(in_call=True, new=False) for kind in SignalKind},
        exported_at=NOW,
        locked_at=NOW,
    )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE earnings.blind_answers SET answers = '{}'",
        "DELETE FROM earnings.blind_answers",
        "TRUNCATE earnings.blind_answers",
    ],
)
def test_the_database_refuses_to_change_locked_answers(statement, earnings_database):
    with psycopg.connect(earnings_database) as conn:
        store.lock_answers(conn, [locked()])
        with pytest.raises(psycopg.errors.RaiseException, match="never changed or deleted"):
            with conn.transaction():
                conn.execute(statement)

        assert store.locked_answers(conn) == {("NVDA", "2027Q3"): locked()}


def test_a_call_is_locked_once_and_a_batch_wholly_or_not_at_all(earnings_database):
    with psycopg.connect(earnings_database) as conn:
        store.lock_answers(conn, [locked()])
        with pytest.raises(psycopg.errors.UniqueViolation):
            store.lock_answers(conn, [locked("2027Q2"), locked()])

        assert list(store.locked_answers(conn)) == [("NVDA", "2027Q3")]


@pytest.mark.parametrize(
    "change",
    [
        "answers = jsonb_set(answers, '{guidance_cut,new}', 'true')",
        "locked_at = locked_at - interval '1 day'",
        "texts_hash = 'other'",
        "exported_at = exported_at - interval '1 day'",
    ],
)
def test_locked_answers_changed_behind_the_trigger_are_noticed(change, earnings_database):
    with psycopg.connect(earnings_database) as conn:
        store.lock_answers(conn, [locked()])
        change_log(conn, f"UPDATE earnings.blind_answers SET {change}")  # pyright: ignore[reportArgumentType]

        with pytest.raises(Failure, match="NVDA 2027Q3 no longer match their hash"):
            store.locked_answers(conn)


@pytest.mark.parametrize("table", ["release_reading_log", "hand_checks"])
def test_a_database_from_before_the_newest_tables_has_nothing_in_them(earnings_database, table):
    with psycopg.connect(earnings_database) as conn:
        conn.execute(sql.SQL("DROP TABLE earnings.{}").format(sql.Identifier(table)))

        assert store.is_ready(conn)
        assert store.release_reading_log(conn) == {}
        assert store.find_hand_check(conn, "test-model", "test") is None


# Moving the readings into the logs


@pytest.fixture
def before_the_logs(earnings_database, reading, release_reading, eps_result) -> str:
    """A database as an earlier version left it: one of two readings was overwritten."""
    with psycopg.connect(earnings_database) as conn:
        store.save_reading(conn, 1, reading, NOW)
        older = reading.model_copy(update={"fiscal_quarter": "2027Q2"})
        store.save_reading(conn, 1, older, OVERWROTE)
        store.save_release_reading(conn, 1, release_reading)
        store.save_eps_results(conn, 1, [eps_result], NOW)
        as_before_the_logs(conn)
    return earnings_database


# NVDA 2027Q2 as it was read again on that day; schema.sql names it.
OVERWROTE = datetime(2026, 12, 24, 15, 23, 8, 28004, tzinfo=UTC)


def _moved(reading, release_reading) -> tuple[dict, dict]:
    older = reading.model_copy(update={"fiscal_quarter": "2027Q2"})
    return {
        ("NVDA", "2027Q2"): [
            LoggedReading(older, OVERWROTE, migrated=True, overwrote_instructions="81a490d4d641")
        ],
        ("NVDA", "2027Q3"): [LoggedReading(reading, NOW, migrated=True)],
    }, {
        ("NVDA", "2027Q3"): [
            LoggedReading(release_reading, release_reading.read_at, migrated=True)
        ],
    }


def _logs(conn: psycopg.Connection) -> tuple[dict, dict]:
    return store.call_reading_log(conn), store.release_reading_log(conn)


def test_the_stored_readings_move_over_once_with_their_own_times(
    before_the_logs, reading, release_reading
):
    with psycopg.connect(before_the_logs) as conn:
        store.apply_schema(conn)
        store.apply_schema(conn)

        assert _logs(conn) == _moved(reading, release_reading)
        assert _fetched(conn) == {date(2026, 10, 31): None}
        # Kept until the logs are proven.
        kept = conn.execute("SELECT count(*) FROM earnings.readings").fetchone()
        assert kept == (2,)
        rows = store.announced_or_read_quarters(conn, ["NVDA"])
        assert [row.fiscal_quarter for row in rows] == ["2027Q3", "2027Q2"]


def test_until_they_move_the_readings_are_found_where_they_were(
    before_the_logs, reading, release_reading
):
    with psycopg.connect(before_the_logs) as conn:
        calls, releases = _logs(conn)
        rows = store.announced_or_read_quarters(conn, ["NVDA"])

    moved, moved_releases = _moved(reading, release_reading)
    assert {key: [r.reading for r in found] for key, found in calls.items()} == {
        key: [r.reading for r in found] for key, found in moved.items()
    }
    assert all(r.migrated for found in calls.values() for r in found)
    assert releases == moved_releases
    assert [row.fiscal_quarter for row in rows] == ["2027Q3", "2027Q2"]


def test_an_interrupted_move_leaves_nothing_half_done(before_the_logs, reading, release_reading):
    script = files("earnings_signals").joinpath("schema.sql").read_bytes()
    with psycopg.connect(before_the_logs) as conn:
        with pytest.raises(psycopg.errors.DivisionByZero):
            conn.execute(script + b"SELECT 1 / 0;")
        conn.rollback()
        assert conn.execute("SELECT to_regclass('earnings.call_reading_log')").fetchone() == (None,)

        store.apply_schema(conn)
        assert _logs(conn) == _moved(reading, release_reading)


def test_two_moves_at_once_both_succeed(before_the_logs, reading, release_reading):
    outcomes = []
    with psycopg.connect(before_the_logs) as first, psycopg.connect(before_the_logs) as second:
        # The first has done its work, and has yet to commit it.
        first.execute(files("earnings_signals").joinpath("schema.sql").read_bytes())

        def move() -> None:
            try:
                store.apply_schema(second)
                outcomes.append("moved")
            except psycopg.Error as error:
                outcomes.append(str(error))

        other = threading.Thread(target=move)
        other.start()
        other.join(timeout=0.5)
        assert outcomes == []
        first.commit()
        other.join(timeout=10)

        assert outcomes == ["moved"]
        assert _logs(second) == _moved(reading, release_reading)


def test_a_reading_an_earlier_version_stores_after_the_move_comes_over_too(
    before_the_logs, reading
):
    later = datetime(2026, 12, 26, tzinfo=UTC)
    with psycopg.connect(before_the_logs) as conn:
        store.apply_schema(conn)
        conn.execute(
            "UPDATE earnings.readings SET read_at = %s WHERE fiscal_quarter = '2027Q3'", (later,)
        )
        store.apply_schema(conn)

        made = store.call_reading_log(conn)["NVDA", "2027Q3"]
        assert [each.read_at for each in made] == [NOW, later]


def test_a_release_reading_without_its_time_does_not_stop_the_move(before_the_logs):
    with psycopg.connect(before_the_logs) as conn:
        conn.execute("UPDATE earnings.release_readings SET reading = '{}'")
        store.apply_schema(conn)

        assert store.release_reading_log(conn) == {}
