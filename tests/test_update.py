"""Seam: signals-update against a fake SEC, Alpha Vantage and Gemini. Every Company's words and
numbers are made up."""

# The imported fixtures are used by name only.
# ruff: noqa: F401, F811

from datetime import UTC, datetime, timedelta

import httpx
import psycopg
import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.function import FunctionModel
from test_announcement_ingestion import AMD, FakeSec, sec
from test_call_ingestion import (
    KEY,
    FakeAlphaVantage,
    message,
    no_transcript,
    source,
)
from test_reading import FakeGemini, found

from earnings_signals import store, update
from earnings_signals.reading import reader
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
def run(empty_database, sec, source, gemini, monkeypatch):
    """Run the command with only NVDA and AMD in the groups."""
    listed = {"validation": ["NVDA", "AMD"], "watch": []}
    for module in ("announcement_ingestion", "call_ingestion", "update"):
        monkeypatch.setattr(f"earnings_signals.{module}.companies", listed.__getitem__)
    sec.add_company(AMD, "AMD")
    sec.add_filing(AMD, "10-Q", "2026-08-05", report="2026-06-30")

    async def sleep(seconds: float) -> None: ...

    def run(*argv: str, now: datetime = NOW, clock=None) -> int:
        source.new_run()
        sec.requests.clear()
        gemini.requests.clear()
        with reader.override(model=FunctionModel(gemini.respond)):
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
        return store.reading_times(conn, "NVDA")


def asked_nothing(sec: FakeSec, source: FakeAlphaVantage, gemini: FakeGemini) -> bool:
    return not (sec.requests or source.asked or gemini.requests)


def test_one_run_takes_a_new_announcement_to_a_reading_in_time(run, empty_database, source, capsys):
    assert run() == 0

    assert source.asked[:2] == ["NVDA 2027Q3", "NVDA 2027Q2"]
    assert reading_times(empty_database)["2027Q3"] == NOW
    captured = capsys.readouterr()
    assert captured.err == ""
    lines = captured.out.splitlines()
    assert lines[0] == "NVDA: stored 2027Q3, 2027Q2"
    # The cost is known before the first call is read.
    [estimate] = [i for i, line in enumerate(lines) if line.startswith("About ")]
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
    assert lines[0] == "Would ask the SEC for new announcements of 2 Companies."
    asked = len(before["source_requests"])
    assert asked
    assert lines[1] == (
        f"Would ask Alpha Vantage for 1 of 1 missing items, with {25 - asked} of today's requests "
        "left: NVDA: 2027Q3 transcript"
    )
    assert [line for line in lines if line.startswith("Would read ")]
    assert lines[-1] == (
        f"NVDA 2027Q3: waits for its transcript, not there yet; in time until {UNTIL}"
    )


def _rows(database: str) -> dict[str, list]:
    with psycopg.connect(database) as conn:
        return {
            table: conn.execute(f"SELECT * FROM earnings.{table} ORDER BY 1, 2").fetchall()  # type: ignore[arg-type]
            for table in ("announcements", "transcripts", "source_requests", "readings")
        }


def test_a_dry_run_on_an_empty_database_creates_nothing(
    run, sec, source, gemini, empty_database, capsys
):
    assert run("--dry-run") == 0

    assert asked_nothing(sec, source, gemini)
    assert capsys.readouterr().out == (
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
