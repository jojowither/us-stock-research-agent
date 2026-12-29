"""Seam: the simulation behind what the Stopping Rule can show, which computes the validation's
interval again for speed. Every return here is made up."""

import importlib.util
import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest

from earnings_signals.returns import Outcome, increment_interval

SCRIPT = Path(__file__).parents[1] / "scripts" / "simulate_stopping_rule.py"
spec = importlib.util.spec_from_file_location("simulate_stopping_rule", SCRIPT)
assert spec is not None and spec.loader is not None
simulation = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = simulation
spec.loader.exec_module(simulation)


@pytest.mark.parametrize(
    ("calls", "share", "weeks", "flagged_weeks"),
    [
        (120, 0.2, 30, 30),
        (200, 0.1, 40, 40),
        (60, 0.3, 14, 14),
        (120, 0.2, 5, 5),
        (120, 0.02, 30, 30),
        (300, 0.8, 30, 3),
    ],
    ids=["many", "few flagged", "short", "few weeks", "too few flagged", "flagged in few weeks"],
)
def test_the_simulated_interval_is_that_of_the_validation(calls, share, weeks, flagged_weeks):
    rng = random.Random(calls + weeks)
    days = [rng.randrange(weeks * 7) for _ in range(calls)]
    outcomes = [
        Outcome(
            avoided=day < flagged_weeks * 7 and rng.random() < share,
            peer_relative=rng.gauss(0, 8),
            announced_on=date(2027, 1, 4) + timedelta(days=day),
        )
        for day in days
    ]
    iso = [outcome.announced_on.isocalendar() for outcome in outcomes]

    low = simulation.lower_end(
        np.array([year * 100 + week for year, week, _ in iso]),
        np.array([outcome.avoided for outcome in outcomes]),
        np.array([outcome.peer_relative for outcome in outcomes]),
    )

    expected = increment_interval(outcomes)
    assert (low is None) == (expected is None)
    if expected is not None:
        assert low == pytest.approx(expected[0], abs=1e-4)


def test_a_company_counts_from_its_own_first_day_and_none_after_the_end(tmp_path, monkeypatch):
    inputs = json.loads(simulation.INPUT.read_text(encoding="utf-8"))
    # A year later 2026-12-30 and 2027-12-22, two years later 2027-12-29 and 2028-12-20; and the
    # last one 2028-12-27, too late to be known by the end.
    days = ["2025-12-31", "2026-12-23", "2026-12-30"]
    inputs["results_days"] = dict.fromkeys(inputs["results_days"], days)
    monkeypatch.setattr(simulation, "INPUT", tmp_path / "inputs.json")
    simulation.INPUT.write_text(json.dumps(inputs), encoding="utf-8")

    calls = simulation.calls_of(simulation.Case(150, "size", 0.1, 0.0))

    first = {ticker for own in simulation.FIRST_VALIDATION_GROUP.values() for ticker in own}
    later = {date(2027, 12, 22), date(2027, 12, 29), date(2028, 12, 20)}
    assert len({call.ticker for call in calls}) == 150
    assert {call.day for call in calls if call.ticker in first} == {date(2026, 12, 30)} | later
    assert {call.day for call in calls if call.ticker not in first} == later


def test_the_published_inputs_hold_no_single_return():
    inputs = json.loads(simulation.INPUT.read_text(encoding="utf-8"))

    assert set(inputs) == {
        "about",
        "percent_sd",
        "kurtosis",
        "size_slope",
        "watch_group_ratio",
        "same_week_correlation",
        "same_week_correlation_95",
        "results_days",
    }
