"""Which calls the API lists, when and with what each was read, and what its release says."""

import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from signals_api_fixtures import READ_AT, get
from signals_fixtures import as_before_the_logs, change_log

from earnings_signals import store
from earnings_signals.eps_pairs import describe_recent
from earnings_signals.hand_check import HandCheck
from earnings_signals.readings import instructions_hash
from earnings_signals.release_instructions import release_instructions_hash
from earnings_signals.release_reading import (
    Amount,
    Outlook,
    Range,
    ReleaseReading,
    RevenueAmount,
    RevenueRange,
)
from earnings_signals.signals import VALIDATED_MODEL, CallReading, Guidance, SignalKind
from stock_agent.db import Company, DailyPrice, save_share_prices

DELAY, TONE = SignalKind.CUSTOMER_DELAY, SignalKind.CAUTIOUS_TONE


def listed(quarters: str) -> dict:
    return get(f"/signals/calls?group=validation&quarters={quarters}").json()


def names(quarters: str) -> list[tuple[str, str]]:
    return [(c["ticker"], c["fiscal_quarter"]) for c in listed(quarters)["calls"]]


@pytest.fixture
def quarters(save, announce):
    """AMD flagged two quarters ago, and its newest call not read; INTC never flagged."""
    save("AMD", 2, "2026Q1", date(2026, 5, 5), DELAY)
    save("AMD", 2, "2026Q2", date(2026, 8, 4), TONE)
    announce("AMD", 2, {"2026Q3": datetime(2026, 11, 3, 21, tzinfo=UTC)})
    save("INTC", 3, "2026Q2", date(2026, 7, 23))
    save("INTC", 3, "2026Q3", date(2026, 10, 22), TONE)


def test_the_newest_calls_are_listed_unless_told_otherwise(quarters):
    assert names("newest") == [("AMD", "2026Q3"), ("INTC", "2026Q3")]
    assert get("/signals/calls?group=validation").json() == listed("newest")


def test_every_read_quarter_is_listed_newest_announcement_first(quarters):
    assert names("read") == [
        ("INTC", "2026Q3"),
        ("AMD", "2026Q2"),
        ("INTC", "2026Q2"),
        ("AMD", "2026Q1"),
    ]
    assert {c["state"] for c in listed("read")["calls"]} == {"read"}


def test_a_flagged_call_stays_listed_after_newer_ones(quarters):
    assert names("flagged") == [("AMD", "2026Q1")]


def test_the_progress_is_about_the_newest_calls_whichever_are_listed(quarters):
    bodies = [listed(choice) for choice in ("newest", "read", "flagged")]

    assert [body["quarters"] for body in bodies] == ["newest", "read", "flagged"]
    assert bodies[0]["industries"] == bodies[1]["industries"] == bodies[2]["industries"]
    # Only INTC's newest call is read.
    chips = bodies[0]["industries"][0]
    assert chips["companies"] - chips["unread"] == 1


def test_a_call_says_whether_the_quarter_before_was_flagged(quarters):
    found = {(c["ticker"], c["fiscal_quarter"]): c for c in listed("read")["calls"]}

    previous = {key: (c["previous_score"], c["previous_flagged"]) for key, c in found.items()}
    assert previous == {
        ("AMD", "2026Q1"): (None, None),
        ("AMD", "2026Q2"): (2, True),
        ("INTC", "2026Q2"): (None, None),
        ("INTC", "2026Q3"): (0, False),
    }


def test_a_flagged_call_says_what_the_next_quarter_scored(quarters):
    found = {(c["ticker"], c["fiscal_quarter"]): c for c in listed("read")["calls"]}

    assert {key: (c["next_score"], c["next_flagged"]) for key, c in found.items()} == {
        ("AMD", "2026Q1"): (1, False),
        ("AMD", "2026Q2"): (None, None),
        ("INTC", "2026Q2"): (1, False),
        ("INTC", "2026Q3"): (None, None),
    }


def test_an_unknown_choice_of_quarters_is_refused(earnings_database):
    assert get("/signals/calls?group=validation&quarters=all").status_code == 422


@pytest.fixture
def stored_call(earnings_database, reading, announcement):
    with psycopg.connect(earnings_database) as conn:
        store.save_reading(conn, 1, reading, READ_AT)
        store.save_announcement(conn, 1, announcement)


