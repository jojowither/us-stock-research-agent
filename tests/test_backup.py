"""Seam: stock-backup against the test Postgres, with made-up data. The clients run in the
container that publishes Postgres's port, on a developer's Mac and in CI alike."""

import io
import json
import os
import re
import resource
import shutil
import signal
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from conftest import TEST_DATABASE_URL
from psycopg import sql
from psycopg.conninfo import make_conninfo
from signals_fixtures import OTHER_CALL, as_before_the_logs, call, change_log

from earnings_signals import store
from earnings_signals.expectations import (
    Confidence,
    NewExpectation,
    NextOutlook,
    ResultsExpected,
)
from stock_agent import backup, db
from stock_agent.backup import to_keep
from stock_agent.facts import Filing

NOW = datetime(2026, 12, 25, 3, 15, tzinfo=UTC)
FILING = Filing(form="10-K", filed_on=NOW.date())
OWN = TEST_DATABASE_URL.rsplit("/", 1)[1]
NAME = f"{OWN}-20261225T031500Z.tar"
YESTERDAY = f"{OWN}-20261224T031500Z.tar"
SHEET = "made-up: label\n"


@pytest.fixture
def folder(monkeypatch, tmp_path) -> Path:
    """The backup folder, next to the directory the command runs in."""
    folder = tmp_path / "backups"
    folder.mkdir()
    monkeypatch.setenv("BACKUP_DIR", str(folder))
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return folder


@pytest.fixture
def filled(earnings_database, transcript, announcement, eps_result, reading) -> str:
    """The test database with made-up rows in both schemas."""
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
        store.save_announcement(conn, 1, announcement)
        store.save_eps_results(conn, 1, [eps_result], NOW)
        store.keep_eps_answer(conn, 1, {"symbol": "NVDA", "quarterlyEarnings": []}, NOW)
        store.save_reading(conn, 1, reading, NOW)
        expected = NewExpectation(
            ticker="NVDA",
            fiscal_quarter="2027Q4",
            results=ResultsExpected.ABOVE,
            next_outlook=NextOutlook.SAME,
            confidence=Confidence.LOW,
            note="Made up.",
        )
        store.save_expectation(conn, 1, expected, NOW)
        store.log_request(conn, 1, "2027Q3", NOW, answered=True)
        passage = db.StoredPassage("1A", 0, "Chipco faces risks.", "key", [0.5] * 768)
        db.save_passages(conn, 1, "0000000001-26-000002", FILING, [passage])
        conn.execute("INSERT INTO earnings.validation_reports VALUES (%s, '{}')", (NOW,))
    return earnings_database


@pytest.fixture
def restored(test_database, monkeypatch):
    """The default database to restore into, renamed: a developer may have a real one."""
    name = f"{_name(test_database)}_restored"
    monkeypatch.setattr(backup, "RESTORED", name)
    _drop(test_database, name)
    yield make_conninfo(test_database, dbname=name)
    _drop(test_database, name)


def _name(database: str) -> str:
    return database.rsplit("/", 1)[1]


def _drop(server: str, name: str) -> None:
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
        )


def databases(server: str) -> set[str]:
    """This test database's own trial and restored ones: other tests run at the same time."""
    with psycopg.connect(server) as conn:
        rows = conn.execute("SELECT datname FROM pg_database").fetchall()
    own = re.compile(rf"{_name(server)}_(trial_[0-9a-f]+|restored)")
    return {name for (name,) in rows if own.fullmatch(name)}


def contents(database: str) -> dict[str, list]:
    with psycopg.connect(database) as conn:
        tables = conn.execute(
            "SELECT schemaname, tablename FROM pg_tables"
            " WHERE schemaname IN ('public', 'earnings') ORDER BY 1, 2"
        ).fetchall()
        return {
            f"{schema}.{table}": conn.execute(
                sql.SQL("SELECT t::text FROM {} t ORDER BY 1").format(sql.Identifier(schema, table))
            ).fetchall()
            for schema, table in tables
        }


