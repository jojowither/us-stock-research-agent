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
from pydantic import TypeAdapter, ValidationError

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

# A backup is a tar file, not compressed again: the dump already is.
FILE_NAME = "stock-%Y%m%dT%H%M%SZ.tar"
DUMP = "stock.dump"
ROWS = "rows.json"

type Rows = dict[str, int]
_ROWS = TypeAdapter(Rows)


@dataclass(frozen=True)
class Backup:
    path: Path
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
    return _reported(COMMAND, lambda: _back_up(settings, clock(), COMMAND))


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
        newest = next(iter(_stored(settings.backup_dir)), None)
        due = newest is None or now - newest.made_at > DUE_AFTER
        if dry_run:
            state = "Would make a backup" if due else "No backup is due"
            made = "there is none yet" if newest is None else f"the newest is {_describe(newest)}"
            print(f"{state}: {made}.")
        elif due:
            _back_up(settings, now, command)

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


def _back_up(settings: BackupSettings, now: datetime, command: str) -> None:
    """Raises Failure and what `_reported` reports; then no file is left and none removed."""
    earlier = _stored(settings.backup_dir)
    path = settings.backup_dir / now.astimezone(UTC).strftime(FILE_NAME)
    partial = path.with_name(f"{path.name}.partial")
    with db.connect(settings.database_url) as conn:
        conn.autocommit = True
        dump = _client(conn, "pg_dump", "--format=custom", conn.info.dbname)
        try:
            with tarfile.open(partial, "w") as tar:
                _add(tar, DUMP, dump, now)
            # Read back from the folder, so that what is tried is what is kept.
            with tarfile.open(partial, "r:") as tar:
                rows = _try_out(conn, _content(tar, DUMP))
            with tarfile.open(partial, "a", dereference=True) as tar:
                _add(tar, ROWS, _ROWS.dump_json(rows), now)
                if LABELS.is_dir():
                    tar.add(LABELS, arcname=LABELS.name)
            with partial.open("rb+") as file:
                fsync(file.fileno())
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)
    print(f"Backed up {len(rows)} tables, {sum(rows.values()):,} rows, to {path}")

    if earlier and (doubt := _doubt(earlier[0], rows)):
        _complain(command, f"{doubt}; no old backup was removed")
        return
    kept = to_keep(backup.made_at for backup in _stored(settings.backup_dir))
    for backup in earlier:
        if backup.made_at not in kept:
            backup.path.unlink()
            print(f"Removed the old backup {backup.path.name}")


def _doubt(before: Backup, rows: Rows) -> str | None:
    """Why the old backups may still be needed: a table lost rows, or nobody can tell."""
    rows_before = _rows_of(before)
    if rows_before is None:
        return f"{before.path.name} does not say how many rows it holds, so none were compared"
    fewer = [
        f"{table} {rows.get(table, 0):,} rather than {count:,}"
        for table, count in rows_before.items()
        if rows.get(table, 0) < count
    ]
    return f"fewer rows than in the backup before: {', '.join(fewer)}" if fewer else None


def _list(settings: BackupSettings) -> None:
    backups = _stored(settings.backup_dir)
    if not backups:
        print(f"No backups in {settings.backup_dir}")
    for backup in backups:
        size = backup.path.stat().st_size / 1_000_000
        print(f"{backup.path.name}  {backup.made_at:%Y-%m-%d %H:%M} UTC  {size:.1f} MB")
        rows = _rows_of(backup)
        if rows is None:
            print("  rows unknown: the file is damaged or incomplete")
        else:
            _print_rows(rows)


def _restore(settings: BackupSettings, file: str, name: str) -> None:
    path = Path(file) if Path(file).is_file() else settings.backup_dir / file
    with tarfile.open(path, "r:") as tar, db.connect(settings.database_url) as conn:
        conn.autocommit = True
        labels = [
            member.replace(name=str(LABELS_RESTORED / Path(member.name).relative_to(LABELS.name)))
            for member in tar.getmembers()
            if Path(member.name).parts[:1] == (LABELS.name,)
        ]
        if labels and LABELS_RESTORED.exists():
            raise Failure(f"{LABELS_RESTORED}/ exists already; move it away. Nothing was restored")
        dump = _content(tar, DUMP)
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if exists:
            if _table_rows(conn, name):
                raise Failure(
                    f"the database {name} already has tables, so nothing was restored; "
                    "name another with --database"
                )
            rows = _load(conn, name, dump)
        else:
            _create(conn, name)
            try:
                rows = _load(conn, name, dump)
            except BaseException:
                _drop(conn, name)
                raise
        print(f"Restored {path.name} into the database {name}:")
        _print_rows(rows)
        if labels:
            tar.extractall(members=labels, filter="data")
            print(f"Restored the labels into {LABELS_RESTORED}/")


def _stored(folder: Path) -> list[Backup]:
    """The folder's backups, the newest first; other files are not ours to list or remove."""
    backups = []
    for path in folder.iterdir():
        try:
            made_at = datetime.strptime(path.name, FILE_NAME).replace(tzinfo=UTC)
        except ValueError:
            continue
        backups.append(Backup(path, made_at))
    return sorted(backups, key=lambda backup: backup.made_at, reverse=True)


def _rows_of(backup: Backup) -> Rows | None:
    """The rows of each table, or None when the file does not say."""
    try:
        with tarfile.open(backup.path, "r:") as tar:
            return _ROWS.validate_json(_content(tar, ROWS))
    except OSError, tarfile.TarError, Failure, ValidationError:
        return None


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


def _try_out(conn: psycopg.Connection, dump: bytes) -> Rows:
    """Restore into a database of its own, dropped again whatever happens."""
    name = f"{conn.info.dbname[:40]}_trial_{uuid.uuid4().hex[:12]}"
    _create(conn, name)
    try:
        return _load(conn, name, dump)
    finally:
        _drop(conn, name)


def _load(conn: psycopg.Connection, name: str, dump: bytes) -> Rows:
    """Restore into the database `name`, whole or not at all."""
    _client(
        conn,
        "pg_restore",
        f"--dbname={name}",
        "--exit-on-error",
        "--single-transaction",
        content=dump,
    )
    return _table_rows(conn, name)


def _table_rows(conn: psycopg.Connection, name: str) -> Rows:
    """The rows of each table in the database `name` on the same server."""
    with db.connect(make_conninfo(conn.info.dsn, password=conn.info.password, dbname=name)) as own:
        tables = own.execute(
            "SELECT schemaname, tablename FROM pg_tables"
            " WHERE schemaname <> 'information_schema' AND schemaname NOT LIKE 'pg\\_%'"
            " ORDER BY schemaname <> 'public', 1, 2"
        ).fetchall()
        rows = {}
        for schema, table in tables:
            [(count,)] = own.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, table))
            ).fetchall()
            rows[table if schema == "public" else f"{schema}.{table}"] = count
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


def _describe(backup: Backup) -> str:
    return f"from {backup.made_at:%Y-%m-%d %H:%M} UTC"


def _print_rows(rows: Rows) -> None:
    for table, count in rows.items():
        print(f"  {table}: {count:,}")


def _complain(command: str, problem: object) -> None:
    print(f"{command}: {problem}", file=sys.stderr)