@pytest.fixture
def reading(reading, announcement):
    """Made with the release that is stored."""
    return reading.model_copy(update={"release_accession": announcement.accession_number})


def both() -> list[dict]:
    """NVDA's call from the list and from the Company's own answer."""
    return [listed("newest")["calls"][0], get("/signals/calls/NVDA").json()[0]]


DEADLINE = datetime(2026, 11, 18, 21, tzinfo=UTC)


@pytest.mark.parametrize(
    ("read_at", "in_time"),
    [
        (DEADLINE - timedelta(microseconds=1), True),
        (DEADLINE, False),
        # Before the announcement: a data error, never In Time.
        (datetime(2026, 11, 17, 21, 19, tzinfo=UTC), False),
    ],
)
def test_a_read_call_says_when_and_with_what_it_was_read(stored_call, read_at, in_time):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        change_log(conn, "UPDATE earnings.call_reading_log SET read_at = %s", (read_at,))

    for call in both():
        assert datetime.fromisoformat(call["read_at"]) == read_at
        assert call["in_time"] is in_time
        assert (call["model"], call["instructions_hash"]) == ("test-model", "test")


def test_without_a_known_deadline_nobody_knows_whether_it_was_in_time(
    earnings_database, reading, announcement
):
    with psycopg.connect(earnings_database) as conn:
        store.save_reading(conn, 1, reading, READ_AT)
    assert [call["in_time"] for call in both()] == [None, None]

    # Dated by its 10-Q, which can come weeks after the news.
    with psycopg.connect(earnings_database) as conn:
        store.save_announcement(conn, 1, announcement.model_copy(update={"release_text": ""}))
    assert [call["in_time"] for call in both()] == [None, None]


def test_an_unread_call_was_not_read_in_or_out_of_time(announce):
    announce("AMD", 2, {"2026Q3": READ_AT})

    (call,) = listed("newest")["calls"]

    for name in ("read_at", "in_time", "model", "instructions_hash"):
        assert call[name] is None


@pytest.fixture
def release_reading(release_reading) -> ReleaseReading:
    """One that counts."""
    made = {"model": VALIDATED_MODEL, "instructions_hash": release_instructions_hash()}
    return release_reading.model_copy(update=made)


NOTHING_READ = {
    "read_at": None,
    "is_outdated": False,
    "next_quarter": None,
    "year": None,
    "next_quarter_change": None,
    "next_quarter_not_compared": None,
    "revenue": None,
    "eps_gaap": None,
    "eps_non_gaap": None,
    "eps_basis": "not_known",
    "eps_basis_not_stated": [],
    "refused": [],
    "gives_outlook": None,
}


def test_without_a_release_reading_only_the_call_readings_outlook_is_known(stored_call, reading):
    assert [call["release"] for call in both()] == [NOTHING_READ | {"outlook": "maintained"}] * 2

    none = reading.model_copy(update={"release_guidance": Guidance.NONE})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_reading(conn, 1, none, READ_AT + timedelta(hours=1))
    # Never "none": the release may give one for a new period.
    assert [call["release"]["outlook"] for call in both()] == ["not_known"] * 2


def test_a_release_reading_shows_a_new_period_outlook_and_the_companys_eps(
    stored_call, reading, release_reading, eps_result
):
    first = release_reading.model_copy(
        update={
            "gives_outlook": True,
            "revenue": RevenueAmount(value=Decimal(100), quote="Made up."),
            "eps_gaap": Amount(value=Decimal("1.10"), quote="Made up."),
            "next_quarter": Outlook(
                period="2027Q4",
                revenue=RevenueRange(low=Decimal(80), high=Decimal(100), quote="Made up."),
            ),
        }
    )
    none = reading.model_copy(update={"release_guidance": Guidance.NONE})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_reading(conn, 1, none, READ_AT + timedelta(hours=1))
        store.save_eps_results(conn, 1, [eps_result], READ_AT)
        store.save_release_reading(conn, 1, first)

    for call in both():
        release = call["release"]
        assert (release["outlook"], release["eps_basis"]) == ("new_period", "gaap")
        assert release["next_quarter_change"] == pytest.approx(-10)
        assert release["next_quarter"]["revenue"]["low"] == "80"
        assert release["revenue"] == {"value": "100", "quote": "Made up."}

    # Read without the release, so the Call Reading's "none" says nothing about it.
    alone = none.model_copy(update={"had_release": False})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_reading(conn, 1, alone, READ_AT + timedelta(hours=2))
    assert [call["release"]["outlook"] for call in both()] == ["not_known"] * 2


