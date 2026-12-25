"""Every reading of a release names the checks it was made under. This fails when the checks give
another outcome and their version is the same: readings made before would go on counting."""

import json

import pytest
import release_cases
from release_cases import STORED, outcomes_now, problem

from earnings_signals.release_instructions import CHECKS_VERSION

BEFORE = {"checks_version": 7, "outcomes": {"a dividend": {"eps_gaap": "0.25"}}}
AFTER = {"a dividend": {"eps_gaap": "refused"}}


def test_no_check_gives_another_outcome_under_the_same_version():
    found = problem(json.loads(STORED.read_text("utf-8")), CHECKS_VERSION, outcomes_now())

    assert found is None, found


def test_the_message_names_the_case_and_every_step():
    found = problem(BEFORE, 7, AFTER)

    assert found is not None
    for part in (
        "a dividend: {'eps_gaap': '0.25'} -> {'eps_gaap': 'refused'}",
        "raise CHECKS_VERSION in src/earnings_signals/release_instructions.py",
        "uv run python tests/release_cases.py",
        "signals-replay-releases",
    ):
        assert part in found


@pytest.mark.parametrize(
    ("version", "now"),
    [
        (8, AFTER),
        (8, BEFORE["outcomes"]),
        (7, BEFORE["outcomes"] | {"a new case": {"eps_gaap": "1.10"}}),
    ],
)
def test_a_raised_version_or_a_new_case_only_has_to_be_stored(version, now):
    found = problem(BEFORE, version, now)

    assert found is not None
    assert "raise CHECKS_VERSION" not in found


def test_the_outcomes_are_not_stored_over_changed_ones_without_a_new_version(
    tmp_path, monkeypatch, capsys
):
    stored = tmp_path / "outcomes.json"
    stored.write_text(json.dumps(BEFORE), encoding="utf-8")
    monkeypatch.setattr(release_cases, "STORED", stored)
    monkeypatch.setattr(release_cases, "outcomes_now", lambda: AFTER)

    monkeypatch.setattr(release_cases, "CHECKS_VERSION", 7)
    assert release_cases.main() == 1
    assert json.loads(stored.read_text("utf-8")) == BEFORE
    assert "raise CHECKS_VERSION" in capsys.readouterr().err

    monkeypatch.setattr(release_cases, "CHECKS_VERSION", 8)
    assert release_cases.main() == 0
    assert json.loads(stored.read_text("utf-8")) == {"checks_version": 8, "outcomes": AFTER}
