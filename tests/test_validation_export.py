"""signals-export on made-up calls and prices: what its files hold, and that they alone give the
report's result again. The script in the export runs as a stranger would run it."""

import csv
import hashlib
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb
from signals_fixtures import as_before_the_logs, change_log
from test_validation import (
    CHIPS,
    CIKS,
    MONDAYS,
    SOFTWARE,
    Market,
    error_line,
    improvement,
    latest_report,
    newly_avoided_weeks,
    result,
    save_call,
)

from earnings_signals import returns, signals, store, validation, validation_export
from earnings_signals import validation_recompute as recompute
from earnings_signals.signals import Guidance
from earnings_signals.validation_report import Rule

FILES = {
    "calls.csv",
    "peer_returns.csv",
    "result.csv",
    "group.csv",
    "reading_log.csv",
    "DESCRIPTION.txt",
    "recompute.py",
    "SHA256SUMS",
}
EXPORTED_AT = datetime(2026, 12, 26, 12, tzinfo=UTC)
READ_AT = datetime(2026, 12, 20, 12, tzinfo=UTC)


@pytest.fixture
def conn(empty_database):
    with psycopg.connect(empty_database, autocommit=True) as conn:
        store.apply_schema(conn)
        yield conn


@pytest.fixture
def exported_on(monkeypatch) -> Callable[[datetime], None]:
    def set_time(moment: datetime) -> None:
        monkeypatch.setattr(validation_export, "_now", lambda: moment)

    set_time(EXPORTED_AT)
    return set_time


@pytest.fixture
def validated(conn, exported_on, capsys) -> psycopg.Connection:
    """Fifteen kept calls, ten of them flagged and with a move of its own for each week, so that
    the intervals have a width; five the baseline avoids, and one that is Overlap."""
    market = Market(conn, last=date(2026, 5, 12))
    newly_avoided_weeks(market, ["0.98", "0.95", "1.01", "0.97", "0.99"])
    market.announce(
        CHIPS[9], MONDAYS[2], eps="0.90", guidance=Guidance.LOWERED, flagged=True, read_at=READ_AT
    )
    # Without EPS, and one Peer without a price it needs.
    market.announce(CHIPS[10], MONDAYS[3], eps=None, read_at=READ_AT)
    market.missing.add((CHIPS[20], date(2026, 4, 28)))
    market.save_prices()
    assert validation.main([]) == 0
    capsys.readouterr()
    return conn


def save_newer_report(conn: psycopg.Connection, report: dict[str, Any]) -> None:
    """Dated by the newest one: the server's clock can be behind the one that dated that."""
    conn.execute(
        "INSERT INTO earnings.validation_reports"
        " SELECT max(created_at) + interval '1 second', %s FROM earnings.validation_reports",
        (Jsonb(report),),
    )