def own_figures(reading: ReleaseReading, quarter: str, **changes) -> ReleaseReading:
    """The reading as that of `quarter`'s release, with the figures given."""
    return ReleaseReading.model_validate(
        reading.model_dump() | {"fiscal_quarter": quarter, "answer": None} | changes
    )


@pytest.fixture
def pair(stored_call, announcement, eps_result, release_reading):
    """Store the made-up pair, 1.10 against 1.00, with both releases and what was read in them:
    a non-GAAP EPS, and the outlook for it one quarter before."""

    def run(own: str, outlook: str | None, *, split: bool = False) -> None:
        amount = {"value": own, "quote": "Made up."}
        gaap = {"value": "0.40", "quote": "Made up."}
        eps = {"low": outlook, "high": outlook, "quote": "Made up."}
        now = own_figures(release_reading, "2027Q3", eps_non_gaap=amount, eps_gaap=gaap)
        given = {"gives_outlook": True, "next_quarter": {"period": "2027Q3", "eps_non_gaap": eps}}
        before = own_figures(release_reading, "2027Q2", **(given if outlook else {}))
        announced = announcement.announced_at - timedelta(days=91)
        earlier = announcement.model_copy(
            update={"fiscal_quarter": "2027Q2", "announced_at": announced}
        )
        days = [announced.date() + timedelta(days=n) for n in range(100)]
        prices = [
            DailyPrice(
                trading_day=day,
                share_price=Decimal(400 if split and day < days[50] else 100),
                adjusted_close=Decimal(100),
            )
            for day in days
        ]
        with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
            store.save_announcement(conn, 1, earlier)
            store.save_eps_results(conn, 1, [eps_result], READ_AT)
            store.save_release_reading(conn, 1, now)
            store.save_release_reading(conn, 1, before)
            save_share_prices(conn, 1, prices)

    return run


def reasons() -> list[str | None]:
    return [call["eps_pair_not_shown"] for call in both() if call["fiscal_quarter"] == "2027Q3"]


def bases() -> list[str | None]:
    return [call["eps_pair_basis"] for call in both() if call["fiscal_quarter"] == "2027Q3"]


@pytest.mark.parametrize(
    ("own", "outlook", "basis", "why"),
    [
        ("1.10", "1.01", "same", None),
        ("1.10", "1.50", "different", None),
        ("1.60", "1.01", "different", None),
        ("1.10", None, "not_shown", "no_outlook"),
    ],
)
def test_a_pair_of_reported_and_estimate_says_whether_both_are_on_one_basis(
    pair, own, outlook, basis, why
):
    pair(own, outlook)

    assert bases() == [basis] * 2
    assert reasons() == [why] * 2


def test_the_basis_of_a_pair_is_not_shown_across_a_split(pair):
    pair("1.10", "1.01", split=True)

    assert bases() == ["not_shown"] * 2
    assert reasons() == ["may_be_split"] * 2


def test_the_basis_of_a_pair_is_not_shown_while_prices_do_not_tell_of_a_split(pair):
    pair("1.10", "1.01")
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("DELETE FROM share_prices")

    assert bases() == ["not_shown"] * 2
    assert reasons() == ["may_be_split"] * 2


@pytest.mark.parametrize(
    ("own", "outlook", "line"),
    [
        ("1.10", "1.01", "all 1 on the same basis."),
        (
            "1.10",
            "1.50",
            "0 of 1 on the same basis; 1 on different bases: NVDA 2027Q3; "
            "0 with a basis not shown.",
        ),
        (
            "1.10",
            None,
            "0 of 1 on the same basis; 0 on different bases; "
            "1 with a basis not shown: NVDA 2027Q3.",
        ),
    ],
)
def test_the_recent_pairs_that_are_not_on_one_basis_are_counted_and_named(
    pair, announcement, own, outlook, line
):
    pair(own, outlook)
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        now = announcement.announced_at + timedelta(days=100)
        assert describe_recent(conn, now) == [
            f"Reported EPS and estimate of the last 100 days: {line}"
        ]
        assert describe_recent(conn, now + timedelta(days=1)) == []


def test_without_a_pair_there_is_no_basis(stored_call):
    assert bases() == [None] * 2