def run(*argv: str, now: datetime = NOW) -> int:
    return backup.main(list(argv), clock=lambda: now)


def names(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def tar_file(path: Path, members: dict[str, bytes]) -> None:
    with tarfile.open(path, "w") as tar:
        for name, content in members.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            tar.addfile(member, io.BytesIO(content))


def place(
    folder: Path, *moments: datetime, database: str = OWN, rows: dict | None = None
) -> list[str]:
    """Stand-ins for old backups, as the first version wrote them: the rows alone."""
    names = [f"{database}-{moment:%Y%m%dT%H%M%SZ}.tar" for moment in moments]
    for name in names:
        content = json.dumps(rows or {"companies": 0}).encode()
        tar_file(folder / name, {"stock.dump": b"", "rows.json": content})
    return names


@pytest.fixture
def docker(monkeypatch, tmp_path):
    """Put a `docker` first on the PATH that runs `script` instead of one client, and the
    real docker for everything else."""

    def replace(client: str, script: str) -> None:
        real = shutil.which("docker")
        assert real is not None
        directory = tmp_path / "bin"
        directory.mkdir()
        fake = directory / "docker"
        fake.write_text(
            f'#!/bin/sh\nreal={real}\ncase " $* " in *" {client} "*) {script};; esac\n'
            'exec "$real" "$@"\n'
        )
        fake.chmod(0o755)
        monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")

    return replace


def one_error(capsys) -> str:
    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("stock-backup: ")
    return line


def test_a_backup_restores_every_table_and_the_labels(filled, folder, restored, capsys):
    Path("local/deep").mkdir(parents=True)
    Path("local/labels.yaml").write_text(SHEET)
    Path("local/deep/key.yaml").write_text("made-up: key\n")
    before = contents(filled)
    assert [table for table, rows in before.items() if rows and table.startswith("earnings.")]

    assert run() == 0

    assert names(folder) == [NAME]
    assert databases(filled) == set()
    Path("local/labels.yaml").write_text("changed since\n")
    capsys.readouterr()

    assert run("restore", NAME) == 0

    assert contents(restored) == before
    assert before["earnings.expectations"]
    with (
        psycopg.connect(restored) as conn,
        pytest.raises(psycopg.errors.RaiseException, match="never changed or deleted"),
    ):
        conn.execute("DELETE FROM earnings.expectations")
    assert contents(filled) == before
    assert Path("local-restored/labels.yaml").read_text() == SHEET
    assert Path("local-restored/deep/key.yaml").read_text() == "made-up: key\n"
    assert Path("local/labels.yaml").read_text() == "changed since\n"
    lines = capsys.readouterr().out.splitlines()
    assert "  companies: 1" in lines
    assert "  earnings.call_reading_log: 1" in lines
    assert "  share_prices: 0" in lines


def test_a_backup_from_before_the_logs_restores_and_its_readings_move_over(
    filled, reading, folder, restored, capsys
):
    with psycopg.connect(filled) as conn:
        as_before_the_logs(conn)
    before = contents(filled)
    assert run() == 0
    with psycopg.connect(filled) as conn:
        store.apply_schema(conn)
    capsys.readouterr()

    # Moving them is no loss, so nothing is held.
    assert run(now=NOW + timedelta(days=1)) == 0
    assert capsys.readouterr().err == ""

    assert run("restore", NAME) == 0
    assert contents(restored) == before
    with psycopg.connect(restored) as conn:
        store.apply_schema(conn)
        [[moved]] = store.call_reading_log(conn).values()
    assert (moved.reading, moved.read_at, moved.migrated) == (reading, NOW, True)


@pytest.mark.parametrize("table", ["call_reading_log", "validation_reports"])
def test_a_backup_restores_a_table_as_protected_as_before(filled, folder, restored, table):
    assert run() == 0
    assert run("restore", NAME) == 0

    with (
        psycopg.connect(restored) as conn,
        pytest.raises(psycopg.errors.RaiseException, match="never changed or deleted"),
    ):
        conn.execute(sql.SQL("DELETE FROM {}").format(sql.Identifier("earnings", table)))


def test_a_restored_history_is_whole_protected_and_goes_on(filled, transcript, folder, restored):
    changed = call("2027Q3", OTHER_CALL)
    with psycopg.connect(filled) as conn:
        store.save_transcript(conn, 1, changed, NOW)
    before = contents(filled)
    assert run() == 0
    assert run("restore", NAME) == 0

    with psycopg.connect(restored) as conn:
        store.apply_schema(conn)
        assert contents(restored) == before
        assert store.held_transcripts(conn).keys() == {("NVDA", "2027Q3")}
        store.save_transcript(conn, 1, transcript, NOW)
        assert len(store.transcript_versions(conn)["NVDA", "2027Q3"].versions) == 3
        conn.commit()
        with pytest.raises(psycopg.errors.RaiseException, match="never changed or deleted"):
            conn.execute("DELETE FROM earnings.source_history")


def test_without_labels_a_backup_restores_none(filled, folder, restored):
    assert run() == 0
    assert run("restore", str(folder / NAME)) == 0

    assert contents(restored) == contents(filled)
    assert not Path("local-restored").exists()


def test_the_default_database_to_restore_into(capsys):
    with pytest.raises(SystemExit):
        run("restore", "--help")

    assert "(default: stock_restored)" in capsys.readouterr().out


def test_an_empty_existing_database_can_be_restored_into(filled, folder, restored):
    """As `stock` is after its volume was lost."""
    assert run() == 0
    with psycopg.connect(filled, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(backup.RESTORED)))

    assert run("restore", NAME, "--database", backup.RESTORED) == 0

    assert contents(restored) == contents(filled)


