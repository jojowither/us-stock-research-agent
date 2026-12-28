"""Seam: signals-update against a fake SEC, Alpha Vantage and Gemini. Every Company's words and
numbers are made up."""

# The imported fixtures are used by name only.
# ruff: noqa: F401, F811

import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from conftest import TEST_DATABASE_URL
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.function import FunctionModel
from signals_fixtures import OTHER_CALL, as_before_the_logs, change_log
from test_announcement_ingestion import AMD, NVDA, FakeSec, sec
from test_call_ingestion import (
    KEY,
    FakeAlphaVantage,
    message,
    no_transcript,
    source,
    transcript_answer,
)
from test_reading import FakeGemini, found
from test_release_reader import figures

from earnings_signals import store, update
from earnings_signals.calls import Announcement
from earnings_signals.held_transcript import Doubt, Verdict
from earnings_signals.reading import reader
from earnings_signals.readings import chosen_call_readings, chosen_release_readings
from earnings_signals.release_reader import release_reader
from earnings_signals.release_reading import ReleaseReading
from stock_agent.db import Company
from stock_agent.ingestion import COMPANY_TICKERS_URL

# The fake SEC accepts NVDA's 2027Q3 release on Tuesday 2026-11-17 at 16:20:15 in New York.
ANNOUNCED = datetime(2026, 11, 17, 21, 20, 15, tzinfo=UTC)
DEADLINE = datetime(2026, 11, 18, 21, 0, tzinfo=UTC)
UNTIL = "2026-11-18 16:00 US Eastern (2026-11-19 05:00 Taiwan)"
NOW = ANNOUNCED + timedelta(hours=5)


@pytest.fixture
def gemini(monkeypatch) -> FakeGemini:
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    return FakeGemini(found())


@pytest.fixture
def release_gemini() -> FakeGemini:
    """Answers for the Release Readings."""
    return FakeGemini(figures())


@pytest.fixture
def backups(monkeypatch, tmp_path) -> Path:
    folder = tmp_path / "backups"
    folder.mkdir()
    monkeypatch.setenv("BACKUP_DIR", str(folder))
    return folder


def backup_name(moment: datetime) -> str:
    return f"{TEST_DATABASE_URL.rsplit('/', 1)[1]}-{moment:%Y%m%dT%H%M%SZ}.tar"


@pytest.fixture
def run(empty_database, sec, source, gemini, release_gemini, backups, monkeypatch):
    """Run the command with only NVDA and AMD in the groups."""
    listed = {"validation": ["NVDA", "AMD"], "watch": []}
    for module in ("announcement_ingestion", "call_ingestion", "freshness", "update"):
        monkeypatch.setattr(f"earnings_signals.{module}.companies", listed.__getitem__)
    sec.add_company(AMD, "AMD")
    sec.add_filing(AMD, "10-Q", "2026-08-05", report="2026-06-30")

    async def sleep(seconds: float) -> None: ...

    def run(*argv: str, now: datetime = NOW, clock=None, backed_up: bool = True) -> int:
        """`backed_up`: with a stand-in for a backup made just before, so that none is due."""
        if backed_up:
            (backups / backup_name(now)).write_bytes(b"old")
        source.new_run()
        sec.requests.clear()
        gemini.requests.clear()
        release_gemini.requests.clear()
        with (
            reader.override(model=FunctionModel(gemini.respond)),
            release_reader.override(model=FunctionModel(release_gemini.respond)),
        ):
            return update.main(
                list(argv),
                sec_transport=httpx.MockTransport(sec),
                sec_gap=0,
                calls_transport=source,
                calls_gap=0,
                sleep=sleep,
                clock=clock or (lambda: now),
            )

    return run


def reading_times(database: str) -> dict[str, datetime]:
    with psycopg.connect(database) as conn:
        chosen = chosen_call_readings(conn, ["NVDA"])
    return {quarter: c.read_at for (_, quarter), c in chosen.items()}


def asked_nothing(sec: FakeSec, source: FakeAlphaVantage, gemini: FakeGemini) -> bool:
    return not (sec.requests or source.asked or gemini.requests)


def release_readings(database: str) -> dict[str, ReleaseReading | None]:
    with psycopg.connect(database) as conn:
        chosen = chosen_release_readings(conn, ["NVDA"])
    return {quarter: c.reading for (_, quarter), c in chosen.items()}


def test_a_run_reads_the_releases_too_and_no_release_twice(
    run, sec, gemini, release_gemini, empty_database, capsys
):
    assert run() == 0

    assert sorted(release_readings(empty_database)) == ["2027Q2", "2027Q3"]
    assert all("<release>" in prompt for prompt in release_gemini.requests)
    out = capsys.readouterr().out
    assert "Read 2 of 2 releases, 0 failed, 0 not started." in out

    assert run(now=NOW + timedelta(hours=1)) == 0

    assert gemini.requests == release_gemini.requests == []


