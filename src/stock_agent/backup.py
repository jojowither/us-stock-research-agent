"""stock-backup: copy the whole database and the hand-made labels into one file, prove that
the copy restores, and get it back."""

import argparse
import io
import re
import subprocess
import sys
import tarfile
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from os import fsync
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pydantic import BaseModel, TypeAdapter, ValidationError

from stock_agent import db
from stock_agent.error_text import first_line
from stock_agent.passing import Failure
from stock_agent.settings import BackupSettings, explain

COMMAND = "stock-backup"
RESTORED = "stock_restored"
DAYS_KEPT = 14
MONTHS_KEPT = 12
# Under a day, so that a run at the same time each day always makes one.
DUE_AFTER = timedelta(hours=20)
CLIENT_TIMEOUT_SECONDS = 600

# Relative to where the command runs, as signals-label's own files are.
LABELS = Path("local")
LABELS_RESTORED = Path("local-restored")

# A backup is a tar file, not compressed again: the dump already is. Its contents come last, so
# that a file cut short anywhere has none.
FILE_NAME = re.compile(r"(?P<database>.+)-(?P<made_at>\d{8}T\d{6}Z)\.tar")
MADE_AT = "%Y%m%dT%H%M%SZ"
DUMP = "stock.dump"
CONTENTS = "rows.json"

type Rows = dict[str, int]


class Contents(BaseModel):
    """What a backup says it holds: the rows of each table, and how many files of local/."""

    rows: Rows
    labels: int


# The first backups hold the rows alone.
_CONTENTS: TypeAdapter[Contents | Rows] = TypeAdapter(Contents | Rows)


@dataclass(frozen=True)
class Backup:
    path: Path
    database: str
    made_at: datetime


