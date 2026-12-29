"""Seam: by when somebody who runs everything by hand has to run it again. The days expected here
were worked out from the NYSE's calendar by hand."""

from datetime import UTC, date, datetime, timedelta

import pytest
from test_stopping_rule import call

from earnings_signals.calls import EASTERN, Announcement
from earnings_signals.next_run import OpenCall, coming_call, run_again_by
from earnings_signals.stopping_rule import read_before_the_result
from earnings_signals.trading_calendar import counting_deadline


def eastern(month: int, day: int, hour: int, minute: int = 0, year: int = 2027) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=EASTERN)


def announced(at: datetime, ticker: str = "NVDA", *, for_the_rule: bool = True) -> OpenCall:
    return OpenCall(ticker, "2027Q4", at, for_the_rule)


def test_both_deadlines_are_named_over_a_weekend_with_a_holiday():
    # A Friday evening; Monday the 18th is Martin Luther King Jr. Day.
    friday = eastern(1, 15, 16, 30)

    assert run_again_by([announced(friday)], friday + timedelta(hours=1)) == (
        "Run again by 2027-01-19 16:00 US Eastern (2027-01-20 05:00 Taiwan): then NVDA 2027Q4 is "
        "no longer In Time. By 2027-01-26 16:00 US Eastern (2027-01-27 05:00 Taiwan), NVDA 2027Q4 "
        "is lost for the Stopping Rule."
    )


def test_the_rules_deadline_is_the_moment_from_which_the_rule_drops_a_call():
    at = eastern(12, 28, 16, 30, year=2026)
    # Entry on the 29th, then the 30th, 31st, and in January the 4th, 5th and 6th.
    last = eastern(1, 6, 16)

    assert counting_deadline(at) == last

    measured = call(date(2026, 12, 28), 0.0)
    main = measured.main.model_copy(update={"exit_day": date(2027, 1, 6)})
    measured = measured.model_copy(update={"announced_at": at, "main": main})
    just_before = last - timedelta(seconds=1)
    assert read_before_the_result(measured.model_copy(update={"read_at": just_before}))
    assert not read_before_the_result(measured.model_copy(update={"read_at": last}))


def test_a_deadline_that_has_passed_is_not_named():
    calls = [announced(eastern(1, 13, 16, 30)), announced(eastern(1, 5, 8), "AMD")]

    # NVDA's entry day was the 14th; AMD's fifth Trading Day the 13th.
    line = run_again_by(calls, eastern(1, 15, 9))

    assert line == (
        "Run again by 2027-01-22 16:00 US Eastern (2027-01-23 05:00 Taiwan): then NVDA 2027Q4 is "
        "lost for the Stopping Rule."
    )


def test_the_first_of_each_kind_is_named():
    calls = [
        announced(eastern(1, 13, 16, 30)),
        announced(eastern(1, 14, 16, 30), "OKLO", for_the_rule=False),
        announced(eastern(1, 14, 16, 30), "AMD"),
    ]

    line = run_again_by(calls, eastern(1, 14, 17))

    assert "then AMD 2027Q4 and 1 more are no longer In Time. By 2027-01-22" in line
    assert line.endswith("NVDA 2027Q4 is lost for the Stopping Rule.")


def test_the_earlier_deadline_comes_first_whichever_kind_it_is():
    calls = [announced(eastern(1, 14, 8), "AMD"), announced(eastern(1, 6, 16, 30))]

    assert run_again_by(calls, eastern(1, 14, 9)) == (
        "Run again by 2027-01-14 16:00 US Eastern (2027-01-15 05:00 Taiwan): then NVDA 2027Q4 is "
        "lost for the Stopping Rule. By 2027-01-15 16:00 US Eastern (2027-01-16 05:00 Taiwan), "
        "AMD 2027Q4 is no longer In Time."
    )


def test_a_call_the_rule_does_not_count_has_only_the_other_deadline():
    watched = announced(eastern(1, 14, 8), "OKLO", for_the_rule=False)
    # Announced on the last day that does not count.
    too_early = announced(eastern(12, 24, 8, year=2026))

    assert run_again_by([watched], eastern(1, 14, 9)).endswith("OKLO 2027Q4 is no longer In Time.")
    assert "Stopping Rule" not in run_again_by([too_early], eastern(12, 24, 9, year=2026))


def test_with_nothing_due_it_says_so():
    # Its days are not in the calendar, which starts with 2026.
    long_ago = announced(eastern(11, 7, 16, year=2025))

    assert run_again_by([long_ago], eastern(1, 14, 17)) == (
        "No call is known or expected that a later run could lose."
    )


def releases(*days: date) -> list[Announcement]:
    """Announced at 16:30 on each day, for 2026Q4, 2027Q1 and so on."""
    quarters = ["2026Q4", "2027Q1", "2027Q2", "2027Q3"]
    return [
        Announcement(
            ticker="NVDA",
            fiscal_quarter=quarter,
            period_end=day,
            announced_at=datetime(day.year, day.month, day.day, 21, 30, tzinfo=UTC),
            accession_number="1",
            release_text="Made up.",
        )
        for quarter, day in zip(quarters, days, strict=True)
    ]


# Estimated for 2027-02-24.
NVDA = releases(date(2026, 2, 25), date(2026, 5, 20), date(2026, 8, 26), date(2026, 11, 18))


def test_a_coming_call_counts_from_a_week_before_its_estimated_day():
    found = coming_call(NVDA, eastern(12, 30, 9, year=2026))

    assert found is not None
    # The 17th at the earliest: entry on the 18th, the fifth day after it is the 25th.
    assert run_again_by([found], eastern(12, 30, 9, year=2026)) == (
        "Run again by 2027-02-18 16:00 US Eastern (2027-02-19 05:00 Taiwan): then NVDA 2027Q4 "
        "(not announced yet, expected about 2027-02-24, perhaps a week earlier) is no longer In "
        "Time. By 2027-02-25 16:00 US Eastern (2027-02-26 05:00 Taiwan), the same call is lost for "
        "the Stopping Rule."
    )


@pytest.mark.parametrize("now", [eastern(2, 23, 12), eastern(3, 23, 12)], ids=["due", "overdue"])
def test_a_call_that_can_come_any_moment_counts_from_now(now):
    found = coming_call(NVDA, now)

    assert found is not None
    assert found.announced_at == now


def test_without_a_day_of_last_year_a_call_counts_from_60_days_after_the_newest_one():
    [*_, newest] = NVDA

    found = coming_call([newest], eastern(12, 30, 9, year=2026))

    assert found is not None
    assert found == OpenCall("NVDA", "2027Q4", eastern(1, 17, 0), True, is_announced=False)
    assert "NVDA 2027Q4 (not announced yet) is no longer In Time" in run_again_by(
        [found], eastern(12, 30, 9, year=2026)
    )
    assert coming_call([], eastern(12, 30, 9, year=2026)) is None