def test_calls_read_before_release_readings_existed_get_theirs(
    run, gemini, release_gemini, empty_database
):
    assert run() == 0
    # As a database looks that was made by an older version.
    with psycopg.connect(empty_database) as conn:
        conn.execute("DROP TABLE earnings.release_reading_log")

    assert run("--limit", "1", now=NOW + timedelta(hours=1)) == 0

    assert gemini.requests == []
    assert list(release_readings(empty_database)) == ["2027Q3"]


def test_a_reading_from_the_old_tables_is_not_called_in_time(run, empty_database, capsys):
    assert run() == 0
    with psycopg.connect(empty_database) as conn:
        as_before_the_logs(conn)
        store.apply_schema(conn)
    capsys.readouterr()

    assert run(now=NOW + timedelta(hours=1)) == 0

    last = capsys.readouterr().out.splitlines()[-1]
    assert last.startswith("NVDA 2027Q3: read, but not in time; ")


def test_a_failed_release_fails_the_run_and_costs_no_call_reading(
    run, release_gemini, empty_database, capsys
):
    release_gemini.answers = [ModelHTTPError(400, "test")]

    assert run() == 1

    assert sorted(reading_times(empty_database)) == ["2027Q2", "2027Q3"]
    assert release_readings(empty_database) == {}
    captured = capsys.readouterr()
    assert captured.out.splitlines()[-1].startswith("NVDA 2027Q3: read in time; ")
    assert "signals-update: NVDA 2027Q3 release: " in captured.err


def test_one_run_takes_a_new_announcement_to_a_reading_in_time(run, empty_database, source, capsys):
    assert run() == 0

    assert source.asked[:2] == ["NVDA 2027Q3", "NVDA 2027Q2"]
    assert reading_times(empty_database)["2027Q3"] == NOW
    captured = capsys.readouterr()
    assert captured.err == ""
    lines = captured.out.splitlines()
    assert lines[0] == "NVDA: stored 2027Q3, 2027Q2"
    # The cost is known before the first call is read.
    # The calls' and the releases'.
    [estimate, _] = [i for i, line in enumerate(lines) if line.startswith("About ")]
    [read] = [i for i, line in enumerate(lines) if line == "NVDA 2027Q3: no signals"]
    assert "about USD 0." in lines[estimate]
    assert estimate < read
    # Found 4 hours, 59 minutes and more after the announcement.
    assert lines[-1] == "NVDA 2027Q3: read in time; transcript found within 5 hours"


def test_a_call_without_a_transcript_waits_until_a_later_run_finds_it(run, source, capsys):
    source.answers["NVDA 2027Q3"] = no_transcript("NVDA", "2027Q3")
    assert run() == 0
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"NVDA 2027Q3: waits for its transcript, not there yet; in time until {UNTIL}"
    )
    source.answers.clear()

    assert run(now=NOW + timedelta(hours=3, minutes=1)) == 0

    assert source.asked == ["NVDA 2027Q3"]
    assert capsys.readouterr().out.splitlines()[-1] == (
        "NVDA 2027Q3: read in time; transcript found within 9 hours"
    )


def test_a_call_is_not_read_while_its_previous_one_has_to_be_asked_for(run, source, gemini, capsys):
    source.answers["NVDA 2027Q2"] = message("Error Message", "Invalid API call.")

    assert run() == 1

    assert not [prompt for prompt in gemini.requests if "2027Q3" in prompt]
    captured = capsys.readouterr()
    assert "`signals-read` --quarter reads without it" in captured.out
    assert captured.out.splitlines()[-1] == (
        f"NVDA 2027Q3: waits for the 2027Q2 transcript; in time until {UNTIL}"
        "; transcript found within 5 hours"
    )
    assert captured.err == (
        "signals-update: NVDA: 2027Q2 transcript: Alpha Vantage refused the request "
        "(Invalid API call.)\n"
    )


def test_a_new_call_whose_release_was_replaced_says_its_reading_does_not_count(
    run, empty_database, capsys
):
    assert run() == 0
    with psycopg.connect(empty_database) as conn:
        conn.execute("UPDATE earnings.announcements SET accession_number = '0000000001-26-000099'")
        [line] = update._new_calls(conn, NOW, NOW)

    assert line.startswith(
        "NVDA 2027Q3: its reading does not count (release replaced); `signals-read --redo` reads "
        f"it again, in time until {UNTIL}"
    )