def test_a_database_with_tables_is_refused_and_unchanged(filled, folder, capsys):
    assert run() == 0
    with psycopg.connect(filled) as conn:
        change_log(conn, "DELETE FROM earnings.call_reading_log")
    before = contents(filled)
    capsys.readouterr()

    assert run("restore", NAME, "--database", _name(filled)) == 1

    assert "already has tables, so nothing was restored" in one_error(capsys)
    assert contents(filled) == before


def test_restored_labels_are_never_overwritten(filled, folder, restored, capsys):
    Path("local").mkdir()
    Path("local/labels.yaml").write_text(SHEET)
    assert run() == 0
    Path("local-restored").mkdir()
    Path("local-restored/labels.yaml").write_text("mine")

    assert run("restore", NAME) == 1

    assert "local-restored/ exists already" in one_error(capsys)
    assert Path("local-restored/labels.yaml").read_text() == "mine"
    assert databases(filled) == set()


@pytest.mark.parametrize("name", ["host=elsewhere", "postgresql://elsewhere/x", "", "a" * 64])
def test_only_a_plain_database_name_is_accepted(folder, name, capsys):
    with pytest.raises(SystemExit) as stopped:
        run("restore", NAME, "--database", name)

    assert stopped.value.code == 2
    assert "is not a plain database name" in capsys.readouterr().err


def test_a_damaged_backup_restores_nothing(filled, folder, restored, capsys):
    assert run() == 0
    path = folder / NAME
    with tarfile.open(path) as tar:
        assert tar.getnames()[-1] == "rows.json"
    whole = path.read_bytes()
    with tarfile.open(path) as tar:
        dump = tar.getmember("stock.dump")
    middle = dump.offset_data + dump.size // 2
    for damaged in (
        whole[:middle],
        whole[:middle] + bytes(200) + whole[middle + 200 :],
        b"not a backup",
        b"",
    ):
        path.write_bytes(damaged)
        capsys.readouterr()

        assert run("restore", NAME) == 1

        one_error(capsys)
        assert databases(filled) == set()


