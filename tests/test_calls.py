"""The rules about calls and their numbers that Ingestion, the reading and the validation share."""

import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from earnings_signals.calls import eastern_date, matching_result, of_present_company


def test_a_moments_date_is_the_one_in_new_york():
    # Midnight there is 04:00 UTC in summer and 05:00 in winter.
    assert eastern_date(datetime(2026, 4, 1, 3, 59, tzinfo=UTC)) == date(2026, 3, 31)
    assert eastern_date(datetime(2026, 4, 1, 4, 0, tzinfo=UTC)) == date(2026, 4, 1)
    assert eastern_date(datetime(2026, 12, 1, 4, 59, tzinfo=UTC)) == date(2026, 11, 30)


def test_an_eps_result_matches_within_three_days_of_the_announcement(eps_result):
    reported = eps_result.reported_on

    assert matching_result([eps_result], reported + timedelta(days=3)) == eps_result
    assert matching_result([eps_result], reported - timedelta(days=3)) == eps_result
    assert matching_result([eps_result], reported + timedelta(days=4)) is None
    assert matching_result([eps_result], reported - timedelta(days=4)) is None
    assert matching_result([], reported) is None


def test_the_nearest_eps_result_matches(eps_result):
    reported = eps_result.reported_on
    other = eps_result.model_copy(update={"reported_on": reported + timedelta(days=2)})

    assert matching_result([other, eps_result], reported) == eps_result


@pytest.mark.parametrize("missing", ["reported_eps", "estimated_eps"])
def test_a_nearer_eps_result_without_both_numbers_does_not_match(eps_result, missing):
    reported = eps_result.reported_on
    incomplete = eps_result.model_copy(update={missing: None})
    complete = eps_result.model_copy(update={"reported_on": reported + timedelta(days=2)})

    assert matching_result([incomplete, complete], reported) == complete
    assert matching_result([incomplete], reported) is None


def test_the_eps_numbers_are_the_report_and_the_estimate(eps_result):
    assert eps_result.numbers == (Decimal("1.10"), Decimal("1.00"))


@pytest.mark.parametrize(
    "module", ["published", "validation_report", "checks", "call_state", "release_numbers", "store"]
)
def test_a_module_can_be_imported_first(module):
    """Other tests import `store` before them, which would hide a circular import."""
    command = [sys.executable, "-c", f"import earnings_signals.{module}"]
    assert subprocess.run(command, capture_output=True, text=True).stderr == ""


def reported_on(eps_result, *days: date) -> list:
    return [eps_result.model_copy(update={"period_end": d, "reported_on": d}) for d in days]


@pytest.mark.parametrize(("days", "kept"), [(270, 3), (271, 2)])
def test_results_before_a_gap_of_more_than_270_days_are_another_companys(eps_result, days, kept):
    first = date(2020, 4, 30)
    after = first + timedelta(days=days)
    results = reported_on(eps_result, first, after, after + timedelta(days=91))

    assert of_present_company(results) == results[-kept:]


def test_only_what_follows_the_last_gap_counts_whatever_the_order(eps_result):
    results = reported_on(
        eps_result, date(2026, 5, 1), date(2018, 5, 1), date(2026, 2, 1), date(2022, 5, 1)
    )

    assert of_present_company(results) == [results[0], results[2]]
    assert of_present_company([]) == []