def test_a_new_call_read_without_a_text_stored_since_is_said_to_be_read_again(run, empty_database):
    assert run() == 0
    with psycopg.connect(empty_database) as conn:
        change_log(
            conn,
            "UPDATE earnings.call_reading_log "
            """SET reading = reading || '{"had_previous_call": false}'""",
        )
        [line] = update._new_calls(conn, NOW, NOW)

    assert line.startswith(
        "NVDA 2027Q3: read without a text that is stored now, so it is read again; "
        f"in time until {UNTIL}"
    )


def test_the_limit_is_on_readings_and_takes_the_newest_first(run, empty_database, source, capsys):
    assert run("--limit", "1") == 0

    assert len(source.asked) > 1
    assert list(reading_times(empty_database)) == ["2027Q3"]
    assert "Read 1 of 1 call" in capsys.readouterr().out


def test_fifteen_calls_are_read_unless_told_otherwise(run, monkeypatch):
    limits = []
    monkeypatch.setattr(
        update, "read_stored_calls", lambda *args, **options: limits.append(options["limit"]) or 0
    )

    assert run() == 0

    assert limits == [15]


def test_a_dry_run_asks_nothing_and_says_what_each_step_would_do(
    run, sec, source, gemini, empty_database, capsys, monkeypatch
):
    source.answers["NVDA 2027Q3"] = no_transcript("NVDA", "2027Q3")
    gemini.answers = [ModelHTTPError(400, "test")]
    # Both on the same day in New York, whose requests are counted together.
    assert run(now=ANNOUNCED + timedelta(hours=1)) == 1
    capsys.readouterr()
    before = _rows(empty_database)
    # Any write, even one that changes nothing, now fails.
    read_only = f"{empty_database}?options=-c%20default_transaction_read_only%3Don"
    monkeypatch.setenv("DATABASE_URL", read_only)

    assert run("--dry-run", now=ANNOUNCED + timedelta(hours=5)) == 0

    assert asked_nothing(sec, source, gemini)
    assert _rows(empty_database) == before
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "No backup is due: the newest is from 2026-11-18 02:20 UTC."
    assert lines[1] == "Would ask the SEC for new announcements of 2 Companies."
    asked = len(before["source_requests"])
    assert asked
    assert lines[2] == (
        f"Would ask Alpha Vantage for 1 of 1 missing items, with {25 - asked} of today's requests "
        "left: NVDA: 2027Q3 transcript"
    )
    assert [line for line in lines if line.startswith("Would read ")]
    assert lines[-1] == (
        f"NVDA 2027Q3: waits for its transcript, not there yet; in time until {UNTIL}"
    )


def test_a_dry_run_keeps_the_requests_a_run_would_keep(run, source, empty_database, capsys):
    # 04:20 in New York, so that a later run that day can still use the request.
    morning = NOW + timedelta(hours=7)
    source.answers["NVDA 2027Q3"] = no_transcript("NVDA", "2027Q3")
    assert run(now=morning) == 0
    with psycopg.connect(empty_database) as conn:
        conn.execute("DELETE FROM earnings.source_requests")
        for _ in range(24):
            store.log_request(conn, AMD, "2025Q1", morning, answered=True)
    capsys.readouterr()

    assert run("--dry-run", now=morning + timedelta(hours=1)) == 0

    assert (
        "Would ask Alpha Vantage for 0 of 2 missing items, with 1 of today's requests left; "
        "kept 1 request for 1 new call whose transcript is still missing"
    ) in capsys.readouterr().out.splitlines()


def _rows(database: str) -> dict[str, list]:
    with psycopg.connect(database) as conn:
        return {
            table: conn.execute(f"SELECT * FROM earnings.{table} ORDER BY 1, 2").fetchall()  # type: ignore[arg-type]
            for table in (
                "announcements",
                "transcripts",
                "source_requests",
                "call_reading_log",
                "release_reading_log",
            )
        }


def test_a_dry_run_before_the_transcripts_are_checked_says_so_and_changes_nothing(
    run, sec, source, gemini, empty_database, capsys
):
    assert run() == 0
    with psycopg.connect(empty_database) as conn:
        as_before_the_logs(conn)
    capsys.readouterr()

    assert run("--dry-run") == 0

    assert asked_nothing(sec, source, gemini)
    assert "transcripts have yet to be checked" in capsys.readouterr().out
    with psycopg.connect(empty_database) as conn:
        assert not store.has_verdicts(conn)


def test_a_dry_run_on_an_empty_database_creates_nothing(
    run, sec, source, gemini, empty_database, capsys
):
    assert run("--dry-run") == 0

    assert asked_nothing(sec, source, gemini)
    assert capsys.readouterr().out == (
        "No backup is due: the newest is from 2026-11-18 02:20 UTC.\n"
        "Nothing is stored yet: a run would start with the announcements.\n"
    )
    with psycopg.connect(empty_database) as conn:
        assert not store.is_ready(conn)