def test_a_corrected_release_puts_its_release_reading_out_of_date(
    stored_call, announcement, release_reading
):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_release_reading(conn, 1, release_reading)
    assert None not in [call["release"]["read_at"] for call in both()]

    corrected = announcement.model_copy(update={"accession_number": "0000000001-26-000002"})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_announcement(conn, 1, corrected)

    assert [call["release"]["read_at"] for call in both()] == [None, None]
    # The corrected release itself was never read.
    assert [call["release"]["is_outdated"] for call in both()] == [False, False]


@pytest.mark.parametrize("other", ["model", "instructions_hash"])
def test_figures_of_a_release_reading_that_does_not_count_are_not_shown_as_current(
    other, stored_call, release_reading
):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        made = release_reading.model_copy(update={other: "other"})
        store.save_release_reading(conn, 1, made)

    outdated = NOTHING_READ | {"is_outdated": True, "outlook": "maintained"}
    assert [call["release"] for call in both()] == [outdated] * 2


def test_a_release_reading_in_an_older_format_is_outdated(stored_call, release_reading):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_release_reading(conn, 1, release_reading)
        change_log(conn, "UPDATE earnings.release_reading_log SET reading = '{}'")

    for call in both():
        assert (call["release"]["read_at"], call["release"]["is_outdated"]) == (None, True)


def test_an_outdated_reading_of_a_release_replaced_since_is_none_of_the_new_one(
    stored_call, announcement, release_reading
):
    corrected = announcement.model_copy(update={"accession_number": "0000000001-26-000002"})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        made = release_reading.model_copy(update={"instructions_hash": "other"})
        store.save_release_reading(conn, 1, made)
        store.save_announcement(conn, 1, corrected)

    assert [call["release"]["is_outdated"] for call in both()] == [False, False]


def test_a_call_reading_of_a_release_replaced_since_says_nothing_about_the_new_one(
    stored_call, announcement, release_reading
):
    corrected = announcement.model_copy(update={"accession_number": "0000000001-26-000002"})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_announcement(conn, 1, corrected)
    assert [call["release"]["outlook"] for call in both()] == ["not_known"] * 2

    new = release_reading.model_copy(update={"release_accession": corrected.accession_number})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_release_reading(conn, 1, new)
    assert [call["release"]["outlook"] for call in both()] == ["none"] * 2


@pytest.fixture
def quarter_before(earnings_database, announcement, release_reading):
    """Store the release of 2027Q2, or of another quarter, and its reading: the next quarter's
    revenue is expected at 80 to 100."""

    def run(
        quarter: str = "2027Q2",
        coming: str = "2027Q3",
        text: str = "Made up.",
        eps: Range | None = None,
    ) -> None:
        accession = f"0000000001-26-{quarter}"
        update = {
            "fiscal_quarter": quarter,
            "announced_at": announcement.announced_at - timedelta(weeks=13),
            "accession_number": accession,
            "release_text": text,
        }
        outlook = Outlook(
            period=coming,
            revenue=RevenueRange(low=Decimal(80), high=Decimal(100), quote="Made up before."),
            eps_gaap=eps,
        )
        read = {
            "fiscal_quarter": quarter,
            "release_accession": accession,
            "gives_outlook": True,
            "revenue": RevenueAmount(value=Decimal(90), quote="Made up before."),
            "next_quarter": outlook,
        }
        with psycopg.connect(earnings_database) as conn:
            store.save_announcement(conn, 1, announcement.model_copy(update=update))
            if text.strip():
                store.save_release_reading(conn, 1, release_reading.model_copy(update=read))

    return run


def test_what_came_stands_against_the_outlook_of_the_quarter_before(
    stored_call, quarter_before, release_reading
):
    quarter_before()
    now = release_reading.model_copy(
        update={"revenue": RevenueAmount(value=Decimal(99), quote="Made up.")}
    )
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_release_reading(conn, 1, now)

    for call in both():
        assert call["outlook_result"] == {
            "quarter_before": "2027Q2",
            "figures": [
                {
                    "figure": "revenue",
                    "expected": {"low": "80", "high": "100", "quote": "Made up before."},
                    "reported": "99",
                    "against": "within",
                    "percent_from_midpoint": pytest.approx(10),
                    "usd_from_midpoint": None,
                    "not_compared": None,
                }
            ],
            "not_compared": None,
        }