def test_a_file_that_is_not_there_is_named(filled, folder, capsys):
    assert run("restore", NAME) == 1

    assert str(folder / NAME) in one_error(capsys)


@pytest.mark.parametrize(
    ("client", "script", "expected"),
    [
        (
            "pg_dump",
            """"$real" "$@" | head -c 5000; echo "pg_dump: error: lost" >&2; exit 1""",
            "pg_dump failed (pg_dump: error: lost)",
        ),
        ("pg_dump", """"$real" "$@" | head -c 5000; exit 0""", "pg_restore failed (pg_restore: "),
        ("pg_dump", "exec sleep 30", "pg_dump did not finish within 2 seconds"),
        ("ps", """echo "no daemon" >&2; exit 1""", "docker ps failed (no daemon)"),
        ("ps", "exit 0", "0 running containers publish port "),
        ("ps", "echo one; echo two; exit 0", "2 running containers publish port "),
    ],
    ids=[
        "stops-halfway",
        "cut-short-unnoticed",
        "hangs",
        "docker-is-down",
        "no-container",
        "two-containers",
    ],
)
def test_a_backup_that_fails_leaves_nothing_and_removes_nothing(
    filled, folder, docker, monkeypatch, capsys, client, script, expected
):
    old = place(folder, *(NOW - timedelta(days=day) for day in range(1, 40)))
    docker(client, script)
    if "sleep" in script:
        monkeypatch.setattr(backup, "CLIENT_TIMEOUT_SECONDS", 2)

    assert run() == 1

    assert expected in one_error(capsys)
    assert names(folder) == sorted(old)
    assert databases(filled) == set()


def test_without_docker_the_command_says_so(filled, folder, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))

    assert run() == 1

    assert "docker was not found on the PATH" in one_error(capsys)
    assert names(folder) == []


def test_a_full_folder_leaves_nothing_and_removes_nothing(filled, folder, capsys):
    """A limit on the size of a file stands in for a full disk: the write fails halfway."""
    old = place(folder, *(NOW - timedelta(days=day) for day in range(1, 40)))
    Path("local").mkdir()
    Path("local/labels.yaml").write_bytes(bytes(3_000_000))
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    ignored = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (1_000_000, hard))
    try:
        assert run() == 1
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        signal.signal(signal.SIGXFSZ, ignored)

    assert "could not be read or written (" in one_error(capsys)
    assert names(folder) == sorted(old)
    assert databases(filled) == set()


def test_a_database_elsewhere_is_not_mistaken_for_the_container(
    filled, folder, monkeypatch, capsys
):
    # The same server, by an address that could as well be another machine's.
    monkeypatch.setenv("DATABASE_URL", filled.replace("localhost", "127.1"))

    assert run() == 1

    assert "works only with a Postgres container on this machine" in one_error(capsys)


def test_the_folder_is_checked_first(monkeypatch, tmp_path, capsys):
    repository = tmp_path / "repository"
    (repository / "backups").mkdir(parents=True)
    # A worktree has a file of this name rather than a directory.
    (repository / ".git").write_text("gitdir: elsewhere")
    (tmp_path / "link").symlink_to(repository / "backups")
    (tmp_path / "file").write_text("")
    for value, expected in (
        (None, "BACKUP_DIR is not set"),
        ("", "BACKUP_DIR is not set"),
        (str(tmp_path / "missing"), "BACKUP_DIR: there is no folder "),
        ("~nosuchuser/x", "BACKUP_DIR: ~nosuchuser/x names a user without a home folder"),
        (str(tmp_path / "file"), "BACKUP_DIR: there is no folder "),
        (str(repository / "backups"), "is inside a git repository"),
        (str(tmp_path / "link"), "is inside a git repository"),
    ):
        if value is None:
            monkeypatch.delenv("BACKUP_DIR", raising=False)
        else:
            monkeypatch.setenv("BACKUP_DIR", value)

        assert run() == 2

        assert expected in one_error(capsys)
    assert list((repository / "backups").iterdir()) == []