@pytest.mark.parametrize("argv", [[], ["--dry-run"]], ids=["run", "dry-run"])
@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("SEC_USER_AGENT", "", "SEC_USER_AGENT is not set"),
        ("ALPHA_VANTAGE_KEY", "", "ALPHA_VANTAGE_KEY is not set"),
        ("DATABASE_URL", "", "DATABASE_URL is not set"),
        ("GOOGLE_API_KEY", "", "GOOGLE_API_KEY is not set"),
        ("SIGNALS_MODEL", "google:gemini", "SIGNALS_MODEL must be a model name without a"),
        ("STOCK_AGENT_MODEL", "google-cloud:gemini", "GOOGLE_APPLICATION_CREDENTIALS is not set"),
        (
            "DATABASE_URL",
            "postgresql://stock:secret@127.0.0.1:1/stock",
            "cannot connect to the database at 127.0.0.1:1",
        ),
    ],
)
def test_every_setting_is_checked_before_the_first_request(
    run, sec, source, gemini, monkeypatch, capsys, argv, name, value, expected
):
    monkeypatch.setenv(name, value)

    assert run(*argv) == 2

    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith(f"signals-update: {expected}")
    assert "secret" not in line
    assert asked_nothing(sec, source, gemini)


def test_an_unreadable_key_file_is_found_before_the_first_request(
    run, sec, source, gemini, monkeypatch, tmp_path, capsys
):
    key = tmp_path / "key.json"
    key.write_text("not json")
    monkeypatch.setenv("STOCK_AGENT_MODEL", "google-cloud:gemini-agent")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(key))

    assert run() == 2

    [line] = capsys.readouterr().err.splitlines()
    assert "is not a valid service account key" in line
    assert asked_nothing(sec, source, gemini)


def test_a_database_that_refuses_the_schema_is_a_setup_problem(
    run, sec, source, gemini, empty_database, capsys
):
    with psycopg.connect(empty_database) as conn:
        conn.execute("CREATE VIEW companies AS SELECT 1::bigint AS cik")
    try:
        assert run() == 2
    finally:
        with psycopg.connect(empty_database) as conn:
            conn.execute("DROP VIEW companies")

    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("signals-update: the database refused the schema (")
    assert asked_nothing(sec, source, gemini)


def test_the_later_steps_run_on_what_is_stored_when_the_sec_is_down(
    run, sec, source, empty_database, capsys
):
    source.answers["NVDA 2027Q3"] = no_transcript("NVDA", "2027Q3")
    assert run() == 0
    source.answers.clear()
    capsys.readouterr()
    sec.serve(COMPANY_TICKERS_URL, "down", status=503)

    assert run(now=NOW + timedelta(hours=4)) == 1

    captured = capsys.readouterr()
    [line] = captured.err.splitlines()
    assert line.startswith("signals-update: ")
    assert line.endswith("for its tickers file, so nothing was ingested")
    assert "2027Q3" in reading_times(empty_database)
    assert captured.out.splitlines()[-1].startswith("NVDA 2027Q3: read in time; ")


def test_calls_are_read_after_the_transcript_source_refuses_the_key(
    run, source, empty_database, capsys
):
    assert run("--limit", "1") == 0
    capsys.readouterr()
    with psycopg.connect(empty_database) as conn:
        conn.execute("DELETE FROM earnings.eps_results")
        conn.execute("DELETE FROM earnings.source_requests")
    text = f"the parameter apikey is invalid or missing: {KEY}"
    source.answers["NVDA EPS"] = message("Error Message", text)

    assert run() == 2

    captured = capsys.readouterr()
    assert captured.err == (
        "signals-update: Alpha Vantage rejected the API key; check ALPHA_VANTAGE_KEY\n"
    )
    assert "2027Q2" in reading_times(empty_database)


def test_a_refused_reading_keeps_what_was_stored_and_leaves_the_call_ready(run, gemini, capsys):
    gemini.answers = [ModelHTTPError(400, "test")]

    assert run() == 1

    captured = capsys.readouterr()
    assert all(line.startswith("signals-update: ") for line in captured.err.splitlines())
    assert captured.out.splitlines()[-1] == (
        f"NVDA 2027Q3: ready to read; in time until {UNTIL}; transcript found within 5 hours"
    )


def test_a_call_whose_deadline_passes_during_the_run_is_still_listed(run, source, capsys):
    source.answers["NVDA 2027Q3"] = no_transcript("NVDA", "2027Q3")
    moments = iter([DEADLINE - timedelta(minutes=1)])

    assert run(clock=lambda: next(moments, DEADLINE + timedelta(minutes=1))) == 0

    assert capsys.readouterr().out.splitlines()[-1] == (
        f"NVDA 2027Q3: waits for its transcript, not there yet; too late since {UNTIL}"
    )


