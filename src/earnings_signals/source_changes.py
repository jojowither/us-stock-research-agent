"""What a source changed after it had given it once. The new value is used as it is; this only
says so."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

import psycopg

from earnings_signals import store
from earnings_signals.freshness import clocks
from earnings_signals.store import Source, SourceVersion


@dataclass(frozen=True)
class SourceChange:
    # The Fiscal Quarter, or the period end of an EPS result.
    item: str
    old: Mapping[str, object]
    # None when the source gives it no more.
    new: Mapping[str, object] | None


def find_changes(
    versions: Sequence[SourceVersion], was_known: Callable[[SourceVersion], bool]
) -> list[SourceChange]:
    """The items among one Company's `versions`, oldest first, whose latest version differs from
    the last one that `was_known`. An item that came later is compared with its first version, and
    an EPS result only counts from its reported figure on: an estimate alone moves every week."""
    by_item: dict[str, list[SourceVersion]] = {}
    for version in versions:
        by_item.setdefault(version.item, []).append(version)
    changes = []
    for item, found in by_item.items():
        known = [version for version in found if was_known(version)]
        new = found[-1].value
        if known and known[-1].value == new:
            continue
        before = [version.value for version in known if _is_result(version.value)]
        ever = [version.value for version in found if _is_result(version.value)]
        old = before[-1] if before else ever[0] if ever else None
        if old is not None and old != new:
            changes.append(SourceChange(item, old, new))
    return changes


def _is_result(value: Mapping[str, object] | None) -> bool:
    return value is not None and value.get("reported_eps", "") is not None


# Another command holds its transaction for as long as it stores one Company, or a whole run.
WAIT_FOR_WRITERS = "10s"


def changes_to_list(conn: psycopg.Connection, *, will_save: bool) -> tuple[list[str], int | None]:
    """A line for each change since the last listing, and up to which row of the source history
    they are listed, for the caller to save; None when there is nothing to save. While another
    command is still storing, the changes wait for the next run, so that none is missed."""
    seen = store.changes_listed_until(conn)
    if seen is None:
        return [], None  # Only a dry run before the first run.
    if not will_save:
        return _describe_since(conn, seen), None
    try:
        with conn.transaction():
            until = store.history_end(conn, wait=WAIT_FOR_WRITERS)
            return _describe_since(conn, seen), until
    except psycopg.errors.LockNotAvailable:
        return [
            "What the sources changed is not listed, as another command is storing; the next run "
            "lists it."
        ], None


def _describe_since(conn: psycopg.Connection, seen: int) -> list[str]:
    """A line for each change since the row `seen` of the source history."""
    lines = []
    for source in Source:
        for ticker, versions in sorted(store.source_versions(conn, source).items()):
            for change in find_changes(versions, lambda version: version.id <= seen):
                lines.append(f"{ticker} {_describe(source, change)}")
    return lines


def _describe(source: Source, change: SourceChange) -> str:
    if source is Source.ANNOUNCEMENTS:
        old = _clock(change.old)
        new = "no longer stored" if change.new is None else f"now {_clock(change.new)}"
        return f"{change.item}: the time of the announcement changed: was {old}, {new}"
    new = "no longer stored" if change.new is None else f"now {_eps(change.new)}"
    return (
        f"quarter to {change.item}: the source changed the EPS result: was {_eps(change.old)}, "
        f"{new}"
    )


def _clock(value: Mapping[str, object]) -> str:
    return clocks(datetime.fromisoformat(str(value["announced_at"])))


def _eps(value: Mapping[str, object]) -> str:
    def figure(name: str) -> object:
        return "not given" if value[name] is None else value[name]

    return (
        f"{figure('reported_eps')} against an estimate of {figure('estimated_eps')}, reported "
        f"{value['report_time'] or 'at an unknown time'} on {value['reported_on']}"
    )