def test_an_unreachable_database_is_a_setup_problem(folder, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@127.0.0.1:1/stock")

    assert run() == 2

    line = one_error(capsys)
    assert "cannot connect to the database at 127.0.0.1:1" in line
    assert "secret" not in line


def test_the_list_shows_date_size_and_rows_the_newest_first(filled, folder, capsys):
    assert run() == 0
    # Of another database: listed, though never compared or removed.
    damaged = "stock-20261222T031500Z.tar"
    (folder / damaged).write_bytes(b"old")
    (folder / "notes.txt").write_text("not a backup")
    (folder / f"{NAME}.partial").write_text("half a backup")
    capsys.readouterr()

    assert run("list") == 0

    lines = capsys.readouterr().out.splitlines()
    assert re.fullmatch(re.escape(NAME) + r"  2026-12-25 03:15 UTC  \d+\.\d MB", lines[0])
    assert "  companies: 1" in lines
    assert "  earnings.transcripts: 1" in lines
    assert lines[-2:] == [
        f"{damaged}  2026-12-22 03:15 UTC  0.0 MB",
        "  rows unknown: the file is damaged or incomplete",
    ]


@pytest.mark.parametrize("rows", [None, b"not json", b'{"companies": "many"}'])
def test_a_backup_without_readable_rows_is_listed_all_the_same(folder, rows, capsys):
    with tarfile.open(folder / NAME, "w") as tar:
        if rows is not None:
            member = tarfile.TarInfo("rows.json")
            member.size = len(rows)
            tar.addfile(member, io.BytesIO(rows))

    assert run("list") == 0

    assert "rows unknown" in capsys.readouterr().out


def test_an_empty_folder_has_no_backups(folder, capsys):
    assert run("list") == 0

    assert capsys.readouterr().out == f"No backups in {folder}\n"


def test_the_backups_of_the_database_stock_are_named_after_it(folder, capsys):
    """The name of a backup that exists already."""
    place(folder, datetime(2026, 12, 25, 3, 33, 51, tzinfo=UTC), database="stock")

    assert run("list") == 0

    assert capsys.readouterr().out.startswith("stock-20261225T033351Z.tar  2026-12-25 03:33 UTC")


def day(text: str, hour: int = 3) -> datetime:
    return datetime.fromisoformat(text).replace(hour=hour, tzinfo=UTC)


def test_the_newest_of_each_of_the_last_14_days_is_kept_across_a_new_year():
    days = [day("2026-12-24") + timedelta(days=n) for n in range(20)]
    earlier_the_same_day = [moment - timedelta(hours=2) for moment in days]

    kept = to_keep([*days, *earlier_the_same_day])

    # 2026-12-30 to 2027-01-12, of which 12-31 is also December's newest.
    assert kept == {day("2026-12-30") + timedelta(days=n) for n in range(14)}


def test_days_without_a_backup_do_not_count():
    # Every third day: 14 days with one reach back 39 days, across the end of a month.
    days = [day("2026-03-31") - timedelta(days=3 * n) for n in range(22)]

    kept = to_keep(days)

    # And February's and January's newest: 02-26 is among the 14 already, 01-30 is not.
    assert sorted(kept) == [day("2026-01-30"), *sorted(days[:14])]


def test_the_newest_of_each_of_the_last_12_months_is_kept():
    ends = [
        *(day(f"2025-{month:02}-28") for month in range(1, 13)),
        *(day(f"2026-{month:02}-28") for month in (1, 2, 4)),
    ]
    middles = [moment.replace(day=5) for moment in ends]
    lately = [day("2026-05-01") + timedelta(days=n) for n in range(14)]

    kept = to_keep([*ends, *middles, *lately])

    # May 2026 and the 11 months before it that have one; March 2026 has none.
    assert kept == {*lately, *ends[-11:]}


def test_a_backup_removes_those_no_longer_kept_and_nothing_else(filled, folder, capsys):
    long_ago = NOW - timedelta(days=30)
    assert run(now=NOW - timedelta(days=1)) == 0
    old = place(folder, *(NOW - timedelta(days=n) for n in range(2, 16)), long_ago)
    (folder / "stock-notes.tar").write_text("mine")
    capsys.readouterr()

    assert run() == 0

    # Today, yesterday and 12 of the older days, and November's newest.
    assert names(folder) == sorted([NAME, YESTERDAY, *old[:12], old[-1], "stock-notes.tar"])
    captured = capsys.readouterr()
    assert captured.err == ""
    assert f"Removed the old backup {old[12]}" in captured.out


def held(name: str) -> str:
    return name.removesuffix(".tar") + ".keep.tar"


def every_day(days: int, start: int = 1) -> None:
    for n in range(start, start + days):
        assert run(now=NOW + timedelta(days=n)) == 0


def delete_readings(database: str) -> None:
    with psycopg.connect(database) as conn:
        change_log(conn, "DELETE FROM earnings.call_reading_log")


def test_the_last_backup_before_a_loss_is_held_for_good(filled, reading, folder, restored, capsys):
    assert run() == 0
    before = contents(filled)
    delete_readings(filled)
    capsys.readouterr()

    every_day(1)

    assert one_error(capsys) == (
        f"stock-backup: less than before, so {held(NAME)} is held: "
        "earnings.call_reading_log 0 rather than 1"
    )
    every_day(18, start=2)
    # More rows than the held backup has.
    with psycopg.connect(filled) as conn:
        store.save_reading(conn, 1, reading, NOW)
        again = reading.model_copy(update={"fiscal_quarter": "2027Q2"})
        store.save_reading(conn, 1, again, NOW)
    capsys.readouterr()
    every_day(1, start=20)

    assert one_error(capsys) == (
        f"stock-backup: held since a loss, delete by hand if it was right: {held(NAME)}"
    )
    # Beside the 14 days, and December's newest, which is not among them.
    assert len(names(folder)) == 1 + 14 + 1
    assert run("list") == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line for line in lines if line.endswith("  held")] == [
        next(line for line in lines if line.startswith(held(NAME)))
    ]
    assert run("restore", held(NAME)) == 0
    assert contents(restored) == before