def test_a_reading_stored_at_the_deadline_is_not_in_time(run, capsys):
    moments = iter([DEADLINE - timedelta(minutes=1)])

    assert run(clock=lambda: next(moments, DEADLINE)) == 0

    assert (
        capsys.readouterr().out.splitlines()[-1].startswith("NVDA 2027Q3: read, but not in time; ")
    )


def test_without_a_new_call_the_end_says_so(run, capsys):
    assert run(now=DEADLINE) == 0

    assert capsys.readouterr().out.splitlines()[-1] == (
        "No new calls: none that was announced can still be read in time."
    )


def test_a_transcript_found_after_the_deadline_still_says_how_long_it_took(run, source, capsys):
    source.answers["NVDA 2027Q3"] = no_transcript("NVDA", "2027Q3")
    assert run(now=NOW) == 0
    source.answers.clear()
    capsys.readouterr()

    assert run(now=ANNOUNCED + timedelta(hours=74, minutes=30)) == 0

    late = "NVDA 2027Q3: transcript found within 75 hours, after its deadline"
    out = capsys.readouterr().out.splitlines()
    assert out[-2:] == [
        late,
        "No new calls: none that was announced can still be read in time.",
    ]
    # The other transcripts were found by the first run.
    assert len([line for line in out if "transcript found" in line]) == 1

    assert run(now=ANNOUNCED + timedelta(hours=80)) == 0
    assert late not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        (message("Error Message", "Invalid API call."), "the last request failed"),
        (httpx.Response(503), "the last request failed"),
    ],
    ids=["refused", "503"],
)
def test_a_failed_request_is_not_called_not_asked_for(run, source, capsys, answer, state):
    source.answers["NVDA 2027Q3"] = answer

    assert run() == 1

    waits = f"NVDA 2027Q3: waits for its transcript, {state}; in time until {UNTIL}"
    assert capsys.readouterr().out.splitlines()[-1] == waits

    source.answers["NVDA 2027Q3"] = no_transcript("NVDA", "2027Q3")
    assert run(now=NOW + timedelta(hours=3)) == 0
    assert "waits for its transcript, not there yet" in capsys.readouterr().out


def test_a_transcript_is_told_of_for_60_days_and_then_only_counted(run, source, capsys):
    def told(now: datetime) -> list[str]:
        assert run(now=now) == 0
        return [line for line in capsys.readouterr().out.splitlines() if " found " in line]

    source.answers["NVDA 2027Q3"] = no_transcript("NVDA", "2027Q3")
    # The second quarter was announced on 2026-08-26, 83 days before the third.
    assert told(ANNOUNCED + timedelta(days=32)) == [
        "1 transcript found of calls announced over 60 days ago"
    ]
    source.answers.clear()

    assert told(ANNOUNCED + timedelta(days=35)) == [
        "NVDA 2027Q3: transcript found within 840 hours, after its deadline"
    ]


def test_a_request_that_fails_after_an_answered_one_is_what_is_told(run, source, capsys):
    source.answers["NVDA 2027Q3"] = no_transcript("NVDA", "2027Q3")
    assert run() == 0
    source.answers["NVDA 2027Q3"] = httpx.Response(503)
    capsys.readouterr()

    assert run(now=NOW + timedelta(hours=3)) == 1

    assert "waits for its transcript, the last request failed; " in capsys.readouterr().out


@pytest.mark.parametrize("now", [NOW, DEADLINE], ids=["before", "after"])
def test_a_quarter_dated_by_its_10_q_has_no_line(run, sec, empty_database, capsys, now):
    """Its deadline is not known, nor how long after the news its transcript came."""
    sec.companies[NVDA][1].pop()
    sec.add_filing(NVDA, "10-Q", "2026-11-17", report="2026-10-25")

    assert run(now=now) == 0

    out = capsys.readouterr().out
    assert "2027Q3 (no release, dated by its 10-Q)" in out
    assert out.splitlines()[-1].startswith("No new calls: ")
    assert "2027Q3: transcript found" not in out


def test_a_transcript_the_days_requests_do_not_reach_is_not_asked_for_yet(
    run, empty_database, capsys
):
    with psycopg.connect(empty_database) as conn:
        store.apply_schema(conn)
        store.add_company(conn, Company(cik=AMD, ticker="AMD", name="AMD (made up)"))
        for _ in range(25):
            store.log_request(conn, AMD, "2025Q1", NOW, answered=True)

    assert run() == 0

    assert "waits for its transcript, not asked for yet; " in capsys.readouterr().out


def add_older_quarter(sec) -> None:
    sec.add_release(NVDA, "2026-05-20", "First quarter.")
    sec.add_filing(NVDA, "10-Q", "2026-05-20", report="2026-04-26")