@pytest.mark.parametrize(
    ("shares", "why"), [(1, None), (10, "share_split"), (None, "split_not_checked")]
)
def test_eps_is_compared_only_when_the_stored_prices_show_no_split_between(
    stored_call, quarter_before, release_reading, shares, why
):
    quarter_before(eps=Range(low=Decimal("5.00"), high=Decimal("5.20"), quote="Made up."))
    now = {
        "revenue": RevenueAmount(value=Decimal(99), quote="Made up."),
        "eps_gaap": Amount(value=Decimal("0.53"), quote="Made up."),
    }
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_release_reading(conn, 1, release_reading.model_copy(update=now))
        if shares is not None:
            # From the day of the release before to that of 17 November, with a split between.
            days = [date(2026, 8, 18), date(2026, 10, 1), date(2026, 10, 2), date(2026, 11, 17)]
            closes = [Decimal(100 * shares)] * 2 + [Decimal(100)] * 2
            prices = [DailyPrice(d, c, Decimal(100)) for d, c in zip(days, closes, strict=True)]
            save_share_prices(conn, 1, prices)

    for call in both():
        revenue, eps = call["outlook_result"]["figures"]
        assert (revenue["against"], revenue["not_compared"]) == ("within", None)
        assert (eps["against"], eps["not_compared"]) == ("below" if why is None else None, why)


def test_with_a_quarter_missing_between_nothing_is_compared(stored_call, quarter_before):
    quarter_before("2027Q1", "2027Q2")

    nothing = {
        "quarter_before": "2027Q2",
        "figures": [],
        "not_compared": "no_release_before",
    }
    assert [call["outlook_result"] for call in both()] == [nothing] * 2

    # Dated by its 10-Q: announced, but without a release.
    quarter_before(text=" \n")
    assert [call["outlook_result"] for call in both()] == [nothing] * 2


def test_an_outdated_reading_of_either_release_is_not_called_unread(
    stored_call, quarter_before, release_reading
):
    quarter_before()
    outdated = release_reading.model_copy(update={"instructions_hash": "other"})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_release_reading(conn, 1, outdated)
    for call in both():
        [revenue] = call["outlook_result"]["figures"]
        assert revenue["not_compared"] == "result_outdated"

    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        change_log(
            conn,
            "UPDATE earnings.release_reading_log"
            " SET reading = jsonb_set(reading, '{instructions_hash}', '\"other\"')",
        )
    assert [call["outlook_result"]["not_compared"] for call in both()] == ["before_outdated"] * 2


def test_an_outdated_reading_of_the_release_before_is_told_from_one_that_counts(
    stored_call, quarter_before, release_reading
):
    quarter_before()
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        change_log(
            conn,
            "UPDATE earnings.release_reading_log"
            " SET reading = jsonb_set(reading, '{instructions_hash}', '\"other\"')",
        )
        store.save_release_reading(conn, 1, release_reading)

    for call in both():
        assert call["outlook_result"]["not_compared"] == "before_outdated"
        assert not call["release"]["is_outdated"]


def test_an_outlook_of_a_release_replaced_since_is_not_compared(
    stored_call, quarter_before, announcement
):
    quarter_before()
    assert [call["outlook_result"]["not_compared"] for call in both()] == [None] * 2

    update = {"fiscal_quarter": "2027Q2", "accession_number": "0000000001-26-000009"}
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_announcement(conn, 1, announcement.model_copy(update=update))

    assert [call["outlook_result"]["not_compared"] for call in both()] == ["before_not_read"] * 2


def test_a_read_call_without_an_announcement_has_no_outlook_result(earnings_database, reading):
    with psycopg.connect(earnings_database) as conn:
        store.save_reading(conn, 1, reading, READ_AT)

    assert [call["outlook_result"] for call in both()] == [None] * 2