def test_each_step_of_a_gradual_loss_holds_the_backup_before_it(filled, folder, capsys):
    assert run() == 0
    delete_readings(filled)
    every_day(1)
    with psycopg.connect(filled) as conn:
        # Empty or not: a table that is gone is a loss.
        conn.execute("DROP TABLE share_prices")
    capsys.readouterr()

    every_day(1, start=2)

    second = f"{OWN}-20261226T031500Z.tar"
    assert capsys.readouterr().err.splitlines() == [
        f"stock-backup: held since a loss, delete by hand if it was right: {held(NAME)}",
        f"stock-backup: less than before, so {held(second)} is held: share_prices is missing",
    ]
    assert names(folder) == sorted([held(NAME), held(second), f"{OWN}-20261227T031500Z.tar"])


def test_a_held_backup_takes_no_place_among_the_days(filled, folder, capsys):
    [full] = place(folder, NOW - timedelta(days=1), rows={"companies": 5})
    (folder / full).rename(folder / held(full))
    old = place(folder, *(NOW - timedelta(days=n) for n in range(2, 17)))

    assert run() == 0

    # Today and 13 others, though yesterday's is held.
    assert names(folder) == sorted([NAME, held(full), *old[:13]])
    assert "held since a loss" in one_error(capsys)


def test_lost_label_files_hold_the_backup_though_finder_adds_one(filled, folder, capsys):
    Path("local/deep").mkdir(parents=True)
    for name in ("labels.yaml", "key.yaml", "deep/notes.txt"):
        Path("local", name).write_text(SHEET)
    assert run() == 0
    Path("local/labels.yaml").write_text("made")
    Path("local/key.yaml").unlink()
    Path("local/deep/notes.txt").unlink()
    Path("local/.DS_Store").write_bytes(bytes(1000))
    capsys.readouterr()

    every_day(1)

    line = one_error(capsys)
    assert f"{held(NAME)} is held: " in line
    assert sorted(line.split("held: ")[1].split(", ")) == [
        "local/deep/notes.txt is missing",
        "local/key.yaml is missing",
        f"local/labels.yaml 4 rather than {len(SHEET)}",
    ]
    with tarfile.open(folder / f"{OWN}-20261226T031500Z.tar") as tar:
        assert "local/.DS_Store" not in tar.getnames()