def refuse_second_quarter(sec) -> None:
    [accession] = [
        row["accessionNumber"]
        for row in sec.companies[NVDA][1]
        if row["form"] == "8-K" and row["filingDate"] == "2026-08-26"
    ]
    sec.serve(f"{sec.folder(NVDA, accession)}{accession}-index.htm", "down", status=503)


def test_a_call_waits_when_storing_the_announcement_before_it_failed(run, sec, gemini, capsys):
    add_older_quarter(sec)
    refuse_second_quarter(sec)

    assert run() == 1

    assert not [prompt for prompt in gemini.requests if "Third quarter." in prompt]
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"NVDA 2027Q3: waits for the 2027Q2 announcement; in time until {UNTIL}"
        "; transcript found within 5 hours"
    )


def test_a_call_read_without_its_previous_one_says_so(run, sec, capsys):
    # Nothing older is stored, so nothing in the store shows that one is missing.
    refuse_second_quarter(sec)

    assert run() == 1

    assert capsys.readouterr().out.splitlines()[-1] == (
        "NVDA 2027Q3: read in time, without the previous call; transcript found within 5 hours"
    )


def announce_new(
    database: str, cik: int, ticker: str, at: datetime, quarter: str = "2026Q4"
) -> None:
    with psycopg.connect(database) as conn:
        store.apply_schema(conn)
        store.add_company(conn, Company(cik=cik, ticker=ticker, name=f"{ticker} (made up)"))
        store.save_announcement(
            conn,
            cik,
            Announcement(
                ticker=ticker,
                fiscal_quarter=quarter,
                period_end=at.date() - timedelta(days=20),
                announced_at=at,
                accession_number=f"{cik:010d}-26-000099",
                release_text="Results (made up).",
            ),
        )


def test_new_calls_are_listed_by_deadline_and_only_for_the_groups(run, empty_database, capsys):
    now = datetime(2026, 11, 18, 14, tzinfo=UTC)
    # Entered a day later than NVDA, and listed before it by name.
    announce_new(empty_database, 777, "ADI", now - timedelta(hours=1))
    announce_new(empty_database, 778, "AAPL", now - timedelta(hours=1))

    assert run(now=now) == 0

    lines = capsys.readouterr().out.splitlines()
    assert [line.split(":")[0] for line in lines[-2:]] == ["NVDA 2027Q3", "ADI 2026Q4"]
    assert not [line for line in lines if line.startswith("AAPL")]


def test_new_calls_that_cannot_be_listed_fail_the_run(run, monkeypatch, capsys):
    def refuse(*args):
        raise psycopg.errors.InsufficientPrivilege("permission denied for table announcements")

    monkeypatch.setattr(update, "stored_calls", refuse)

    assert run() == 1

    assert capsys.readouterr().err == (
        "signals-update: the database could not list the new calls "
        "(permission denied for table announcements)\n"
    )


def test_no_word_of_a_transcript_and_no_key_is_printed(run, capsys):
    assert run() == 0

    captured = capsys.readouterr()
    for secret in ("Thank you for joining", KEY, "test-key"):
        assert secret not in captured.out + captured.err


def test_a_backup_is_made_before_the_other_work_when_the_newest_is_too_old(
    run, sec, source, backups, capsys
):
    assert run() == 0
    assert run(now=NOW + timedelta(hours=20), backed_up=False) == 0
    assert [path.name for path in backups.iterdir()] == [backup_name(NOW)]
    capsys.readouterr()

    def asked_first(request: httpx.Request) -> httpx.Response:
        assert (backups / backup_name(later)).is_file()
        return respond(request)

    respond, later = sec.__call__, NOW + timedelta(hours=20, minutes=1)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(type(sec), "__call__", lambda self, request: asked_first(request))
        assert run(now=later, backed_up=False) == 0

    assert sec.requests
    captured = capsys.readouterr()
    assert re.match(r"Backed up \d+ tables, ", captured.out)
    # The stand-in, of the same day.
    assert captured.err == (
        f"signals-update: old backups that cannot be read were kept: {backup_name(NOW)}\n"
    )


@pytest.mark.parametrize(
    ("setting", "path", "expected"),
    [
        ("", None, "backup: BACKUP_DIR is not set"),
        ("/missing", None, "backup: BACKUP_DIR: there is no folder /missing"),
        ("~nosuchuser/x", None, "backup: BACKUP_DIR: ~nosuchuser/x names a user without a home"),
        (None, "/missing", "backup: docker was not found on the PATH"),
    ],
    ids=["not-set", "no-folder", "no-such-user", "no-docker"],
)
def test_a_failed_backup_fails_the_run_but_does_not_stop_it(
    run, empty_database, backups, monkeypatch, capsys, setting, path, expected
):
    if setting is not None:
        monkeypatch.setenv("BACKUP_DIR", setting)
    if path is not None:
        monkeypatch.setenv("PATH", path)

    # Tables first: a database without any has nothing to back up.
    with psycopg.connect(empty_database) as conn:
        store.apply_schema(conn)

    assert run(backed_up=False) == 1

    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith(f"signals-update: {expected}")
    assert "2027Q3" in reading_times(empty_database)
    assert list(backups.iterdir()) == []