def main(
    argv: list[str] | None = None, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> int:
    parser = argparse.ArgumentParser(
        prog=COMMAND,
        description="Back up the database and local/ into BACKUP_DIR, after a trial restore. "
        f"Keeps the newest backup of each of the last {DAYS_KEPT} days and {MONTHS_KEPT} months "
        "that have one.",
    )
    commands = parser.add_subparsers(dest="action", metavar="{list,restore}")
    commands.add_parser("list", help="show the backups with date, size and rows of each table")
    restore = commands.add_parser(
        "restore", help="restore a backup into a database without tables, never over data"
    )
    restore.add_argument("file", help="a backup's name in BACKUP_DIR, or its path")
    restore.add_argument(
        "--database",
        type=_database_name,
        default=RESTORED,
        metavar="NAME",
        help="created when it does not exist (default: %(default)s)",
    )
    args = parser.parse_args(argv)

    try:
        settings = BackupSettings()
    except ValidationError as error:
        for problem in error.errors():
            _complain(COMMAND, explain(problem))
        return 2
    if args.action == "list":
        return _reported(COMMAND, lambda: _list(settings))
    if args.action == "restore":
        return _reported(COMMAND, lambda: _restore(settings, args.file, args.database))

    def step() -> None:
        now = clock()
        with db.connect(settings.database_url) as conn:
            _back_up(conn, settings, _earlier(conn, settings, now, COMMAND), now, COMMAND)

    return _reported(COMMAND, step)


def back_up_if_due(now: datetime, *, dry_run: bool, command: str) -> int:
    """Make the daily backup as part of `command`, or with `dry_run` say whether it is due.
    Every failure, a missing setting included, is reported; returns the exit code, 0 or 1."""
    try:
        settings = BackupSettings()
    except ValidationError as error:
        problems = "; ".join(explain(problem) for problem in error.errors())
        _complain(command, f"backup: {problems}")
        return 1

    def step() -> None:
        with db.connect(settings.database_url) as conn:
            earlier = _earlier(conn, settings, now, command)
            newest = earlier[0] if earlier else None
            due = newest is None or now - newest.made_at > DUE_AFTER
            if dry_run:
                state = "Would make a backup" if due else "No backup is due"
                made = "there is none yet"
                if newest is not None:
                    made = f"the newest is from {newest.made_at:%Y-%m-%d %H:%M} UTC"
                print(f"{state}: {made}.")
            elif due:
                _back_up(conn, settings, earlier, now, command)

    return min(1, _reported(f"{command}: backup", step))


def to_keep(moments: Iterable[datetime]) -> set[datetime]:
    """The newest of each of the last 14 days, and of each of the last 12 months, that have
    any. Days and months without one do not count, so a pause deletes nothing."""
    by_day: dict[object, datetime] = {}
    by_month: dict[object, datetime] = {}
    for moment in sorted(moments):
        by_day[moment.date()] = moment
        by_month[moment.year, moment.month] = moment
    return {*list(by_day.values())[-DAYS_KEPT:], *list(by_month.values())[-MONTHS_KEPT:]}


def _reported(command: str, step: Callable[[], None]) -> int:
    """Run `step`; a failure becomes one line on stderr. Returns the exit code."""
    try:
        step()
    except db.DatabaseUnreachable as error:
        _complain(command, error)
        return 2
    except Failure as error:
        _complain(command, error)
        return 1
    except psycopg.Error as error:
        _complain(command, f"the database refused a statement ({first_line(error)})")
        return 1
    except (OSError, tarfile.TarError) as error:
        _complain(command, f"a backup could not be read or written ({first_line(error)})")
        return 1
    return 0


def _earlier(
    conn: psycopg.Connection, settings: BackupSettings, now: datetime, command: str
) -> list[Backup]:
    """This database's backups until now, the newest first. One dated later, by a wrong clock,
    would stand in the way of new ones for as long: it is reported and left alone."""
    stored = [b for b in _stored(settings.backup_dir) if b.database == conn.info.dbname]
    future = [backup.path.name for backup in stored if backup.made_at > now]
    if future:
        _complain(command, f"ignored, because dated in the future: {', '.join(future)}")
    return [backup for backup in stored if backup.made_at <= now]


def _back_up(
    conn: psycopg.Connection,
    settings: BackupSettings,
    earlier: list[Backup],
    now: datetime,
    command: str,
) -> None:
    """Raises Failure and what `_reported` reports; then no file is left and none removed."""
    database = conn.info.dbname
    path = settings.backup_dir / f"{database}-{now.astimezone(UTC).strftime(MADE_AT)}.tar"
    partial = path.with_name(f"{path.name}.partial")
    conn.autocommit = True
    tables = _tables(conn)
    if not tables:
        raise Failure(f"the database {database} has no tables, so there is nothing to back up")
    dump = _client(conn, "pg_dump", "--format=custom", database)
    try:
        with tarfile.open(partial, "w") as tar:
            _add(tar, DUMP, dump, now)
        # Read back from the folder, so that what is tried is what is kept.
        with tarfile.open(partial, "r:") as tar:
            rows = _try_out(conn, _content(tar, DUMP))
        if missing := {_table_name(table) for table in tables} ^ rows.keys():
            raise Failure(
                f"the trial restore did not give the same tables: {', '.join(sorted(missing))}"
            )
        with tarfile.open(partial, "a", dereference=True) as tar:
            if LABELS.is_dir():
                tar.add(LABELS, arcname=LABELS.name)
            contents = Contents(rows=rows, labels=_label_files(tar))
            _add(tar, CONTENTS, contents.model_dump_json().encode(), now)
        with partial.open("rb+") as file:
            fsync(file.fileno())
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
    print(f"Backed up {len(rows)} tables, {sum(rows.values()):,} rows, to {path}")
    _remove_old(earlier, now, contents, command)


def _remove_old(earlier: list[Backup], now: datetime, new: Contents, command: str) -> None:
    """Remove what need not be kept, but nothing that holds more than the new backup: after a
    loss, that may be the only copy, however many poor backups were made since."""
    known = {backup: _contents_of(backup) for backup in earlier}
    before = next((contents for contents in known.values() if contents), None)
    if before and (lost := _more_rows([before], new)):
        _complain(command, f"fewer rows than in the backup before: {lost}")
    labelled = [b.path.name for b, contents in known.items() if contents and contents.labels]
    if labelled and not new.labels:
        _complain(
            command,
            f"{LABELS}/ holds no files, but did in {labelled[0]}; no old backup was removed. "
            "If that is right, delete by hand those that hold it",
        )
        return

    kept = to_keep([now, *(backup.made_at for backup in earlier)])
    unreadable: list[str] = []
    held: dict[str, Contents] = {}
    for backup, contents in known.items():
        if backup.made_at in kept:
            continue
        if contents is None:
            unreadable.append(backup.path.name)
        elif _more_rows([contents], new):
            held[backup.path.name] = contents
        else:
            backup.path.unlink()
            print(f"Removed the old backup {backup.path.name}")
    if unreadable:
        _complain(command, f"old backups that cannot be read were kept: {', '.join(unreadable)}")
    if held:
        _complain(
            command,
            "old backups were kept because they hold more rows than this one: "
            f"{_more_rows(held.values(), new)}. Once the loss is known to be right, delete them "
            f"by hand: {', '.join(held)}",
        )


def _more_rows(olds: Iterable[Contents], new: Contents) -> str:
    """The tables of which an old backup holds more rows, with the most any of them holds."""
    most: Rows = {}
    for old in olds:
        for table, count in old.rows.items():
            most[table] = max(count, most.get(table, 0))
    return ", ".join(
        f"{table} {new.rows.get(table, 0):,} rather than {count:,}"
        for table, count in most.items()
        if count > new.rows.get(table, 0)
    )


def _list(settings: BackupSettings) -> None:
    backups = _stored(settings.backup_dir)
    if not backups:
        print(f"No backups in {settings.backup_dir}")
    for backup in backups:
        size = backup.path.stat().st_size / 1_000_000
        print(f"{backup.path.name}  {backup.made_at:%Y-%m-%d %H:%M} UTC  {size:.1f} MB")
        contents = _contents_of(backup)
        if contents is None:
            print("  rows unknown: the file is damaged or incomplete")
        else:
            _print_rows(contents.rows)


def _restore(settings: BackupSettings, file: str, name: str) -> None:
    path = Path(file) if Path(file).is_file() else settings.backup_dir / file
    with tarfile.open(path, "r:") as tar, db.connect(settings.database_url) as conn:
        conn.autocommit = True
        expected = _contents(tar).rows
        labels = [
            member.replace(name=str(Path(member.name).relative_to(LABELS.name)))
            for member in _label_members(tar)
        ]
        if labels and LABELS_RESTORED.exists():
            raise Failure(f"{LABELS_RESTORED}/ exists already; move it away. Nothing was restored")
        for member in labels:
            # Raises for a path that leads out of the folder, before anything is restored.
            tarfile.data_filter(member, str(LABELS_RESTORED.resolve()))
        dump = _content(tar, DUMP)
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if exists:
            if _table_rows(conn, name):
                raise Failure(
                    f"the database {name} already has tables, so nothing was restored; "
                    "name another with --database"
                )
            # A database that was there cannot be dropped if the rows turn out wrong.
            _try_out(conn, dump, expected)
            _load(conn, name, dump, expected)
        else:
            _create(conn, name)
            try:
                _load(conn, name, dump, expected)
            except BaseException:
                _drop(conn, name)
                raise
        print(f"Restored {path.name} into the database {name}:")
        _print_rows(expected)
        if labels:
            LABELS_RESTORED.mkdir()
            tar.extractall(LABELS_RESTORED, members=labels, filter="data")
            print(f"Restored the labels into {LABELS_RESTORED}/")


def _stored(folder: Path) -> list[Backup]:
    """The folder's backups, the newest first; other files are not ours to list or remove."""
    backups = []
    for path in folder.iterdir():
        if match := FILE_NAME.fullmatch(path.name):
            try:
                made_at = datetime.strptime(match["made_at"], MADE_AT).replace(tzinfo=UTC)
            except ValueError:
                continue
            backups.append(Backup(path, match["database"], made_at))
    return sorted(backups, key=lambda backup: backup.made_at, reverse=True)


def _contents_of(backup: Backup) -> Contents | None:
    """What the backup holds, or None when the file is damaged or incomplete."""
    try:
        with tarfile.open(backup.path, "r:") as tar:
            return _contents(tar)
    except OSError, tarfile.TarError, Failure:
        return None


def _contents(tar: tarfile.TarFile) -> Contents:
    """Raises Failure when the file is not complete."""
    found = _label_files(tar)
    try:
        contents = _CONTENTS.validate_json(_content(tar, CONTENTS))
    except ValidationError as error:
        raise Failure(f"the file is damaged: its {CONTENTS} cannot be read") from error
    if not isinstance(contents, Contents):
        return Contents(rows=contents, labels=found)
    if contents.labels != found:
        raise Failure(
            f"the file is damaged: it holds {found} of {contents.labels} files of {LABELS}/"
        )
    return contents


def _label_members(tar: tarfile.TarFile) -> list[tarfile.TarInfo]:
    """The files and folders in local/, without local/ itself."""
    paths = [(member, Path(member.name).parts) for member in tar.getmembers()]
    return [m for m, parts in paths if parts[:1] == (LABELS.name,) and len(parts) > 1]


def _label_files(tar: tarfile.TarFile) -> int:
    return sum(not member.isdir() for member in _label_members(tar))


def _content(tar: tarfile.TarFile, name: str) -> bytes:
    """Raises Failure when the file holds no `name`."""
    try:
        file = tar.extractfile(name)
    except KeyError:
        file = None
    if file is None:
        raise Failure(f"the file is not a complete backup: it holds no {name}")
    return file.read()


def _add(tar: tarfile.TarFile, name: str, content: bytes, now: datetime) -> None:
    member = tarfile.TarInfo(name)
    member.size = len(content)
    member.mtime = int(now.timestamp())
    tar.addfile(member, io.BytesIO(content))


def _try_out(conn: psycopg.Connection, dump: bytes, expected: Rows | None = None) -> Rows:
    """Restore into a database of its own, dropped again whatever happens."""
    name = f"{conn.info.dbname[:40]}_trial_{uuid.uuid4().hex[:12]}"
    _create(conn, name)
    try:
        return _load(conn, name, dump, expected)
    finally:
        _drop(conn, name)


def _load(conn: psycopg.Connection, name: str, dump: bytes, expected: Rows | None) -> Rows:
    """Restore into the database `name`, and count. Raises Failure when the rows are not the
    expected ones: pg_restore can call a damaged dump without any table a success."""
    # In one transaction: whole or not at all.
    _client(conn, "pg_restore", f"--dbname={name}", "--single-transaction", content=dump)
    rows = _table_rows(conn, name)
    if expected is not None and rows != expected:
        wrong = sorted(t for t in rows.keys() | expected.keys() if rows.get(t) != expected.get(t))
        raise Failure(
            "the file is damaged: the restored rows are not those it was made with, in "
            f"{', '.join(wrong)}"
        )
    return rows


def _tables(conn: psycopg.Connection) -> list[tuple[str, str]]:
    return conn.execute(
        "SELECT schemaname, tablename FROM pg_tables"
        " WHERE schemaname <> 'information_schema' AND schemaname NOT LIKE 'pg\\_%'"
        " ORDER BY schemaname <> 'public', 1, 2"
    ).fetchall()


def _table_name(table: tuple[str, str]) -> str:
    schema, name = table
    return name if schema == "public" else f"{schema}.{name}"


def _table_rows(conn: psycopg.Connection, name: str) -> Rows:
    """The rows of each table in the database `name` on the same server."""
    with db.connect(make_conninfo(conn.info.dsn, password=conn.info.password, dbname=name)) as own:
        rows = {}
        for table in _tables(own):
            [(count,)] = own.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(*table))
            ).fetchall()
            rows[_table_name(table)] = count
        return rows