def rows(folder: Path, name: str) -> list[dict[str, str]]:
    with (folder / name).open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def run_script(folder: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Isolated and without site-packages, so an import from outside the standard library fails."""
    return subprocess.run(
        [sys.executable, "-I", "-S", str(folder / "recompute.py"), *arguments],
        capture_output=True,
        text=True,
    )


def replace_in(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))


def renew_hash(folder: Path, name: str) -> None:
    """What somebody does who changes a file and covers it up."""
    lines = (folder / "SHA256SUMS").read_text().splitlines()
    digest = hashlib.sha256((folder / name).read_bytes()).hexdigest()
    changed = [f"{digest}  {name}" if line.endswith(f"  {name}") else line for line in lines]
    (folder / "SHA256SUMS").write_text("\n".join(changed) + "\n")


def test_the_files_alone_give_the_reports_result_again(validated, tmp_path):
    folder = tmp_path / "new" / "export"

    assert validation_export.main([str(folder)]) == 0

    assert {path.name for path in folder.iterdir()} == FILES
    report = latest_report(validated)
    again = recompute.recompute(folder)
    for rule in Rule:
        expected = result(report, rule)
        found = again[rule.value]
        assert (found["avoided"], found["kept"]) == (expected.avoided, expected.kept)
        assert found["spread"] == pytest.approx(expected.spread, abs=1e-9)
        assert (found["spread_low"], found["spread_high"]) == pytest.approx(
            (expected.spread_low, expected.spread_high), abs=1e-9
        )
    main = improvement(report)
    assert main.low is not None and main.high is not None and main.low < main.high
    assert again["improvement"] == pytest.approx(
        {
            "newly_avoided": 10,
            "spread_change": main.spread_change,
            "low": main.low,
            "high": main.high,
        },
        abs=1e-9,
    )
    increment = report.increment
    assert increment is not None and increment.low is not None
    assert (increment.flagged, increment.overlap) == (10, 1)
    assert again["increment"] == pytest.approx(increment.model_dump(), abs=1e-9)

    script = run_script(folder)
    assert (script.returncode, script.stderr) == (0, "")
    assert script.stdout.splitlines()[-1].startswith("All the same")


def test_under_the_minimum_sample_the_script_gives_no_interval_either(conn, tmp_path, exported_on):
    """Ten flagged calls in five weeks would do, but only four are not flagged."""
    market = Market(conn, last=date(2026, 5, 12))
    for week, monday in enumerate(MONDAYS):
        market.announce(SOFTWARE[week], monday, flagged=True)
        market.announce(SOFTWARE[week + 5], monday, flagged=True)
        if week:
            market.announce(SOFTWARE[week + 10], monday)
            market.step(SOFTWARE[week + 10], monday + timedelta(days=2), "1.02")
    market.save_prices()
    assert validation.main([]) == 0

    assert validation_export.main([str(tmp_path / "export")]) == 0

    assert run_script(tmp_path / "export").returncode == 0
    [low] = [
        row["value"]
        for row in rows(tmp_path / "export", "result.csv")
        if (row["part"], row["figure"]) == ("increment", "low")
    ]
    assert low == ""


def test_the_script_has_the_limits_of_the_validation():
    assert (
        recompute.MIN_CALLS_PER_SIDE,
        recompute.MIN_WEEKS,
        recompute.MIN_NEWLY_AVOIDED,
        recompute.MIN_NEWLY_AVOIDED_WEEKS,
        recompute.MAX_SKIPPED_SHARE,
        recompute.BASELINE_NEGATIVES,
        recompute.FLAG_SCORE,
    ) == (
        returns.MIN_CALLS_PER_SIDE,
        returns.MIN_WEEKS,
        returns.MIN_NEWLY_AVOIDED,
        returns.MIN_NEWLY_AVOIDED_WEEKS,
        returns.MAX_SKIPPED_SHARE,
        validation.BASELINE_NEGATIVES,
        signals.FLAG_SCORE,
    )


def test_each_call_names_its_company_release_days_inputs_and_reading(validated, tmp_path):
    folder = tmp_path / "export"
    assert validation_export.main([str(folder)]) == 0

    [call] = [row for row in rows(folder, "calls.csv") if row["ticker"] == CHIPS[9]]
    # Of its 24 Peers one has no price, one fell 4% in the same days and the others stayed.
    assert float(call.pop("own_percent")) == 0
    assert float(call.pop("peers_mean_percent")) == pytest.approx(-4 / 23)
    assert float(call.pop("relative_percent")) == pytest.approx(4 / 23)
    assert float(call.pop("reaction_vs_peers_percent")) == 0
    assert call == {
        "ticker": CHIPS[9],
        "cik": str(CIKS[CHIPS[9]]),
        "fiscal_quarter": "2026Q2",
        "accession_number": "0000000001-26-000001",
        "announced_at": "2026-04-20T20:30:00+00:00",
        "announced_on": "2026-04-20",
        "entry_day": "2026-04-21",
        "exit_day": "2026-04-28",
        "eps_basis": "non_gaap",
        "eps_reported": "0.90",
        "eps_outlook_low": "1.00",
        "outlook_accession_number": "0000000001-26-000001",
        "eps_not_known": "",
        "release_guidance": "lowered",
        "baseline_avoids": "true",
        "caution_score": "2",
        "flagged": "true",
        "read_at": "2026-12-20T12:00:00+00:00",
        "in_time": "false",
        "migrated": "false",
    }
    peers = [row for row in rows(folder, "peer_returns.csv") if row["ticker"] == CHIPS[9]]
    # CHIPS[20] has no price on the exit day, so it was not used.
    assert {row["peer_ticker"] for row in peers} == {*CHIPS} - {CHIPS[9], CHIPS[20]}
    [fallen] = [row for row in peers if row["peer_ticker"] == CHIPS[2]]
    assert (fallen["fiscal_quarter"], fallen["peer_cik"]) == ("2026Q2", str(CIKS[CHIPS[2]]))
    assert float(fallen["percent"]) == pytest.approx(-4)


def test_every_column_is_described_and_the_limits_of_the_hashes_are_said(validated, tmp_path):
    folder = tmp_path / "export"
    assert validation_export.main([str(folder)]) == 0

    described = (folder / "DESCRIPTION.txt").read_text()
    for name in ("calls.csv", "peer_returns.csv", "result.csv", "reading_log.csv"):
        with (folder / name).open() as file:
            columns = file.readline().strip().split(",")
        section = described.split(f"\n{name}\n")[1].split("\n\n")[0]
        assert [line.split(":")[0].strip() for line in section.splitlines()] == columns
    for note in latest_report(validated).notes:
        assert f"\n- {note}\n" in described
    words = " ".join(described.split())
    assert "can rewrite rows and hashes together" in words
    assert "an earlier export kept elsewhere" in words
    assert "Only an earlier copy of SHA256SUMS or of the export proves these." in words


def test_no_word_of_a_call_and_no_price_is_in_the_export(validated, tmp_path):
    secret = "Our made-up customers asked for more time."
    change_log(
        validated,
        "UPDATE earnings.call_reading_log SET reading ="
        " jsonb_set(reading, '{signals,0,evidence,0,quote}', %s) WHERE cik = %s",
        (Jsonb(secret), CIKS[CHIPS[9]]),
    )
    prices = {
        str(value)
        for row in validated.execute(
            "SELECT share_price, adjusted_close FROM share_prices"
        ).fetchall()
        for value in row
        # 100 is also a part of other figures; the shares that moved have telling ones.
        if value != 100
    }
    folder = tmp_path / "export"
    assert validation_export.main([str(folder)]) == 0

    cells = {
        cell
        for name in FILES
        if name.endswith(".csv")
        for row in rows(folder, name)
        for cell in row.values()
    }
    assert prices and not prices & cells
    everything = "".join(path.read_text() for path in folder.iterdir())
    assert secret not in everything
    assert "Made up." not in everything


def test_a_changed_digit_is_found_by_the_hash_and_by_the_arithmetic(validated, tmp_path):
    folder = tmp_path / "export"
    assert validation_export.main([str(folder)]) == 0
    peer = rows(folder, "peer_returns.csv")[0]
    line = ",".join(peer.values())
    replace_in(folder / "peer_returns.csv", line, line.rsplit(",", 1)[0] + ",7.5")

    found = run_script(folder)
    assert found.returncode == 1
    assert "peer_returns.csv is not the file SHA256SUMS names" in found.stdout

    renew_hash(folder, "peer_returns.csv")
    hidden = run_script(folder)
    assert hidden.returncode == 1
    assert "SHA256SUMS" not in hidden.stdout
    assert f"{peer['ticker']} 2026Q2: peers_mean_percent" in hidden.stdout


@pytest.mark.parametrize(
    ("column", "value", "words"),
    [
        ("eps_reported", "9.99", "baseline_avoids"),
        ("eps_outlook_low", "0.90", "baseline_avoids"),
        ("eps_not_known", "share_split", "baseline_avoids"),
        ("caution_score", "0", "flagged"),
        ("read_at", "2026-04-20T21:00:00+00:00", "no reading in reading_log.csv"),
    ],
)
def test_an_input_that_does_not_fit_the_call_is_found(validated, tmp_path, column, value, words):
    folder = tmp_path / "export"
    assert validation_export.main([str(folder)]) == 0
    calls = rows(folder, "calls.csv")
    [call] = [row for row in calls if row["ticker"] == CHIPS[9]]
    call[column] = value
    # Lowered and no reaction: with the EPS beaten the numbers alone no longer warn.
    with (folder / "calls.csv").open("w", newline="") as file:
        writer = csv.DictWriter(file, list(call), lineterminator="\n")
        writer.writeheader()
        writer.writerows(calls)
    renew_hash(folder, "calls.csv")

    script = run_script(folder)

    assert script.returncode == 1
    assert f"{CHIPS[9]} 2026Q2: " in script.stdout
    assert words in script.stdout


def test_a_changed_result_is_found_even_with_a_new_hash(validated, tmp_path):
    folder = tmp_path / "export"
    assert validation_export.main([str(folder)]) == 0
    replace_in(folder / "result.csv", "increment,flagged,10", "increment,flagged,11")
    renew_hash(folder, "result.csv")

    script = run_script(folder)

    assert script.returncode == 1
    assert "increment flagged: the files give 10, result.csv says 11" in script.stdout


def test_a_missing_or_broken_file_is_one_line(validated, tmp_path):
    folder = tmp_path / "export"
    assert validation_export.main([str(folder)]) == 0
    (folder / "calls.csv").write_text("ticker\nNVDA\n")
    broken = run_script(folder)
    (folder / "SHA256SUMS").unlink()
    missing = run_script(folder)

    for script in (broken, missing):
        assert script.returncode == 2
        [line] = script.stderr.splitlines()
        assert line.startswith("recompute.py: the export cannot be read (")


@pytest.fixture
def two_exports(validated, exported_on, tmp_path) -> Callable[[], subprocess.CompletedProcess[str]]:
    """Exports now; the call makes one a day later and compares it with the first."""
    first, second = tmp_path / "first", tmp_path / "second"
    assert validation_export.main([str(first)]) == 0

    def compare() -> subprocess.CompletedProcess[str]:
        exported_on(EXPORTED_AT + timedelta(days=1))
        assert validation_export.main([str(second)]) == 0
        return run_script(second, str(first))

    return compare


ANOTHER_READING = """
    INSERT INTO earnings.call_reading_log (cik, fiscal_quarter, reading, read_at)
    SELECT cik, fiscal_quarter, reading, %s FROM earnings.call_reading_log WHERE cik = %s
"""


def test_a_reading_added_since_the_earlier_export_is_no_finding(validated, two_exports):
    later = EXPORTED_AT + timedelta(hours=1)
    validated.execute(ANOTHER_READING, (later, CIKS[CHIPS[9]]))

    script = two_exports()

    assert script.returncode == 0
    assert "1 reading added since the earlier export" in script.stdout


def test_a_reading_slipped_in_with_an_earlier_time_is_found(validated, two_exports):
    validated.execute(ANOTHER_READING, (READ_AT + timedelta(days=1), CIKS[CHIPS[9]]))

    script = two_exports()

    assert script.returncode == 1
    assert (
        f"call reading of CIK {CIKS[CHIPS[9]]}, 2026Q2, read at 2026-12-21T12:00:00+00:00: "
        "not in the earlier export, although it says it was read before that was made"
    ) in script.stdout


@pytest.mark.parametrize(
    ("statement", "words"),
    [
        (
            "UPDATE earnings.call_reading_log SET reading ="
            " jsonb_set(reading, '{signals,0,explanation}', '\"Changed.\"') WHERE cik = %s",
            "changed since the earlier export",
        ),
        (
            "UPDATE earnings.call_reading_log SET overwrote_instructions = 'x' WHERE cik = %s",
            "changed since the earlier export",
        ),
        (
            # The Company's other rows stay, and its call is measured from the newer reading.
            "DELETE FROM earnings.call_reading_log WHERE cik = %s AND read_at > '2026-12-20 13:00'",
            "in the earlier export and gone now",
        ),
    ],
)
def test_a_reading_changed_or_deleted_since_is_found(
    validated, exported_on, tmp_path, statement, words
):
    cik = CIKS[CHIPS[9]]
    if statement.startswith("DELETE"):
        validated.execute(ANOTHER_READING, (READ_AT + timedelta(days=1), cik))
    first, second = tmp_path / "first", tmp_path / "second"
    assert validation_export.main([str(first)]) == 0
    change_log(validated, statement, (cik,))
    assert validation_export.main([str(second)]) == 0

    script = run_script(second, str(first))

    assert script.returncode == 1
    assert words in script.stdout


def test_a_changed_earlier_export_is_no_witness(two_exports, tmp_path):
    replace_in(tmp_path / "first" / "reading_log.csv", "2026Q2", "2026Q1")

    script = two_exports()

    assert script.returncode == 1
    assert "earlier export: reading_log.csv is not the file SHA256SUMS names" in script.stdout


def test_a_directory_with_something_in_it_is_refused_and_left_alone(validated, tmp_path, capsys):
    (tmp_path / "note.txt").write_text("mine")

    assert validation_export.main([str(tmp_path)]) == 2
    assert validation_export.main([str(tmp_path / "note.txt")]) == 2

    lines = capsys.readouterr().err.splitlines()
    assert lines == [
        f"signals-export: {path} is not a new or empty directory"
        for path in (tmp_path, tmp_path / "note.txt")
    ]
    assert [path.name for path in tmp_path.iterdir()] == ["note.txt"]


def test_a_directory_git_would_track_is_refused_and_an_ignored_one_is_not(
    validated, tmp_path, monkeypatch, capsys
):
    repository = tmp_path / "repository"
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    (repository / ".gitignore").write_text("/local/\n*.csv\n")
    monkeypatch.chdir(repository)

    # Only its CSV files would be ignored, not the others.
    assert validation_export.main(["deep/export"]) == 2
    assert error_line(capsys) == (
        f"signals-export: git would track {repository.resolve()}/deep/export; choose a directory "
        "outside the repository or one that git ignores, such as local/"
    )
    assert not (repository / "deep").exists()

    # Its own path has no repository above it.
    (repository / "docs").mkdir()
    (tmp_path / "link").symlink_to(repository / "docs")
    assert validation_export.main([str(tmp_path / "link" / "export")]) == 2
    with monkeypatch.context() as without_git:
        without_git.setenv("PATH", "")
        assert validation_export.main(["local/export"]) == 2
    # As inside a git hook of another repository.
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    assert validation_export.main([str(repository / "local" / "export")]) == 0


def test_a_directory_that_cannot_be_written_fails_the_run(validated, tmp_path, capsys):
    closed = tmp_path / "closed"
    closed.mkdir(mode=0o500)

    assert validation_export.main([str(closed / "export")]) == 1

    assert error_line(capsys).startswith("signals-export: the export could not be written (")


def test_a_missing_database_url_is_a_setup_problem(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("DATABASE_URL")

    assert validation_export.main([str(tmp_path)]) == 2
    assert error_line(capsys).startswith("signals-export: DATABASE_URL is not set.")


def test_an_unreachable_database_is_a_setup_problem(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@localhost:1/stock")

    assert validation_export.main([str(tmp_path)]) == 2
    line = error_line(capsys)
    assert line.startswith("signals-export: cannot connect to the database at localhost:1 (")
    assert "secret" not in line


def test_missing_tables_are_a_setup_problem(empty_database, tmp_path, capsys):
    assert validation_export.main([str(tmp_path)]) == 2
    assert error_line(capsys).startswith("signals-export: the earnings tables do not exist yet")


def test_a_database_that_refuses_a_read_fails_the_run(validated, tmp_path, capsys):
    validated.execute("DROP TABLE earnings.release_reading_log")

    assert validation_export.main([str(tmp_path)]) == 1
    assert error_line(capsys).startswith("signals-export: the database failed (relation")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("stored", [None, {"calls": 3}])
def test_without_a_report_of_this_version_it_names_the_command_to_run(
    conn, tmp_path, capsys, stored
):
    if stored is not None:
        conn.execute("INSERT INTO earnings.validation_reports VALUES (now(), %s)", (Jsonb(stored),))

    assert validation_export.main([str(tmp_path)]) == 1
    assert error_line(capsys).endswith("run `uv run signals-validate` first")


def test_a_report_without_the_increment_names_the_command_to_run(validated, tmp_path, capsys):
    old = latest_report(validated).model_dump(mode="json", exclude={"increment"})
    save_newer_report(validated, old)

    assert validation_export.main([str(tmp_path)]) == 1
    assert error_line(capsys).endswith("run `uv run signals-validate` first")


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE earnings.announcements SET announced_at = announced_at + interval '1 day'"
        " WHERE cik = %s",
        "DELETE FROM earnings.announcements WHERE cik = %s",
    ],
)
def test_an_announcement_replaced_since_the_report_is_not_given_another_number(
    validated, tmp_path, capsys, statement
):
    validated.execute(statement, (CIKS[CHIPS[9]],))

    assert validation_export.main([str(tmp_path)]) == 1
    assert error_line(capsys) == (
        f"signals-export: the announcement of {CHIPS[9]} 2026Q2 changed after the newest "
        "Validation Report; run `uv run signals-validate` first"
    )


# The first has a measured call; the second is only a Peer.
@pytest.mark.parametrize("ticker", [CHIPS[9], CHIPS[24]])
def test_a_company_renamed_since_the_report_names_the_command_to_run(
    validated, tmp_path, capsys, ticker
):
    validated.execute("UPDATE companies SET ticker = 'RENAMED' WHERE ticker = %s", (ticker,))

    assert validation_export.main([str(tmp_path)]) == 1
    assert error_line(capsys) == (
        f"signals-export: no Company is stored as {ticker} any more, but the newest Validation "
        "Report names it; run `uv run signals-validate` first"
    )


def hold(conn: psycopg.Connection, ticker: str, quarter: str) -> None:
    """The transcript stored before the call was read turns out to be another call's."""
    save_call(conn, ticker, quarter, READ_AT - timedelta(days=1), wrong=True)


def replace_release(conn: psycopg.Connection, quarter: str) -> None:
    """Its Release Reading is of the one stored before."""
    change_log(
        conn,
        "UPDATE earnings.release_reading_log SET reading ="
        """ jsonb_set(reading, '{release_accession}', '"0000000001-26-000009"')"""
        " WHERE cik = %s AND fiscal_quarter = %s",
        (CIKS[CHIPS[9]], quarter),
    )


def read_differently(conn: psycopg.Connection, path: str, value: object) -> None:
    change_log(
        conn,
        "UPDATE earnings.call_reading_log SET reading = jsonb_set(reading, %s, %s) WHERE cik = %s",
        (path, Jsonb(value), CIKS[CHIPS[9]]),
    )


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda conn: hold(conn, CHIPS[9], "2026Q2"), id="held transcript"),
        pytest.param(lambda conn: hold(conn, CHIPS[9], "2026Q1"), id="held previous call"),
        pytest.param(
            lambda conn: conn.execute(
                ANOTHER_READING, (READ_AT - timedelta(days=1), CIKS[CHIPS[9]])
            ),
            id="another reading counts",
        ),
        pytest.param(lambda conn: read_differently(conn, "{signals}", []), id="other signals"),
        pytest.param(
            lambda conn: read_differently(conn, "{release_guidance}", "raised"),
            id="other guidance",
        ),
        pytest.param(
            lambda conn: change_log(
                conn, "DELETE FROM earnings.call_reading_log WHERE cik = %s", (CIKS[CHIPS[9]],)
            ),
            id="no reading",
        ),
        *(
            pytest.param(
                lambda conn, quarter=quarter: replace_release(conn, quarter),
                id=f"the release of {quarter} replaced",
            )
            for quarter in ("2026Q1", "2026Q2")
        ),
        pytest.param(
            lambda conn: change_log(
                conn,
                "UPDATE earnings.release_reading_log SET reading ="
                """ jsonb_set(reading, '{next_quarter,eps_non_gaap,low}', '"0.80"')"""
                " WHERE cik = %s AND fiscal_quarter = '2026Q1'",
                (CIKS[CHIPS[9]],),
            ),
            id="another EPS outlook",
        ),
    ],
)
def test_a_report_on_another_reading_than_the_one_that_counts_is_refused(
    validated, tmp_path, capsys, change
):
    change(validated)

    assert validation_export.main([str(tmp_path)]) == 1

    assert error_line(capsys) == (
        "signals-export: the newest Validation Report measured readings that no longer count or "
        f"have changed ({CHIPS[9]} 2026Q2); run `uv run signals-validate` first"
    )
    assert not list(tmp_path.iterdir())


