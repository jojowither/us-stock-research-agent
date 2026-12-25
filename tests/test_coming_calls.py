"""Seam: the Coming Calls as the API serves them, from a database of made-up Companies. The order
of requests, which goes by the same estimate, is tested in test_call_ingestion.py."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from signals_api_fixtures import READ_AT, ask_for, get

from earnings_signals import store
from earnings_signals.calls import EASTERN, Announcement, previous_quarter
from earnings_signals.coming_calls import ComingCall, ComingCalls, find_coming_calls
from earnings_signals.estimates import estimate_next
from earnings_signals.groups import Group, companies
from earnings_signals.readings import instructions_hash
from earnings_signals.release_instructions import release_instructions_hash
from earnings_signals.release_reading import Outlook, RevenueAmount, RevenueRange
from earnings_signals.signals import VALIDATED_MODEL, SignalKind
from stock_agent.db import Company, DailyPrice, save_share_prices

# A Sunday evening in New York, already Monday in UTC.
NOW = datetime(2027, 1, 25, 1, 0, tzinfo=UTC)
TODAY = date(2027, 1, 24)


def at(day: date, hour: int = 16) -> datetime:
    """Five minutes past the hour in New York."""
    return datetime(day.year, day.month, day.day, hour, 5, tzinfo=EASTERN)


@pytest.fixture
def company(earnings_database, announcement):
    """Store a Company whose 2025Q4 was announced on `a_year_ago`, and three quarters since."""

    def run(ticker: str, cik: int, a_year_ago: date, *, without_release: tuple[str, ...] = ()):
        quarter = "2026Q3"
        with psycopg.connect(earnings_database) as conn:
            store.add_company(conn, Company(cik=cik, ticker=ticker, name=f"{ticker} (made up)"))
            for weeks in (39, 26, 13, 0):
                update = {
                    "ticker": ticker,
                    "fiscal_quarter": quarter,
                    "announced_at": at(a_year_ago + timedelta(weeks=weeks)),
                    "accession_number": f"{cik}-{quarter}",
                }
                if quarter in without_release:
                    update["release_text"] = " \n"
                store.save_announcement(conn, cik, announcement.model_copy(update=update))
                quarter = previous_quarter(quarter)

    return run


def expected_on(day: date) -> date:
    """The announcement of a year ago that puts the estimate on `day`."""
    return day - timedelta(days=364)


@pytest.fixture
def coming(earnings_database):
    def run(now: datetime = NOW) -> ComingCalls:
        with psycopg.connect(earnings_database) as conn:
            return find_coming_calls(conn, now)

    return run


def only(found: ComingCalls) -> ComingCall:
    [call] = found.calls
    return call


# The estimate and the list


def test_a_company_is_expected_52_weeks_after_the_same_quarter_a_year_ago(company, coming):
    company("INTC", 2, date(2026, 1, 29))

    call = only(coming())

    assert (call.ticker, call.name) == ("INTC", "INTC (made up)")
    assert (call.industry, call.group) == ("semiconductors", Group.VALIDATION)
    assert call.fiscal_quarter == "2026Q4"
    assert call.last_year_on == date(2026, 1, 29)
    assert call.expected_on == date(2027, 1, 28)
    assert not call.overdue


@pytest.mark.parametrize(
    ("days", "listed", "overdue"),
    [
        (15, False, None),
        (14, True, False),
        (0, True, False),
        (-1, True, True),
        (-14, True, True),
        (-15, False, None),
    ],
)
def test_a_company_is_listed_from_14_days_before_to_14_days_after_its_day(
    company, coming, days, listed, overdue
):
    company("INTC", 2, expected_on(TODAY + timedelta(days=days)))

    found = coming()

    assert [call.overdue for call in found.calls] == ([overdue] if listed else [])
    # It has an estimate, so it is not named among those without one either.
    assert "INTC" not in [c.ticker for c in found.without_estimate]
    # Nobody goes missing without a word: its day says why it is not among the calls.
    assert [(c.ticker, c.expected_on) for c in found.not_listed] == (
        [] if listed else [("INTC", TODAY + timedelta(days=days))]
    )


def test_days_are_counted_in_new_york(company, coming, earnings_database):
    # 21:05 there on the 25th is the 26th in UTC.
    company("INTC", 2, expected_on(TODAY + timedelta(days=1)))
    with psycopg.connect(earnings_database) as conn:
        conn.execute(
            "UPDATE earnings.announcements SET announced_at = %s WHERE fiscal_quarter = '2025Q4'",
            (at(date(2026, 1, 26), hour=21),),
        )

    found = coming()

    assert found.as_of == TODAY
    assert only(found).expected_on == date(2027, 1, 25)


def test_an_estimate_on_a_holiday_is_left_there(company, coming):
    """The NYSE is closed on 2027-02-15. The Company will announce on another day of that week, but
    which one is not known, and the day is only right to about a week."""
    company("INTC", 2, date(2026, 2, 16))

    call = only(coming(datetime(2027, 2, 10, 17, tzinfo=UTC)))

    assert (call.expected_on, call.overdue) == (date(2027, 2, 15), False)
    # The Tuesday after the holiday: past the estimated day, and still listed.
    assert only(coming(datetime(2027, 2, 16, 17, tzinfo=UTC))).overdue


def test_a_moved_date_ends_the_wait_whether_early_or_late(company, coming, announce):
    company("INTC", 2, date(2026, 1, 29))
    company("AMD", 3, date(2026, 1, 20))
    assert [(c.ticker, c.overdue) for c in coming().calls] == [("AMD", True), ("INTC", False)]

    # INTC announces six days early, AMD three days late.
    announce("INTC", 2, {"2026Q4": at(date(2027, 1, 22))})
    announce("AMD", 3, {"2026Q4": at(date(2027, 1, 22))})

    # The next quarter's estimates are months away.
    assert coming().calls == []


def test_the_soonest_comes_first_across_both_groups(company, coming):
    company("NVDA", 1, expected_on(TODAY + timedelta(days=3)))
    company("OKLO", 2, expected_on(TODAY + timedelta(days=2)))
    company("AMD", 3, expected_on(TODAY + timedelta(days=3)))
    company("RTX", 4, expected_on(TODAY - timedelta(days=5)))

    assert [call.ticker for call in coming().calls] == ["RTX", "OKLO", "AMD", "NVDA"]


# Companies without an estimate


def test_a_company_without_last_years_announcement_is_named(company, coming, announce):
    company("INTC", 2, date(2026, 1, 29))
    announce("SPCX", 3, {"2026Q2": at(date(2026, 8, 4)), "2026Q3": at(date(2026, 10, 20))})

    found = coming()

    assert only(found).ticker == "INTC"
    named = {c.ticker: c for c in found.without_estimate}
    assert named["SPCX"].name == "SPCX (made up)"
    assert (named["SPCX"].industry, named["SPCX"].group) == ("space", Group.WATCH)
    # Also one with nothing stored at all: it must not go missing without a word.
    assert named["TXN"].name == "TXN"
    everyone = [ticker for group in Group for ticker in companies(group)]
    assert [c.ticker for c in found.without_estimate] == [t for t in everyone if t != "INTC"]


def test_a_quarter_dated_by_its_10q_gives_no_estimate(company, coming):
    """The 10-Q can come weeks after the news, so a year later its day would be too late."""
    company("OKLO", 2, date(2026, 1, 29), without_release=("2025Q4",))
    # A newest quarter without a release still says which quarter comes next.
    company("INTC", 3, date(2026, 1, 29), without_release=("2026Q3",))

    found = coming()

    assert (only(found).ticker, only(found).fiscal_quarter) == ("INTC", "2026Q4")
    assert "OKLO" in [c.ticker for c in found.without_estimate]


@pytest.mark.parametrize(
    ("days_after_the_newest", "is_plausible"),
    [(-30, False), (59, False), (60, True), (150, True), (151, False)],
)
def test_an_estimate_too_near_or_too_far_from_the_newest_announcement_is_none(
    announce, coming, days_after_the_newest, is_plausible
):
    """After a Company moved its fiscal year, the same quarter of last year is another season."""
    day = date(2027, 1, 28)
    newest = day - timedelta(days=days_after_the_newest)
    announce("INTC", 2, {"2025Q4": at(expected_on(day)), "2026Q3": at(newest)})

    found = coming(at(day))

    assert [c.ticker for c in found.calls] == (["INTC"] if is_plausible else [])
    assert ("INTC" in [c.ticker for c in found.without_estimate]) is not is_plausible


def test_without_any_announcement_nobody_is_named(coming):
    found = coming()

    assert (found.calls, found.without_estimate, found.not_listed) == ([], [], [])


def test_the_coming_quarter_goes_by_quarter_not_by_the_order_of_filing(announcement):
    """A Company can file an old quarter late, after a newer one."""

    def announced(quarter: str, day: date) -> Announcement:
        return announcement.model_copy(update={"fiscal_quarter": quarter, "announced_at": at(day)})

    stored = [
        announced("2025Q4", date(2026, 1, 29)),
        announced("2026Q3", date(2026, 10, 29)),
        announced("2026Q2", date(2026, 11, 5)),
    ]

    estimate = estimate_next(stored)

    assert estimate is not None
    assert (estimate.fiscal_quarter, estimate.expected_on) == ("2026Q4", date(2027, 1, 28))


# The last call


def read_last_call(database: str, reading, cik: int, ticker: str, quarter: str = "2026Q3", **more):
    update = {
        "ticker": ticker,
        "fiscal_quarter": quarter,
        "model": VALIDATED_MODEL,
        "instructions_hash": instructions_hash(),
        "release_accession": f"{cik}-2026Q3",
    }
    with psycopg.connect(database) as conn:
        store.save_reading(conn, cik, reading.model_copy(update=update | more), READ_AT)


def test_the_last_call_comes_with_its_reading(company, coming, earnings_database, reading):
    company("INTC", 2, date(2026, 1, 29))
    read_last_call(earnings_database, reading, 2, "INTC")

    last = only(coming()).last_call

    assert last is not None
    assert (last.fiscal_quarter, last.state) == ("2026Q3", "read")
    assert last.caution_score is not None and last.caution_score > 0
    assert last.signals is not None
    assert [s.kind for s in last.signals] == [SignalKind.CUSTOMER_DELAY]
    assert last.signals[0].evidence[0].quote
    # Read a month after the announcement.
    assert last.in_time is False
    assert last.record is not None and last.record.standing == "counts"


@pytest.mark.parametrize(
    ("asked", "state"),
    [
        (None, "not_asked_yet"),
        (False, "waiting_for_transcript"),
        (True, "waiting_for_previous_transcript"),
    ],
)
def test_an_unread_last_call_says_why_and_never_shows_0(company, coming, asked, state):
    company("INTC", 2, date(2026, 1, 29))
    if asked is not None:
        ask_for(2, "2026Q3", found=asked)

    last = only(coming()).last_call

    assert last is not None
    assert (last.fiscal_quarter, last.state) == ("2026Q3", state)
    assert (last.caution_score, last.flagged, last.signals) == (None, None, None)
    assert (last.read_at, last.in_time, last.record) == (None, None, None)


def test_an_older_reading_does_not_pass_for_the_last_calls(
    company, coming, earnings_database, reading
):
    company("INTC", 2, date(2026, 1, 29))
    read_last_call(earnings_database, reading, 2, "INTC", "2026Q2", release_accession="2-2026Q2")

    last = only(coming()).last_call

    assert last is not None
    assert (last.fiscal_quarter, last.caution_score) == ("2026Q3", None)
    assert last.previous_score is not None


def test_a_reading_from_before_the_announcement_is_not_the_last_call(
    company, coming, earnings_database, reading
):
    """`signals-read --quarter` reads a call whose announcement is not stored yet."""
    company("INTC", 2, date(2026, 1, 29))
    read_last_call(earnings_database, reading, 2, "INTC", "2026Q4", release_accession=None)

    call = only(coming())

    assert call.last_call is not None
    assert (call.fiscal_quarter, call.last_call.fiscal_quarter) == ("2026Q4", "2026Q3")


def test_the_outlook_is_given_for_an_unread_call_too(
    company, coming, earnings_database, release_reading
):
    company("INTC", 2, date(2026, 1, 29))
    revenue = RevenueRange(low=Decimal(95), high=Decimal(105), quote="Made up.")
    outlook = Outlook(period="2026Q4", revenue=revenue)
    read = release_reading.model_copy(
        update={
            "ticker": "INTC",
            "fiscal_quarter": "2026Q3",
            "gives_outlook": True,
            "next_quarter": outlook,
            "model": VALIDATED_MODEL,
            "instructions_hash": release_instructions_hash(),
            "release_accession": "2-2026Q3",
        }
    )
    with psycopg.connect(earnings_database) as conn:
        store.save_release_reading(conn, 2, read)

    last = only(coming()).last_call

    assert last is not None and last.caution_score is None
    assert last.release.next_quarter is not None
    assert last.release.next_quarter.revenue is not None
    assert last.release.next_quarter.revenue.quote == "Made up."


def test_an_unread_last_call_is_set_against_the_outlook_before_it(
    company, coming, earnings_database, release_reading
):
    company("INTC", 2, date(2026, 1, 29))
    expected = RevenueRange(low=Decimal(95), high=Decimal(105), quote="Made up.")
    counting = {
        "ticker": "INTC",
        "model": VALIDATED_MODEL,
        "instructions_hash": release_instructions_hash(),
    }
    before = {
        "fiscal_quarter": "2026Q2",
        "gives_outlook": True,
        "revenue": RevenueAmount(value=Decimal(98), quote="Made up."),
        "next_quarter": Outlook(period="2026Q3", revenue=expected),
        "release_accession": "2-2026Q2",
    }
    last = {
        "fiscal_quarter": "2026Q3",
        "revenue": RevenueAmount(value=Decimal(90), quote="Made up."),
        "release_accession": "2-2026Q3",
    }
    with psycopg.connect(earnings_database) as conn:
        for update in (before, last):
            store.save_release_reading(
                conn, 2, release_reading.model_copy(update=counting | update)
            )

    call = only(coming()).last_call

    assert call is not None and call.caution_score is None
    assert call.outlook_result is not None
    assert call.outlook_result.quarter_before == "2026Q2"
    [revenue] = call.outlook_result.figures
    assert (revenue.against, revenue.percent_from_midpoint) == ("below", pytest.approx(-10))


# Past reactions


def save_prices(database: str, cik: int, closes: dict[date, int]) -> None:
    with psycopg.connect(database) as conn:
        prices = [DailyPrice(day, Decimal(close), Decimal(close)) for day, close in closes.items()]
        save_share_prices(conn, cik, prices)


def around(day: date, before: int, on: int, after: int) -> dict[date, int]:
    return {day - timedelta(days=1): before, day: on, day + timedelta(days=1): after}


def test_past_reactions_come_one_by_one_with_the_days_each_covers(
    company, coming, earnings_database
):
    # All Thursdays. After the close, the reaction runs from that day's close to the next one's.
    company("INTC", 2, date(2026, 1, 29))
    with psycopg.connect(earnings_database) as conn:
        # Before the open: from the day before to the day after.
        conn.execute(
            "UPDATE earnings.announcements SET announced_at = %s WHERE fiscal_quarter = '2026Q2'",
            (at(date(2026, 7, 30), hour=7),),
        )
    save_prices(
        earnings_database,
        2,
        around(date(2026, 1, 29), 100, 100, 90)
        | around(date(2026, 7, 30), 100, 110, 120)
        | around(date(2026, 10, 29), 100, 200, 210),
    )
    # 2026Q1 was announced on Trading Days on which only another Company has prices.
    with psycopg.connect(earnings_database) as conn:
        store.add_company(conn, Company(cik=3, ticker="AMD", name="AMD (made up)"))
    save_prices(earnings_database, 3, around(date(2026, 4, 30), 100, 100, 100))

    reactions = only(coming()).past_reactions

    assert [(r.fiscal_quarter, r.reaction_days) for r in reactions] == [
        ("2026Q3", 1),
        ("2026Q2", 2),
        ("2025Q4", 1),
    ]
    assert [r.reaction for r in reactions] == [pytest.approx(x) for x in (5, 20, -10)]
    assert reactions[0].announced_at == at(date(2026, 10, 29))
    assert [r.reaction_vs_peers for r in reactions] == [None] * 3
    assert not any(r.reported_earlier for r in reactions)


def test_at_most_five_past_reactions_are_given(company, coming, earnings_database, announce):
    company("INTC", 2, date(2026, 1, 29))
    older = {
        quarter: at(date(2026, 1, 29) - timedelta(weeks=13 * count))
        for count, quarter in enumerate(("2025Q3", "2025Q2", "2025Q1"), start=1)
    }
    announce("INTC", 2, older)
    closes: dict[date, int] = {}
    for count in range(-3, 4):
        closes |= around(date(2026, 1, 29) + timedelta(weeks=13 * count), 100, 100, 110)
    save_prices(earnings_database, 2, closes)

    reactions = only(coming()).past_reactions

    assert [r.fiscal_quarter for r in reactions] == [
        *["2026Q3", "2026Q2", "2026Q1", "2025Q4", "2025Q3"]
    ]


# The address


def test_the_address_serves_todays_list(company):
    today = datetime.now(EASTERN).date()
    company("INTC", 2, expected_on(today + timedelta(days=1)))

    body = get("/signals/coming").json()

    [call] = body["calls"]
    assert call["expected_on"] == (today + timedelta(days=1)).isoformat()
    assert call["last_call"]["caution_score"] is None
    listing = get("/signals/calls?group=validation").json()
    assert (body["weights"], body["flag_score"]) == (listing["weights"], listing["flag_score"])


def test_a_stored_row_of_another_form_is_a_503(company, earnings_database):
    company("INTC", 2, date(2026, 1, 29))
    with psycopg.connect(earnings_database) as conn:
        conn.execute("UPDATE earnings.announcements SET fiscal_quarter = 'Q3' || fiscal_quarter")

    response = get("/signals/coming")

    assert response.status_code == 503
    assert "an announcement of INTC is stored in an older format" in response.json()["detail"]
