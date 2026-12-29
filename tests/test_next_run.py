"""Seam: by when somebody who runs everything by hand has to run it again. The days expected here
were worked out from the NYSE's calendar by hand."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from test_stopping_rule import call

from earnings_signals.calls import EASTERN, Announcement
from earnings_signals.next_run import Capacity, OpenCall, coming_call, run_again_by
from earnings_signals.stopping_rule import read_before_the_result
from earnings_signals.trading_calendar import counting_deadline


def eastern(month: int, day: int, hour: int, minute: int = 0, year: int = 2027) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=EASTERN)


def line(calls: list[OpenCall], now: datetime, *, used: int = 0, limit: int = 15) -> str:
    return run_again_by(calls, now, Capacity(daily=25, used_today=used, readings=limit))


def announced(at: datetime, ticker: str = "NVDA", *, for_the_rule: bool = True) -> OpenCall:
    return OpenCall(ticker, "2027Q4", at, for_the_rule)


def test_both_deadlines_are_named_over_a_weekend_with_a_holiday():
    # A Friday evening; Monday the 18th is Martin Luther King Jr. Day.
    friday = eastern(1, 15, 16, 30)

    assert line([announced(friday)], friday + timedelta(hours=1)) == (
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
    said = line(calls, eastern(1, 15, 9))

    assert said == (
        "Run again by 2027-01-22 16:00 US Eastern (2027-01-23 05:00 Taiwan): then NVDA 2027Q4 is "
        "lost for the Stopping Rule."
    )


def test_the_first_of_each_kind_is_named():
    calls = [
        announced(eastern(1, 13, 16, 30)),
        announced(eastern(1, 14, 16, 30), "OKLO", for_the_rule=False),
        announced(eastern(1, 14, 16, 30), "AMD"),
    ]

    said = line(calls, eastern(1, 14, 17))

    assert "then AMD 2027Q4 and 1 more are no longer In Time. By 2027-01-22" in said
    assert said.endswith("NVDA 2027Q4 is lost for the Stopping Rule.")


def test_the_earlier_deadline_comes_first_whichever_kind_it_is():
    calls = [announced(eastern(1, 14, 8), "AMD"), announced(eastern(1, 6, 16, 30))]

    assert line(calls, eastern(1, 14, 9)) == (
        "Run again by 2027-01-14 16:00 US Eastern (2027-01-15 05:00 Taiwan): then NVDA 2027Q4 is "
        "lost for the Stopping Rule. By 2027-01-15 16:00 US Eastern (2027-01-16 05:00 Taiwan), "
        "AMD 2027Q4 is no longer In Time."
    )


def test_a_call_the_rule_does_not_count_has_only_the_other_deadline():
    watched = announced(eastern(1, 14, 8), "OKLO", for_the_rule=False)
    # Announced on the last day that does not count.
    too_early = announced(eastern(12, 24, 8, year=2026))

    assert line([watched], eastern(1, 14, 9)).endswith("OKLO 2027Q4 is no longer In Time.")
    assert "Stopping Rule" not in line([too_early], eastern(12, 24, 9, year=2026))


def test_with_nothing_due_it_says_so():
    # Its days are not in the calendar, which starts with 2026.
    long_ago = announced(eastern(11, 7, 16, year=2025))

    assert line([long_ago], eastern(1, 14, 17)) == (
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
    assert line([found], eastern(12, 30, 9, year=2026)) == (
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
    assert "NVDA 2027Q4 (not announced yet) is no longer In Time" in line(
        [found], eastern(12, 30, 9, year=2026)
    )
    assert coming_call([], eastern(12, 30, 9, year=2026)) is None


def many(count: int, at: datetime, *, to_fetch: tuple[str, ...] = ()) -> list[OpenCall]:
    return [OpenCall(f"T{n:02}", "2027Q4", at, True, to_fetch=to_fetch) for n in range(count)]


# A Monday evening: In Time until Tuesday, for the Stopping Rule until Tuesday the 2nd of February.
MONDAY = eastern(1, 25, 16, 30)
A_DAY_LATER = MONDAY + timedelta(days=1)


def test_the_days_of_requests_move_the_date_forward():
    calls = many(60, MONDAY, to_fetch=("2027Q4",))

    # 25 on Sunday, 25 on Monday and 10 on Tuesday.
    assert line(calls, A_DAY_LATER, limit=60) == (
        "Run again by 2027-01-31 16:00 US Eastern (2027-02-01 05:00 Taiwan) and then every day: "
        "then T50 2027Q4 and 9 more are lost for the Stopping Rule."
    )


def test_a_previous_transcript_takes_a_request_too():
    calls = many(30, MONDAY, to_fetch=("2027Q3", "2027Q4"))

    assert line(calls, A_DAY_LATER, limit=60).startswith("Run again by 2027-01-31 16:00")


def test_the_requests_of_today_that_are_used_do_not_count():
    calls = many(30, MONDAY, to_fetch=("2027Q4",))
    # The last day but one: 24 of today's requests and 25 of tomorrow's would do.
    now = eastern(2, 1, 9)

    assert "every day" in line(calls, now, used=1, limit=60)
    assert line(calls, now, used=20, limit=60).startswith(
        "Run again by 2027-02-01 16:00 US Eastern (2027-02-02 05:00 Taiwan) and then every day"
    )
    assert line(calls, now, used=21, limit=60).endswith(
        "Even with a run every day from now on, T29 2027Q4 is lost for the Stopping Rule."
    )


def test_the_runs_of_readings_move_the_date_and_a_limit_that_is_enough_is_named():
    calls = many(40, MONDAY)

    assert line(calls, A_DAY_LATER, limit=15) == (
        "Run again by 2027-01-31 16:00 US Eastern (2027-02-01 05:00 Taiwan) and then every day: "
        "then T30 2027Q4 and 9 more are lost for the Stopping Rule. 15 readings a run are too few "
        "for later dates or for all calls: --limit 45, or 3 runs a day, should do."
    )
    assert line(calls, A_DAY_LATER, limit=45).startswith("Run again by 2027-02-02 16:00")


def coming(ticker: str, expected_on: date, now: datetime, *, for_the_rule: bool = True) -> OpenCall:
    earliest = datetime(expected_on.year, expected_on.month, expected_on.day, tzinfo=EASTERN)
    earliest -= timedelta(days=7)
    return OpenCall(ticker, "2027Q4", max(now, earliest), for_the_rule, False, expected_on)


def test_while_calls_are_expected_no_date_is_over_a_week_ahead():
    now = eastern(1, 11, 20)
    weekly = (
        "2027-01-18 20:00 US Eastern (2027-01-19 09:00 Taiwan): calls are expected, and one can "
        "come earlier than estimated."
    )

    # Three weeks ahead, and one day more.
    assert line([coming("NVDA", date(2027, 2, 1), now)], now) == f"Run again by {weekly}"
    assert "2027-01-27 16:00" in line([coming("NVDA", date(2027, 2, 2), now)], now)
    # The first date is near, the other one is not.
    both = [announced(eastern(1, 11, 17), "OKLO", for_the_rule=False)]
    both.append(coming("NVDA", date(2027, 2, 1), now))
    assert line(both, now) == (
        "Run again by 2027-01-12 16:00 US Eastern (2027-01-13 05:00 Taiwan): then OKLO 2027Q4 is "
        f"no longer In Time. For the Stopping Rule, run again by {weekly}"
    )


def test_a_call_counts_from_the_last_look_and_not_from_now():
    """It can have come at any moment since: the look was on Monday evening, now is Wednesday."""
    found = coming_call(NVDA, eastern(2, 22, 20))

    assert found is not None
    said = line([found], eastern(2, 24, 9))
    # In Time still if it came on Tuesday, for the rule if it came right after the look.
    assert "by 2027-02-24 16:00 US Eastern" in said
    assert "2027-03-01 16:00 US Eastern" in said or "2027-03-02 16:00 US Eastern" in said


def test_a_run_that_could_do_nothing_is_not_asked_for():
    """The requests of the day are used, and what is not announced yet can come only after now."""
    now = eastern(2, 1, 17)
    calls = many(25, MONDAY, to_fetch=("2027Q4",))
    calls += [
        replace(coming(f"NEW{n}", date(2027, 2, 2), now), to_fetch=("2027Q4",)) for n in range(5)
    ]
    calls += [coming("FREE", date(2027, 2, 2), now)]

    said = line(calls, now, used=25, limit=60)

    assert said.startswith("Run again by 2027-02-02 16:00 US Eastern")
    assert "2027-02-01" not in said


def test_coming_calls_are_not_all_taken_to_come_on_one_day():
    now = eastern(1, 25, 20)
    calls = [
        replace(coming(f"T{n:02}", date(2027, 1, 27), now), to_fetch=("2027Q4",)) for n in range(60)
    ]

    said = line(calls, now, limit=60)

    # 22 on Monday; the others come on Tuesday and Wednesday.
    assert said.startswith("Run again by 2027-01-26 16:00 US Eastern")
    assert "perhaps a week earlier) and 21 more are no longer In Time" in said
    assert "Stopping Rule" in said