def test_every_call_whose_reading_no_longer_counts_is_named_until_the_next_report(
    validated, tmp_path, capsys
):
    for ticker in (CHIPS[9], CHIPS[10]):
        hold(validated, ticker, "2026Q2")

    assert validation_export.main([str(tmp_path)]) == 1
    names = sorted(f"{ticker} 2026Q2" for ticker in (CHIPS[9], CHIPS[10]))
    assert f"({', '.join(names)})" in error_line(capsys)

    assert validation.main([]) == 0
    assert validation_export.main([str(tmp_path)]) == 0
    exported = {row["ticker"] for row in rows(tmp_path, "calls.csv")}
    assert exported and not exported & {CHIPS[9], CHIPS[10]}


def test_transcripts_that_were_never_checked_are_a_setup_problem(validated, tmp_path, capsys):
    save_call(validated, CHIPS[9], "2026Q2", READ_AT - timedelta(days=1), wrong=False)
    as_before_the_logs(validated)

    assert validation_export.main([str(tmp_path)]) == 2
    assert error_line(capsys).endswith("run `uv run signals-update` first")


def test_an_export_that_does_not_give_the_stored_result_fails_the_run(validated, tmp_path, capsys):
    report = latest_report(validated).model_dump(mode="json")
    report["increment"]["overlap"] = 5
    save_newer_report(validated, report)

    assert validation_export.main([str(tmp_path)]) == 1
    assert error_line(capsys) == (
        f"signals-export: the files in {tmp_path} do not give the result of the stored report "
        "(increment overlap: the files give 1, result.csv says 5)"
    )
