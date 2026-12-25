"""Seam: which versions of a source count as a change. Every figure is made up."""

from datetime import UTC, datetime

import pytest

from earnings_signals.source_changes import find_changes
from earnings_signals.store import SourceVersion

type Value = dict[str, object] | None

ESTIMATE: Value = {"reported_eps": None, "estimated_eps": 1.0}
MOVED: Value = {"reported_eps": None, "estimated_eps": 1.1}
FIRST: Value = {"reported_eps": 1.2, "estimated_eps": 1.1}
SECOND: Value = {"reported_eps": 0.9, "estimated_eps": 1.1}


def changes(known: list[Value], later: list[Value]) -> list[tuple[object, object]]:
    versions = [
        SourceVersion(number, "2026-03-31", value, datetime.now(UTC))
        for number, value in enumerate([*known, *later])
    ]
    found = find_changes(versions, lambda version: version.id < len(known))
    return [(dict(change.old), change.new and dict(change.new)) for change in found]


@pytest.mark.parametrize(
    ("known", "later", "expected"),
    [
        pytest.param([FIRST], [], [], id="nothing new"),
        pytest.param([FIRST], [SECOND], [(FIRST, SECOND)], id="another figure"),
        pytest.param([FIRST], [SECOND, FIRST], [], id="changed and changed back"),
        pytest.param([ESTIMATE], [MOVED, FIRST], [], id="an estimate that becomes a result"),
        pytest.param([ESTIMATE], [FIRST, SECOND], [(FIRST, SECOND)], id="came, then changed"),
        pytest.param([], [FIRST, SECOND], [(FIRST, SECOND)], id="nothing was known before"),
        pytest.param([FIRST], [None], [(FIRST, None)], id="removed"),
        pytest.param([FIRST, None], [], [], id="removed before"),
        pytest.param([FIRST, None], [SECOND], [(FIRST, SECOND)], id="removed, then another"),
        pytest.param([FIRST, None], [FIRST], [], id="removed, then the same"),
        pytest.param([FIRST], [None, FIRST], [], id="stored again"),
        pytest.param([FIRST], [ESTIMATE], [(FIRST, ESTIMATE)], id="the figure was withdrawn"),
    ],
)
def test_only_a_result_that_differs_from_the_known_one_is_a_change(known, later, expected):
    assert changes(known, later) == expected


def test_announcements_and_items_are_told_apart():
    at = datetime.now(UTC)
    versions = [
        SourceVersion(1, "2026Q1", {"announced_at": "a"}, at),
        SourceVersion(2, "2026Q2", {"announced_at": "b"}, at),
        SourceVersion(3, "2026Q2", {"announced_at": "c"}, at),
    ]

    [change] = find_changes(versions, lambda version: version.id < 3)

    assert (change.item, change.old, change.new) == (
        "2026Q2",
        {"announced_at": "b"},
        {"announced_at": "c"},
    )