def test_a_dry_run_makes_no_backup_and_says_when_one_is_due(run, backups, capsys):
    (backups / backup_name(NOW)).write_bytes(b"old")

    assert run("--dry-run", now=NOW + timedelta(hours=21), backed_up=False) == 0

    assert capsys.readouterr().out.splitlines()[0] == (
        "Would make a backup: the newest is from 2026-11-18 02:20 UTC."
    )
    (backups / backup_name(NOW)).unlink()

    assert run("--dry-run", backed_up=False) == 0

    assert capsys.readouterr().out.splitlines()[0] == "Would make a backup: there is none yet."
    assert list(backups.iterdir()) == []


def test_a_dry_run_says_that_a_backup_would_fail(run, monkeypatch, capsys):
    monkeypatch.delenv("BACKUP_DIR")

    assert run("--dry-run") == 1

    assert "BACKUP_DIR is not set" in capsys.readouterr().err


def test_a_backup_dated_in_the_future_does_not_stand_in_for_todays(run, backups, capsys):
    assert run() == 0
    (backups / backup_name(NOW)).unlink()
    future = backup_name(NOW + timedelta(days=1500))
    (backups / future).write_bytes(b"old")
    capsys.readouterr()

    assert run(backed_up=False) == 0

    assert sorted(path.name for path in backups.iterdir()) == [backup_name(NOW), future]
    assert capsys.readouterr().err == (
        f"signals-update: ignored, because dated in the future: {future}\n"
    )


def readings_made(database: str) -> dict[str, int]:
    with psycopg.connect(database) as conn:
        return {
            quarter: len(made)
            for (_, quarter), made in store.call_reading_log(conn, ["NVDA"]).items()
        }


def test_a_transcript_held_after_it_was_used_has_the_next_call_read_again_once_each_time(
    run, source, gemini, empty_database, monkeypatch, capsys
):
    source.answers["NVDA 2027Q2"] = transcript_answer("NVDA", "2027Q2", OTHER_CALL)
    # As a version without the rule stored and read it.
    with monkeypatch.context() as before:
        before.setattr(store, "RULE", 0)
        before.setattr(store, "RULES", {0: date(2026, 12, 25)})
        before.setattr(store, "judge", lambda texts, _: [Verdict(None)] * len(texts))
        assert run() == 0
    assert readings_made(empty_database) == {"2027Q2": 1, "2027Q3": 1}

    held_at = NOW + timedelta(hours=1)
    assert run(now=held_at) == 0

    [again] = gemini.requests
    assert "2027Q3" in again
    assert OTHER_CALL not in again
    assert reading_times(empty_database)["2027Q3"] == held_at

    # The right one is still missing, and nothing is paid for.
    assert run(now=NOW + timedelta(hours=2)) == 0
    assert gemini.requests == []

    source.answers.clear()
    right = NOW + timedelta(days=3)
    assert run(now=right) == 0
    assert "NVDA 2027Q2" in source.asked
    assert len(gemini.requests) == 2
    assert reading_times(empty_database) == {"2027Q2": right, "2027Q3": right}

    assert run(now=right + timedelta(hours=1)) == 0
    assert gemini.requests == []
    # Nothing was overwritten.
    assert readings_made(empty_database) == {"2027Q2": 2, "2027Q3": 3}


def test_a_right_transcript_that_comes_in_the_run_that_finds_the_hold_costs_one_reading(
    run, source, gemini, empty_database, monkeypatch
):
    source.answers["NVDA 2027Q2"] = transcript_answer("NVDA", "2027Q2", OTHER_CALL)
    with monkeypatch.context() as before:
        before.setattr(store, "RULE", 0)
        before.setattr(store, "RULES", {0: date(2026, 12, 25)})
        before.setattr(store, "judge", lambda texts, _: [Verdict(None)] * len(texts))
        assert run() == 0
    source.answers.clear()

    assert run(now=NOW + timedelta(days=3)) == 0

    assert readings_made(empty_database) == {"2027Q2": 2, "2027Q3": 2}


def test_a_new_call_says_that_its_transcript_is_used_but_doubtful(run, monkeypatch, capsys):
    doubtful = Verdict(None, Doubt.NO_CLOSING_WORDS)
    monkeypatch.setattr(store, "judge", lambda texts, _: [doubtful for _ in texts])

    assert run() == 0

    last = capsys.readouterr().out.splitlines()[-1]
    assert last.startswith("NVDA 2027Q3: read in time; ")
    assert last.endswith(
        "; used, but look at the transcript: the transcript may be cut off, as it has no closing "
        "words at its end"
    )