@pytest.mark.parametrize("counted", [False, True], ids=["rows-alone", "labels-counted"])
def test_a_backup_of_an_earlier_version_is_compared_by_what_it_holds(
    filled, folder, capsys, counted
):
    rows = {"companies": 1}
    recorded = {"rows": rows, "labels": 2} if counted else rows
    tar_file(
        folder / YESTERDAY,
        {
            "stock.dump": b"",
            "local/labels.yaml": b"made up",
            "local/.DS_Store": b"finder",
            "rows.json": json.dumps(recorded).encode(),
        },
    )

    assert run() == 0

    assert one_error(capsys).endswith(f"{held(YESTERDAY)} is held: local/labels.yaml is missing")


def test_when_a_backup_cannot_be_held_nothing_is_removed(filled, folder, capsys):
    assert run() == 0
    old = place(folder, *(NOW - timedelta(days=n) for n in range(1, 40)))
    delete_readings(filled)
    # In the way of the new name.
    (folder / held(NAME) / "x").mkdir(parents=True)
    capsys.readouterr()

    assert run(now=NOW + timedelta(days=1)) == 1

    assert f"{NAME} holds more (earnings.call_reading_log 0 rather than 1)" in one_error(capsys)
    # Without a new one either, so that the next run notices the same loss.
    assert names(folder) == sorted([NAME, held(NAME), *old])
    (folder / held(NAME) / "x").rmdir()
    (folder / held(NAME)).rmdir()
    every_day(1, start=2)
    assert f"{held(NAME)} is held" in one_error(capsys)


def test_an_old_backup_that_cannot_be_read_is_kept(filled, folder, capsys):
    old = place(folder, *(NOW - timedelta(days=n) for n in range(1, 25)))
    (folder / old[20]).write_bytes(b"damaged")

    assert run() == 0

    assert one_error(capsys).endswith(f"old backups that cannot be read were kept: {old[20]}")
    assert old[20] in names(folder)
    assert old[19] not in names(folder)


def test_a_database_without_tables_is_not_backed_up(empty_database, folder, capsys):
    assert run() == 1

    assert "has no tables, so there is nothing to back up" in one_error(capsys)
    assert names(folder) == []


def test_backups_of_another_database_or_the_future_are_left_alone(filled, folder, capsys):
    [future] = place(folder, NOW + timedelta(days=1500))
    others = place(folder, *(NOW - timedelta(days=n) for n in range(40)), database="other")

    for ago in range(15, -1, -1):
        assert run(now=NOW - timedelta(days=ago)) == 0
        assert f"dated in the future: {future}" in one_error(capsys)

    left = names(folder)
    assert {future, *others} <= set(left)
    # 14 days of its own, and November has none.
    assert len(left) - len(others) - 1 == 14


def test_a_trial_restore_without_every_table_is_refused(filled, folder, docker, capsys):
    docker("pg_dump", 'exec "$real" "$@" --exclude-table=earnings.validation_reports')

    assert run() == 1

    assert one_error(capsys).endswith("the same tables: earnings.validation_reports")
    assert names(folder) == []