def _create(conn: psycopg.Connection, name: str) -> None:
    conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


def _drop(conn: psycopg.Connection, name: str) -> None:
    conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def _client(conn: psycopg.Connection, program: str, *options: str, content: bytes = b"") -> bytes:
    """Run a Postgres client in the server's own container, where its version matches and
    needs no password. Raises Failure."""
    if conn.info.host not in ("localhost", "127.0.0.1", "::1"):
        raise Failure(
            f"DATABASE_URL names the host {conn.info.host}; {COMMAND} works only with a "
            "Postgres container on this machine"
        )
    # By port rather than by compose service: it is certainly the server of DATABASE_URL, from
    # any directory, and CI's Postgres is no compose service.
    port = conn.info.port
    found = _docker("docker ps", "ps", "--filter", f"publish={port}/tcp", "--format", "{{.ID}}")
    containers = found.decode().split()
    if len(containers) != 1:
        raise Failure(
            f"{len(containers)} running containers publish port {port}, where one was expected: "
            "the Postgres that `docker compose up -d` starts"
        )
    user = f"--username={conn.info.user}"
    return _docker(program, "exec", "-i", containers[0], program, user, *options, content=content)


def _docker(name: str, *arguments: str, content: bytes = b"") -> bytes:
    try:
        done = subprocess.run(
            ["docker", *arguments],
            input=content,
            capture_output=True,
            timeout=CLIENT_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as error:
        raise Failure("docker was not found on the PATH; the backup needs it") from error
    except subprocess.TimeoutExpired as error:
        raise Failure(f"{name} did not finish within {CLIENT_TIMEOUT_SECONDS} seconds") from error
    if done.returncode != 0:
        raise Failure(f"{name} failed ({first_line(done.stderr.decode(errors='replace'))})")
    return done.stdout


def _database_name(text: str) -> str:
    # pg_restore would take "host=..." or a URL in the name's place for another server.
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", text):
        raise argparse.ArgumentTypeError(f"{text!r} is not a plain database name")
    return text


def _print_rows(rows: Rows) -> None:
    for table, count in rows.items():
        print(f"  {table}: {count:,}")


def _complain(command: str, problem: object) -> None:
    print(f"{command}: {problem}", file=sys.stderr)