def test_a_new_call_says_that_its_transcript_is_held_and_is_read_once_the_right_one_comes(
    run, source, empty_database, capsys
):
    source.answers["NVDA 2027Q3"] = transcript_answer("NVDA", "2027Q3", OTHER_CALL)

    assert run() == 0

    out = capsys.readouterr().out
    assert "; held and not used: NVDA 2027Q3 (the source sent another call's transcript" in out
    assert out.splitlines()[-1] == (
        "NVDA 2027Q3: held: the source sent another call's transcript, as it calls itself a "
        f"post-earnings or follow-up call; the source is asked again; in time until {UNTIL}"
    )
    assert "2027Q3" not in reading_times(empty_database)

    source.answers.clear()
    assert run(now=NOW + timedelta(hours=3)) == 0
    assert reading_times(empty_database)["2027Q3"] == NOW + timedelta(hours=3)


def test_a_new_call_read_with_a_held_previous_transcript_says_so(run, source, empty_database):
    source.answers["NVDA 2027Q2"] = transcript_answer("NVDA", "2027Q2", OTHER_CALL)
    assert run() == 0
    with psycopg.connect(empty_database) as conn:
        change_log(
            conn,
            "UPDATE earnings.call_reading_log "
            """SET reading = reading || '{"had_previous_call": true}'""",
        )
        [line] = update._new_calls(conn, NOW, NOW)

    assert line.startswith(
        "NVDA 2027Q3: read with a held transcript as the previous call, so it is read "
        f"again; in time until {UNTIL}"
    )


def test_a_run_says_when_it_looked_and_a_later_dry_run_that_this_was_long_ago(run, capsys):
    assert run() == 0
    looked = "2026-11-17 21:20 US Eastern (2026-11-18 10:20 Taiwan)"
    lines = capsys.readouterr().out.splitlines()
    at = lines.index(f"Announcements were last looked for on {looked}.")
    assert lines[at + 1 :][:1] == [
        "Warning: no share prices are stored; run `uv run stock-ingest-prices`.",
    ]

    assert run("--dry-run", now=NOW + timedelta(hours=25)) == 0

    assert (
        f"Warning: announcements were last looked for on {looked}, more than 24 hours ago, so new "
        "ones may be missing."
    ) in capsys.readouterr().out.splitlines()


def changes(capsys) -> list[str]:
    return [line for line in capsys.readouterr().out.splitlines() if " changed" in line]


def test_what_a_source_changed_since_the_run_before_is_listed_once(run, empty_database, capsys):
    assert run() == 0
    assert changes(capsys) == []
    with psycopg.connect(empty_database) as conn:
        # Whichever command stored them.
        conn.execute("UPDATE earnings.eps_results SET reported_eps = 7.5")
        conn.execute(
            "UPDATE earnings.announcements SET announced_at = announced_at + interval '1 hour'"
            " WHERE fiscal_quarter = '2027Q3'"
        )
        periods = conn.execute("SELECT period_end FROM earnings.eps_results").fetchall()
    assert periods

    # A dry run lists them and leaves them for the next run.
    for argv in (["--dry-run"], []):
        assert run(*argv, now=NOW + timedelta(hours=1)) == 0
        lines = changes(capsys)
        assert (
            "NVDA 2027Q3: the time of the announcement changed: was 2026-11-17 16:20 US Eastern "
            "(2026-11-18 05:20 Taiwan), now 2026-11-17 17:20 US Eastern (2026-11-18 06:20 Taiwan)"
        ) in lines
        assert len([line for line in lines if "now 7.5 against an estimate of" in line]) == len(
            periods
        )

    assert run(now=NOW + timedelta(hours=2)) == 0
    assert [line for line in changes(capsys) if "now 7.5" in line] == []


def test_a_run_says_in_one_line_which_new_eps_pairs_are_not_on_one_basis(run, capsys):
    for argv in ([], ["--dry-run"]):
        assert run(*argv) == 0
        lines = [line for line in capsys.readouterr().out.splitlines() if "EPS and est" in line]
        assert lines == [
            "Reported EPS and estimate of the last 100 days: 0 of 1 on the same basis; 0 "
            "on different bases; 1 with a basis not shown: NVDA 2027Q3."
        ]


def test_a_change_during_the_first_run_is_listed(run, empty_database, capsys):
    # Stored by another command before, with another release.
    announce_new(empty_database, NVDA, "NVDA", ANNOUNCED - timedelta(hours=2), "2027Q3")

    assert run() == 0

    [line] = [line for line in changes(capsys) if "NVDA 2027Q3" in line]
    assert "now 2026-11-17 16:20 US Eastern" in line