@pytest.mark.parametrize("exists", [False, True])
def test_restored_rows_that_are_not_those_recorded_are_refused(
    filled, folder, restored, capsys, exists
):
    assert run() == 0
    with tarfile.open(folder / NAME) as tar:
        dump, recorded = (tar.extractfile(name) for name in ("stock.dump", "rows.json"))
        assert dump is not None and recorded is not None
        rows = json.load(recorded)["rows"]
        rows["earnings.call_reading_log"] = 2
        tar_file(
            folder / "changed", {"stock.dump": dump.read(), "rows.json": json.dumps(rows).encode()}
        )
    if exists:
        with psycopg.connect(filled, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(backup.RESTORED)))
    capsys.readouterr()

    assert run("restore", "changed") == 1

    assert one_error(capsys).endswith("not those it was made with, in earnings.call_reading_log")
    assert databases(filled) == ({backup.RESTORED} if exists else set())
    if exists:
        assert contents(restored) == {}


def test_a_restore_that_stops_halfway_leaves_an_existing_database_empty(
    filled, folder, restored, docker, capsys
):
    assert run() == 0
    with psycopg.connect(filled, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(backup.RESTORED)))
    with tarfile.open(folder / NAME) as tar:
        size = tar.getmember("stock.dump").size
    # Only the restore itself, not the trial before it.
    docker(f"--dbname={backup.RESTORED}", f'head -c {size - 400} | "$real" "$@"; exit $?')
    capsys.readouterr()

    assert run("restore", NAME, "--database", backup.RESTORED) == 1

    assert "pg_restore failed (" in one_error(capsys)
    assert contents(restored) == {}


@pytest.mark.parametrize("name", ["local/../.env", "local/deep/../../../.env"])
def test_a_path_out_of_the_labels_folder_is_refused(filled, folder, restored, capsys, name):
    assert run() == 0
    with tarfile.open(folder / NAME, "a") as tar:
        member = tarfile.TarInfo(name)
        member.size = 1
        tar.addfile(member, io.BytesIO(b"x"))
        rows = b'{"companies": 1}'
        again = tarfile.TarInfo("rows.json")
        again.size = len(rows)
        tar.addfile(again, io.BytesIO(rows))
    capsys.readouterr()

    assert run("restore", NAME) == 1

    assert "outside the destination" in one_error(capsys)
    assert not Path(".env").exists()
    assert not Path("local-restored").exists()
    assert databases(filled) == set()


def test_a_backup_cut_before_its_labels_is_not_complete(filled, folder, restored, capsys):
    Path("local").mkdir()
    Path("local/labels.yaml").write_text(SHEET)
    assert run() == 0
    path = folder / NAME
    with tarfile.open(path) as tar:
        labels = tar.getmember("local")
        file = tar.extractfile("rows.json")
        assert file is not None
        recorded = file.read()
    whole = path.read_bytes()
    capsys.readouterr()

    path.write_bytes(whole[: labels.offset])
    assert run("restore", NAME) == 1
    assert "it holds no rows.json" in one_error(capsys)

    tar_file(path, {"stock.dump": b"", "rows.json": recorded})
    assert run("restore", NAME) == 1
    assert "it does not hold the files of local/ it names" in one_error(capsys)
    assert run("list") == 0
    assert "rows unknown" in capsys.readouterr().out
    assert databases(filled) == set()


def test_a_refused_statement_is_one_line(filled, folder, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", f"{filled}?options=-c%20default_transaction_read_only%3Don")

    assert run() == 1

    assert "the database refused a statement (cannot execute CREATE DATABASE" in one_error(capsys)
    assert names(folder) == []


def test_the_folder_can_start_at_home(filled, folder, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BACKUP_DIR", "~/backups")

    assert run() == 0

    assert names(folder) == [NAME]