def test_what_was_looked_for_and_missed_is_said_with_the_scores(earnings_database):
    body = listed("newest")
    assert body["looked_for"] == [
        "guidance_cut",
        "cautious_tone",
        "customer_delay",
        "milestone_delay",
        "funding_pressure",
    ]
    assert body["hand_check"] is None

    check = HandCheck(
        calls=20,
        agreed=19,
        flagged=4,
        flagged_agreed=3,
        missed=3,
        added=2,
        checked_at=READ_AT,
    )
    with psycopg.connect(earnings_database) as conn:
        store.save_hand_check(conn, VALIDATED_MODEL, "other", check)
    # It is about readings made under other instructions.
    assert listed("newest")["hand_check"] is None

    with psycopg.connect(earnings_database) as conn:
        store.save_hand_check(conn, VALIDATED_MODEL, instructions_hash(), check)
    found = listed("newest")["hand_check"]
    assert (found["calls"], found["agreed"], found["missed"]) == (20, 19, 3)
    assert (round(found["agreed_low"], 3), round(found["agreed_high"], 3)) == (0.751, 0.999)


def test_a_database_from_before_release_readings_still_serves_its_calls(stored_call):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("DROP TABLE earnings.release_reading_log, earnings.hand_checks")

    assert [call["release"]["read_at"] for call in both()] == [None, None]


def test_a_reading_under_an_old_ticker_keeps_its_release(stored_call, release_reading):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_release_reading(conn, 1, release_reading.model_copy(update={"ticker": "OLDT"}))
        store.add_company(conn, Company(cik=1, ticker="NVDA", name="Renamed (made up)"))

    assert None not in [call["release"]["read_at"] for call in both()]


@pytest.fixture
def counting(reading) -> CallReading:
    return reading.model_copy(
        update={"model": VALIDATED_MODEL, "instructions_hash": instructions_hash()}
    )


def test_the_first_reading_that_counts_is_served_whatever_was_read_since(
    earnings_database, counting, announcement
):
    first = counting.model_copy(update={"had_previous_call": False})
    again = counting.model_copy(update={"signals": []})
    with psycopg.connect(earnings_database) as conn:
        store.save_announcement(conn, 1, announcement)
        store.save_reading(conn, 1, first, DEADLINE - timedelta(hours=1))
        store.save_reading(conn, 1, again, DEADLINE + timedelta(hours=1))

    for call in both():
        assert (call["in_time"], call["caution_score"]) == (True, 2)
        assert (call["had_previous_call"], call["had_release"]) == (False, True)
        assert call["record"] == {
            "standing": "counts",
            "readings_made": 2,
            "migrated": False,
            "overwrote_an_earlier_one": False,
        }


def test_a_reading_without_a_text_stored_since_gives_way_to_a_later_complete_one(
    earnings_database, counting, announcement, previous_transcript
):
    first = counting.model_copy(update={"had_previous_call": False})
    with psycopg.connect(earnings_database) as conn:
        store.save_announcement(conn, 1, announcement)
        store.save_reading(conn, 1, first, DEADLINE - timedelta(hours=1))
        store.save_transcript(conn, 1, previous_transcript, READ_AT)

    for call in both():
        assert (call["in_time"], call["record"]["standing"]) == (True, "missed_a_text")

    with psycopg.connect(earnings_database) as conn:
        store.save_reading(conn, 1, counting, DEADLINE + timedelta(hours=1))

    for call in both():
        assert (call["in_time"], call["had_previous_call"]) == (False, True)
        assert (call["record"]["standing"], call["record"]["readings_made"]) == ("counts", 2)


def test_a_reading_that_does_not_count_says_why(stored_call):
    assert [call["record"]["standing"] for call in both()] == ["other_model"] * 2


def test_a_reading_from_before_the_logs_says_so(earnings_database, counting, announcement):
    # NVDA 2027Q3 as it was read again on 2026-12-24; schema.sql names it.
    again = datetime(2026, 12, 24, 15, 22, 24, 959043, tzinfo=UTC)
    with psycopg.connect(earnings_database) as conn:
        store.save_announcement(conn, 1, announcement)
        store.save_reading(conn, 1, counting, again)
        as_before_the_logs(conn)
        store.apply_schema(conn)
    for call in both():
        assert call["record"] == {
            "standing": "counts",
            "readings_made": 1,
            "migrated": True,
            "overwrote_an_earlier_one": True,
        }


def test_an_unread_call_has_no_record_of_a_reading(quarters):
    (amd, _) = listed("newest")["calls"]

    assert (amd["record"], amd["had_previous_call"], amd["had_release"]) == (None, None, None)


def test_the_coming_calls_are_served(earnings_database):
    body = get("/signals/coming").json()

    assert (body["days_ahead"], body["days_overdue"]) == (14, 14)
    assert (body["calls"], body["without_estimate"]) == ([], [])
