import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from psycopg.types.json import Jsonb
from signals_api_fixtures import READ_AT, get

from earnings_signals import store
from earnings_signals.calls import Announcement, Transcript
from earnings_signals.groups import VALIDATION_GROUP, Group, companies
from earnings_signals.signals import SignalKind
from earnings_signals.validation_report import (
    Improvement,
    Rule,
    RuleResult,
    ValidationReport,
    Weeks,
)
from stock_agent.db import Company, DailyPrice, save_share_prices

SHAPE_PATH = "/signals/calls/NVDA/2027Q3/shape"
PATHS = [
    "/signals/calls?group=validation",
    "/signals/calls/NVDA",
    "/signals/validation",
    SHAPE_PATH,
]


def test_a_read_call_is_served_with_its_score_and_evidence(
    earnings_database, reading, announcement: Announcement
):
    with psycopg.connect(earnings_database) as conn:
        store.save_reading(conn, 1, reading, READ_AT)
        store.save_announcement(conn, 1, announcement)

    response = get("/signals/calls?group=validation")

    assert response.status_code == 200
    (call,) = response.json()["calls"]
    assert datetime.fromisoformat(call.pop("announced_at")) == announcement.announced_at
    assert datetime.fromisoformat(call.pop("read_at")) == READ_AT
    # Tested on their own, here and in test_signals_list_api.py.
    for name in (
        "published",
        "release",
        "outlook_result",
        "transcript_requests",
        "record",
        "eps_pair_basis",
        "eps_pair_not_shown",
    ):
        del call[name]
    assert call == {
        "ticker": "NVDA",
        "name": "Chipco (made up)",
        "industry": "semiconductors",
        "group": "validation",
        "fiscal_quarter": "2027Q3",
        "state": "read",
        "hold": None,
        "doubt": None,
        "caution_score": 2,
        "flagged": True,
        "signals": [
            {
                "kind": "customer_delay",
                "new_in_call": True,
                "explanation": "Management says customers moved orders out.",
                "evidence": [
                    {
                        "source": "call",
                        "quote": "Two large customers asked us to move their orders into next"
                        " year.",
                    }
                ],
                "lowered": None,
                "earlier_outlook": None,
            }
        ],
        "had_previous_call": True,
        "had_release": True,
        "previous_score": None,
        "previous_flagged": None,
        "next_score": None,
        "next_flagged": None,
        # Read on 1 December, after the entry day's close on 18 November.
        "in_time": False,
        "model": "test-model",
        "instructions_hash": "test",
    }


def test_the_latest_calls_are_listed_newest_announcement_first(save):
    delay, tone = SignalKind.CUSTOMER_DELAY, SignalKind.CAUTIOUS_TONE
    save("AMD", 2, "2026Q3", date(2026, 11, 3), tone)
    save("INTC", 3, "2026Q3", None, tone)
    save("MSFT", 4, "2027Q1", date(2026, 11, 9), tone)
    save("NVDA", 1, "2027Q3", date(2026, 10, 1), delay)
    # Announced at the same moment as MSFT: the higher score goes first.
    save("ORCL", 6, "2027Q1", date(2026, 11, 9), delay)
    # An older quarter never stands in for the latest one, whatever its score.
    save("AMD", 2, "2026Q2", date(2026, 8, 4), delay, SignalKind.GUIDANCE_CUT)
    save("OKLO", 5, "2026Q3", date(2026, 11, 5), delay)

    calls = get("/signals/calls?group=validation").json()["calls"]

    assert [
        (c["ticker"], c["fiscal_quarter"], c["caution_score"], c["flagged"]) for c in calls
    ] == [
        ("ORCL", "2027Q1", 2, True),
        ("MSFT", "2027Q1", 1, False),
        ("AMD", "2026Q3", 1, False),
        ("NVDA", "2027Q3", 2, True),
        ("INTC", "2026Q3", 1, False),
    ]
    watched = get("/signals/calls?group=watch").json()["calls"]
    assert [(c["ticker"], c["group"], c["industry"]) for c in watched] == [
        ("OKLO", "watch", "nuclear")
    ]


def test_the_listed_score_comes_with_the_previous_quarters(save):
    save("AMD", 2, "2026Q1", date(2026, 5, 5), SignalKind.GUIDANCE_CUT)
    save("AMD", 2, "2025Q4", date(2026, 2, 3), SignalKind.CUSTOMER_DELAY)
    # Its previous quarter, 2026Q2, is not read: an older one never stands in for it.
    save("INTC", 3, "2026Q3", date(2026, 11, 3))
    save("INTC", 3, "2026Q1", date(2026, 5, 5), SignalKind.GUIDANCE_CUT)

    calls = get("/signals/calls?group=validation").json()["calls"]

    assert {c["ticker"]: c["previous_score"] for c in calls} == {"AMD": 2, "INTC": None}


PEERS = ("AMD", "AVGO", "QCOM", "TXN", "INTC")
MONDAY, TUESDAY, WEDNESDAY = (date(2026, 11, day) for day in (16, 17, 18))


def store_prices(ticker: str, cik: int, closes: dict[date, str]) -> None:
    prices = [DailyPrice(day, Decimal(close), Decimal(close)) for day, close in closes.items()]
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.add_company(conn, Company(cik=cik, ticker=ticker, name=f"{ticker} (made up)"))
        save_share_prices(conn, cik, prices)


def store_peer_prices(tickers: tuple[str, ...], first_cik: int = 10) -> None:
    """Each rises from 100 to 110 on Tuesday, and to 112.2 on Wednesday, 2% more."""
    for cik, ticker in enumerate(tickers, first_cik):
        store_prices(ticker, cik, {MONDAY: "100", TUESDAY: "110", WEDNESDAY: "112.2"})


@pytest.fixture
def announced_call(earnings_database, reading, announcement, eps_result):
    """NVDA's call, announced on Tuesday after the close, and its prices: 80, 100, then 90."""
    with psycopg.connect(earnings_database) as conn:
        store.save_reading(conn, 1, reading, READ_AT)
        store.save_announcement(conn, 1, announcement)
        store.save_eps_results(conn, 1, [eps_result], READ_AT)
    store_prices("NVDA", 1, {MONDAY: "80", TUESDAY: "100", WEDNESDAY: "90"})


def published(ticker: str = "NVDA") -> dict:
    (call,) = get(f"/signals/calls/{ticker}").json()
    return call["published"]


def test_a_companys_call_comes_with_the_published_numbers(announced_call):
    store_peer_prices(PEERS)

    assert published() == {
        "eps": {"reported": "1.10", "estimated": "1.00"},
        "reaction_from": "2026-11-17",
        "entry_day": "2026-11-18",
        "deadline": "2026-11-18T16:00:00-05:00",
        "reaction": pytest.approx(-10),
        "doubtful_price_on": None,
        "reaction_vs_peers": pytest.approx(-12),
        "peers_with_prices": 5,
        "peers": 24,
        "reaction_vs_watch_group": None,
        "reaction_days": 1,
        "opening_gap": None,
        "reported_earlier": False,
        "trading_cost": None,
    }
    (listed,) = get("/signals/calls?group=validation").json()["calls"]
    assert listed["published"] == published()


def test_a_release_before_the_open_has_its_reaction_from_the_day_before(announced_call, eps_result):
    store_peer_prices(PEERS)
    early = eps_result.model_copy(update={"report_time": "pre-market"})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_eps_results(conn, 1, [early], READ_AT)

    numbers = published()

    assert (numbers["reaction_from"], numbers["entry_day"]) == ("2026-11-16", "2026-11-18")
    assert numbers["reaction_days"] == 2
    assert numbers["reaction"] == pytest.approx(12.5)
    assert numbers["reaction_vs_peers"] == pytest.approx(0.3)


def test_a_release_reported_on_an_earlier_day_says_so(announced_call, eps_result):
    earlier = eps_result.model_copy(update={"reported_on": MONDAY})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_eps_results(conn, 1, [earlier], READ_AT)

    assert published()["reported_earlier"] is True


def test_prices_stored_before_the_volume_was_kept_name_the_command_to_run(announced_call):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("ALTER TABLE share_prices DROP COLUMN adjusted_open, DROP COLUMN volume")
    try:
        response = get("/signals/calls/NVDA")
    finally:
        with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
            store.apply_schema(conn)

    assert response.status_code == 503
    assert "run `uv run stock-ingest-prices`" in response.json()["detail"]


def test_too_few_peers_leave_the_shares_own_reaction(announced_call):
    store_peer_prices(PEERS[:4])

    numbers = published()

    assert numbers["reaction"] == pytest.approx(-10)
    assert numbers["reaction_vs_peers"] is None


def test_a_reaction_over_a_doubtful_price_is_not_known_and_says_which_day(announced_call):
    store_peer_prices(PEERS)
    # Ten times too high on the entry day.
    thursday = date(2026, 11, 19)
    store_prices("NVDA", 1, {MONDAY: "98", TUESDAY: "100", WEDNESDAY: "900", thursday: "91"})

    numbers = published()

    assert numbers["doubtful_price_on"] == "2026-11-18"
    assert (numbers["reaction"], numbers["reaction_vs_peers"]) == (None, None)
    assert numbers["entry_day"] == "2026-11-18"


def test_an_opening_gap_from_a_doubtful_close_is_not_known(announced_call):
    store_prices("NVDA", 1, {MONDAY: "98", TUESDAY: "1000", WEDNESDAY: "90"})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("UPDATE share_prices SET adjusted_open = 95 WHERE cik = 1")

    assert published()["opening_gap"] is None


def test_a_peer_with_a_doubtful_price_is_left_out_of_the_mean(announced_call):
    store_peer_prices((*PEERS, "MU"))
    # The error is in the close the reaction starts from.
    store_prices("AMD", 10, {MONDAY: "100", TUESDAY: "1100", WEDNESDAY: "112.2"})

    numbers = published()
    assert numbers["reaction_vs_peers"] == pytest.approx(-12)
    assert (numbers["peers_with_prices"], numbers["peers"]) == (5, 24)


def test_numbers_that_are_not_stored_yet_are_null(earnings_database, reading, announcement):
    with psycopg.connect(earnings_database) as conn:
        store.save_reading(conn, 1, reading, READ_AT)
    nothing = dict.fromkeys(
        (
            "eps",
            "reaction_from",
            "entry_day",
            "deadline",
            "reaction",
            "doubtful_price_on",
            "reaction_vs_peers",
            "peers_with_prices",
            "peers",
            "reaction_vs_watch_group",
            "reaction_days",
            "opening_gap",
            "trading_cost",
        )
    ) | {"reported_earlier": False}
    assert published() == nothing

    with psycopg.connect(earnings_database) as conn:
        store.save_announcement(conn, 1, announcement)
    # The entry day comes from the calendar before any price does.
    ahead = nothing | {"entry_day": "2026-11-18", "deadline": "2026-11-18T16:00:00-05:00"}
    assert published() == ahead

    # The entry day is not over.
    store_prices("NVDA", 1, {MONDAY: "80", TUESDAY: "100"})
    assert published() == ahead


def test_the_stored_trading_days_come_before_the_calendar(announced_call):
    # No price on Wednesday, as on a holiday nobody has listed.
    store_prices("NVDA", 1, {TUESDAY: "100", date(2026, 11, 19): "90"})

    assert published()["entry_day"] == "2026-11-19"
    assert published()["deadline"] == "2026-11-19T16:00:00-05:00"
    # Two days by the calendar, but the shares traded on one of them.
    assert published()["reaction_days"] == 1


def test_an_announcement_before_the_calendar_has_no_entry_day_without_prices(save):
    save("AMD", 2, "2025Q3", date(2025, 11, 4))

    assert published("AMD")["entry_day"] is None
    (listed,) = get("/signals/calls?group=validation").json()["calls"]
    assert listed["published"]["deadline"] is None


@pytest.mark.parametrize("path", ["/signals/calls?group=validation", "/signals/calls/AMD"])
def test_an_announcement_after_the_calendar_is_a_503_naming_the_file(save, path):
    save("AMD", 2, "2028Q4", date(2028, 12, 29))

    response = get(path)

    assert response.status_code == 503
    assert "market_calendar.py" in response.json()["detail"]
    assert "\n" not in response.json()["detail"]


def test_an_announcement_in_an_older_format_is_a_503_naming_the_command(earnings_database):
    with psycopg.connect(earnings_database) as conn:
        conn.execute(
            "INSERT INTO earnings.announcements VALUES (1, 'Q3 2027', now(), now(), 'x', 'x')"
        )

    response = get("/signals/calls?group=validation")

    assert response.status_code == 503
    assert "signals-ingest-announcements NVDA" in response.json()["detail"]


@pytest.mark.parametrize("path", ["/signals/calls?group=validation", "/signals/calls/NVDA"])
def test_an_eps_result_of_an_unexpected_form_is_a_503_naming_the_command(announced_call, path):
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("UPDATE earnings.eps_results SET report_time = 'at noon'")

    response = get(path)

    assert response.status_code == 503
    assert "signals-ingest-calls NVDA" in response.json()["detail"]
    assert "\n" not in response.json()["detail"]


def store_traded_days(ticker: str, cik: int, last: date) -> None:
    """The 21 weekdays up to `last`: USD 100 million a day, the close up and down 1% in turn."""
    days = [last - timedelta(days=n) for n in range(40) if (last - timedelta(days=n)).weekday() < 5]
    prices, close = [], Decimal(100)
    for n, day in enumerate(reversed(days[:21])):
        if n:
            close *= Decimal("1.01") if n % 2 else Decimal("0.99")
        prices.append(DailyPrice(day, Decimal(50), close, close, 2_000_000))
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        save_share_prices(conn, cik, prices)


# As worked out in test_trading_cost.py.
MILLION = {"percent": pytest.approx(0.2551957), "share_of_volume": pytest.approx(1)}


def test_the_trading_cost_is_known_before_the_entry_day_and_follows_the_position(announced_call):
    store_traded_days("NVDA", 1, last=TUESDAY)

    assert published()["trading_cost"] == MILLION
    for path in ("/signals/calls/NVDA?", "/signals/calls?group=validation&"):
        body = get(f"{path}position_usd=4000000").json()
        (call,) = body if isinstance(body, list) else body["calls"]
        assert call["published"]["trading_cost"] == {
            "percent": pytest.approx(0.4603914),
            "share_of_volume": pytest.approx(4),
        }


def test_the_trading_cost_ends_before_the_news_was_out(announced_call, eps_result):
    # The window is whole up to Monday only: Tuesday has no volume.
    store_traded_days("NVDA", 1, last=MONDAY)
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute("INSERT INTO share_prices VALUES (1, %s, 50, 100)", (TUESDAY,))
    assert published()["trading_cost"] is None

    early = eps_result.model_copy(update={"report_time": "pre-market"})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_eps_results(conn, 1, [early], READ_AT)
    assert published()["trading_cost"] == MILLION


def test_results_reported_on_an_earlier_day_end_the_cost_before_that_day(
    announced_call, eps_result
):
    store_traded_days("NVDA", 1, last=date(2026, 11, 13))
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        for day in (MONDAY, TUESDAY):
            conn.execute("INSERT INTO share_prices VALUES (1, %s, 50, 100)", (day,))
        earlier = eps_result.model_copy(update={"reported_on": MONDAY})
        store.save_eps_results(conn, 1, [earlier], READ_AT)

    assert published()["trading_cost"] == MILLION


def test_prices_that_end_too_early_give_no_trading_cost(announced_call):
    store_traded_days("NVDA", 1, last=MONDAY)

    assert published()["trading_cost"] is None


@pytest.mark.parametrize("position", [9_999, 10_000_001])
def test_a_position_outside_the_range_is_refused(earnings_database, position):
    assert get(f"/signals/calls?group=watch&position_usd={position}").status_code == 422


def test_a_quarter_without_a_release_has_no_reaction(announced_call, announcement):
    # Dated by its 10-Q, which can come weeks after the news.
    undated = announcement.model_copy(update={"release_text": ""})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_announcement(conn, 1, undated)

    numbers = published()

    assert numbers["eps"] == {"reported": "1.10", "estimated": "1.00"}
    assert (numbers["reaction"], numbers["entry_day"]) == (None, None)


def test_a_watch_group_call_has_its_numbers_too(announced_call, save):
    save("OKLO", 5, "2026Q3", TUESDAY)
    store_prices("OKLO", 5, {MONDAY: "10", TUESDAY: "10", WEDNESDAY: "11"})

    numbers = published("OKLO")

    # Announced at 16:00 US Eastern, not after the close, so from Monday's.
    assert numbers["reaction_from"] == "2026-11-16"
    assert (numbers["reaction"], numbers["reaction_vs_peers"]) == (pytest.approx(10), None)


def watch_group_call(save, ticker: str = "OKLO") -> None:
    """Announced on Tuesday at 16:00, so its reaction runs from Monday: from 10 to 11."""
    save(ticker, 5, "2026Q3", TUESDAY)
    store_prices(ticker, 5, {MONDAY: "10", TUESDAY: "10", WEDNESDAY: "11"})


# One of them is of OKLO's own industry.
OTHERS = {"SMR": "101", "LMT": "102", "IONQ": "103", "TEM": "104", "JOBY": "105"}


def store_others(others: dict[str, str]) -> None:
    """From 100 on Monday to the given close on Wednesday."""
    for cik, (ticker, close) in enumerate(others.items(), 20):
        store_prices(ticker, cik, {MONDAY: "100", TUESDAY: "500", WEDNESDAY: close})


def test_without_enough_peers_a_watch_group_call_is_against_the_rest_of_the_group(
    announced_call, save
):
    watch_group_call(save)
    store_others(OTHERS)
    # Of the other group, so in no mean.
    store_peer_prices(PEERS)

    numbers = published("OKLO")

    # 10 minus the mean of 1 to 5. With OKLO's own 10 in the mean it would be 5.83.
    assert numbers["reaction_vs_watch_group"] == pytest.approx(7)
    assert numbers["reaction_vs_peers"] is None
    (listed,) = get("/signals/calls?group=watch").json()["calls"]
    assert listed["published"] == numbers


def test_the_first_day_compared_with_the_watch_group_is_checked_too(announced_call, save):
    watch_group_call(save)
    store_others(OTHERS)
    # Monday is the first day the comparison needs: only the Friday before shows its error.
    friday = date(2026, 11, 13)
    store_prices("LEU", 40, {friday: "100", MONDAY: "1000", TUESDAY: "101", WEDNESDAY: "102"})

    (call,) = get("/signals/calls?group=watch").json()["calls"]

    assert call["published"]["reaction_vs_watch_group"] == pytest.approx(7)


def test_each_watch_group_call_is_compared_over_its_own_days(announced_call, save):
    watch_group_call(save)
    # Announced on Wednesday at 16:00, so from Tuesday's 10 to Thursday's 12.
    save("RGTI", 6, "2026Q3", WEDNESDAY)
    thursday = date(2026, 11, 19)
    store_prices("RGTI", 6, {TUESDAY: "10", WEDNESDAY: "11", thursday: "12"})
    for cik, (ticker, close) in enumerate(OTHERS.items(), 20):
        days = {MONDAY: "100", TUESDAY: "120", WEDNESDAY: close, thursday: "132"}
        store_prices(ticker, cik, days)

    calls = get("/signals/calls?group=watch").json()["calls"]

    # 20 minus 10, as every other share rose from 120 to 132; OKLO has no price on Thursday.
    assert {c["ticker"]: c["published"]["reaction_vs_watch_group"] for c in calls} == {
        "OKLO": pytest.approx(7),
        "RGTI": pytest.approx(10),
    }


def test_four_others_are_too_few_for_the_watch_group_too(announced_call, save):
    watch_group_call(save)
    store_others(dict(list(OTHERS.items())[:4]))
    # A price on one of the two days is not enough.
    store_prices("ACHR", 30, {MONDAY: "100", TUESDAY: "100"})

    numbers = published("OKLO")

    assert numbers["reaction"] == pytest.approx(10)
    assert numbers["reaction_vs_watch_group"] is None


def test_with_enough_peers_there_is_no_comparison_with_the_watch_group(announced_call, save):
    watch_group_call(save, "RKLB")
    store_others(dict(zip(("SPCX", "ASTS", "LUNR", "PL", "RDW"), OTHERS.values(), strict=True)))
    store_prices("LMT", 40, {MONDAY: "100", WEDNESDAY: "200"})

    numbers = published("RKLB")

    assert numbers["reaction_vs_peers"] == pytest.approx(7)
    assert numbers["reaction_vs_watch_group"] is None


def test_a_validation_group_call_is_never_against_the_watch_group(announced_call):
    store_others(OTHERS)

    numbers = published()

    assert (numbers["reaction_vs_peers"], numbers["reaction_vs_watch_group"]) == (None, None)


def test_a_price_the_share_lacks_leaves_both_comparisons_unknown(announced_call, save):
    save("OKLO", 5, "2026Q3", TUESDAY)
    # SMR's prices make Monday a Trading Day.
    store_prices("OKLO", 5, {TUESDAY: "10", WEDNESDAY: "11"})
    store_others(OTHERS)

    numbers = published("OKLO")

    assert numbers["reaction_from"] == "2026-11-16"
    assert (numbers["reaction"], numbers["reaction_vs_watch_group"]) == (None, None)


def store_opens(opens: dict[date, str]) -> None:
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        for day, adjusted_open in opens.items():
            conn.execute(
                "UPDATE share_prices SET adjusted_open = %s WHERE cik = 1 AND trading_day = %s",
                (adjusted_open, day),
            )


@pytest.mark.parametrize(
    ("changes", "gap"),
    [
        # From Tuesday's 100 to Wednesday's 95.
        pytest.param({}, -5, id="after the close"),
        # From Monday's 80 to Tuesday's 88.
        pytest.param({"report_time": "pre-market"}, 10, id="before the open"),
        pytest.param({"reported_on": MONDAY}, None, id="reported on an earlier day"),
    ],
)
def test_the_opening_gap_is_the_part_nobody_could_trade(announced_call, eps_result, changes, gap):
    store_opens({TUESDAY: "88", WEDNESDAY: "95"})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_eps_results(conn, 1, [eps_result.model_copy(update=changes)], READ_AT)

    assert published()["opening_gap"] == (None if gap is None else pytest.approx(gap))


def test_there_is_no_opening_gap_before_the_reaction_is_over(announced_call, eps_result):
    early = eps_result.model_copy(update={"report_time": "pre-market"})
    store_opens({TUESDAY: "88"})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_eps_results(conn, 1, [early], READ_AT)
        conn.execute("DELETE FROM share_prices WHERE trading_day = %s", (WEDNESDAY,))

    numbers = published()

    assert (numbers["reaction_from"], numbers["opening_gap"]) == (None, None)


def test_an_unread_call_is_listed_with_what_is_known_and_no_score(save, announce):
    save("AMD", 2, "2026Q2", date(2026, 8, 4), SignalKind.CUSTOMER_DELAY)
    save("INTC", 3, "2026Q3", date(2026, 10, 22))
    at = datetime(2026, 11, 17, 21, 20, tzinfo=UTC)
    announce("AMD", 2, {"2026Q3": at})
    store_prices("AMD", 2, {MONDAY: "80", TUESDAY: "100", WEDNESDAY: "90"})

    amd, intc = get("/signals/calls?group=validation").json()["calls"]

    assert (amd["ticker"], amd["fiscal_quarter"], amd["state"]) == (
        "AMD",
        "2026Q3",
        "not_asked_yet",
    )
    assert (amd["caution_score"], amd["flagged"], amd["signals"]) == (None, None, None)
    assert amd["previous_score"] == 2
    assert amd["published"]["reaction"] == pytest.approx(-10)
    assert amd["published"]["entry_day"] == "2026-11-18"
    assert (intc["ticker"], intc["state"], intc["caution_score"]) == ("INTC", "read", 0)
    # A Company's own calls are the read ones.
    assert [c["fiscal_quarter"] for c in get("/signals/calls/AMD").json()] == ["2026Q2"]


def test_companies_without_an_announcement_are_named(save):
    save("AMD", 2, "2026Q3", date(2026, 11, 3))
    # Read with --quarter: listed, but without a date.
    save("INTC", 3, "2026Q3", None)
    # Its newest call has no date, but an older one has.
    save("TXN", 4, "2026Q3", None)
    save("TXN", 4, "2026Q2", date(2026, 8, 4))

    body = get("/signals/calls?group=validation").json()

    others = [t for t in companies(Group.VALIDATION) if t not in ("AMD", "TXN")]
    assert [t for i in body["industries"] for t in i["unannounced"]] == others
    assert [(c["ticker"], c["fiscal_quarter"]) for c in body["calls"]] == [
        ("AMD", "2026Q3"),
        ("INTC", "2026Q3"),
        ("TXN", "2026Q3"),
    ]


def test_companies_without_their_newest_call_read_are_counted_by_industry(save, announce):
    save("AMD", 2, "2026Q3", date(2026, 11, 3))
    save("INTC", 3, "2026Q2", date(2026, 8, 4))
    announce("INTC", 3, {"2026Q3": READ_AT})

    body = get("/signals/calls?group=validation").json()

    chips, software = (len(VALIDATION_GROUP[name]) for name in ("semiconductors", "software"))
    counts = [{k: v for k, v in i.items() if k != "unannounced"} for i in body["industries"]]
    assert counts == [
        {"industry": "semiconductors", "companies": chips, "unread": chips - 1},
        {"industry": "software", "companies": software, "unread": software},
    ]


def test_the_formula_is_served_with_the_scores(earnings_database):
    body = get("/signals/calls?group=watch").json()

    assert body["calls"] == []
    assert sum(i["unread"] for i in body["industries"]) == len(companies(Group.WATCH))
    assert body["flag_score"] == 2
    assert body["weights"]["guidance_cut"] == 3


def test_a_companys_calls_are_newest_first(save):
    save("AMD", 2, "2025Q4", date(2026, 2, 3))
    save("AMD", 2, "2026Q2", date(2026, 8, 4))
    save("AMD", 2, "2026Q1", date(2026, 5, 5))
    save("NVDA", 1, "2027Q3", date(2026, 11, 17))

    calls = get("/signals/calls/amd").json()

    assert [(c["ticker"], c["fiscal_quarter"]) for c in calls] == [
        ("AMD", "2026Q2"),
        ("AMD", "2026Q1"),
        ("AMD", "2025Q4"),
    ]


def test_a_company_with_no_reading_has_no_calls(earnings_database):
    response = get("/signals/calls/NVDA")

    assert (response.status_code, response.json()) == (200, [])


def test_a_company_in_neither_group_is_a_404(earnings_database):
    response = get("/signals/calls/WMT")

    assert response.status_code == 404
    assert "neither group" in response.json()["detail"]


def test_an_unknown_group_is_refused(earnings_database):
    assert get("/signals/calls?group=favourites").status_code == 422


def report(day: int) -> ValidationReport:
    result = RuleResult(
        rule=Rule.BASELINE,
        weeks=Weeks.ALL,
        trading_days=5,
        avoided=1,
        kept=1,
        avoided_mean=-1.0,
        kept_mean=0.5,
        spread=1.5,
        spread_low=None,
        spread_high=None,
        avoided_lagging_share=1.0,
        kept_mean_after_costs=0.3,
    )
    return ValidationReport(
        created_at=datetime(2026, 12, day, tzinfo=UTC),
        announced_from=date(2026, 4, 1),
        announced_to=None,
        calls=2,
        excluded={"no prices": 1},
        position_usd=1_000_000,
        models=["test-model"],
        results=[result],
        checks=[],
        in_time_results=[],
        in_time_improvement=Improvement(
            weeks=Weeks.ALL,
            trading_days=5,
            spread_change=None,
            low=None,
            high=None,
            newly_avoided=0,
        ),
        measured=[],
        notes=["Made up: one caveat."],
        improvements=[
            Improvement(
                weeks=Weeks.ALL,
                trading_days=5,
                spread_change=0.4,
                low=-0.5,
                high=1.2,
                newly_avoided=1,
            )
        ],
    )


def test_the_latest_validation_report_is_served(earnings_database):
    with psycopg.connect(earnings_database) as conn:
        store.save_report(conn, report(day=20))
        store.save_report(conn, report(day=19))

    response = get("/signals/validation")

    assert response.status_code == 200
    assert ValidationReport.model_validate(response.json()) == report(day=20)


def test_no_validation_yet_is_a_404_naming_the_command(earnings_database):
    response = get("/signals/validation")

    assert response.status_code == 404
    assert "signals-validate" in response.json()["detail"]


@pytest.mark.parametrize("path", PATHS)
def test_missing_earnings_tables_are_a_503_naming_the_commands(empty_database, path):
    response = get(path)

    assert response.status_code == 503
    assert "signals-ingest-announcements" in response.json()["detail"]
    assert "\n" not in response.json()["detail"]


@pytest.mark.parametrize("path", PATHS)
def test_an_unreachable_database_is_a_503_without_its_password(monkeypatch, path):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:hunter2@localhost:1/stock")

    response = get(path)

    assert response.status_code == 503
    assert "cannot connect to the database" in response.json()["detail"]
    assert "hunter2" not in response.text


def test_a_failed_query_is_a_503(earnings_database):
    with psycopg.connect(earnings_database) as conn:
        conn.execute("DROP TABLE earnings.call_reading_log")

    response = get("/signals/calls/NVDA")

    assert response.status_code == 503
    assert "could not be read" in response.json()["detail"]
    assert "\n" not in response.json()["detail"]


def test_a_reading_stored_under_an_old_ticker_is_listed_under_the_current_one(save):
    save("OLDT", 1, "2027Q3", date(2026, 11, 17), SignalKind.CUSTOMER_DELAY)
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.add_company(conn, Company(cik=1, ticker="NVDA", name="Renamed (made up)"))

    (listed,) = get("/signals/calls?group=validation").json()["calls"]
    (own,) = get("/signals/calls/NVDA").json()

    assert listed["state"] == "read"
    assert {key: listed[key] for key in own if key in listed} == {
        key: value for key, value in own.items() if key in listed
    }
    assert (own["ticker"], own["name"], own["industry"], own["group"]) == (
        "NVDA",
        "Renamed (made up)",
        "semiconductors",
        "validation",
    )


def save_old_format(cik: int, quarter: str) -> None:
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute(
            "INSERT INTO earnings.call_reading_log VALUES (%s, %s, %s, now())",
            (cik, quarter, Jsonb({"old": 1})),
        )


def test_a_reading_from_before_the_earlier_outlook_was_asked_is_told_apart(
    earnings_database, reading
):
    old = reading.model_dump(mode="json")
    for field in ("lowered", "earlier_outlook"):
        del old["signals"][0][field]
    with psycopg.connect(earnings_database) as conn:
        conn.execute(
            "INSERT INTO earnings.call_reading_log VALUES (1, '2027Q3', %s, now())", (Jsonb(old),)
        )

    (call,) = get("/signals/calls/NVDA").json()

    assert call["earlier_outlook_asked"] is False
    assert call["signals"][0]["earlier_outlook"] is None


def test_a_reading_in_an_older_format_is_skipped_and_counted(save):
    save("AMD", 2, "2026Q3", date(2026, 11, 3))
    save("INTC", 3, "2026Q2", date(2026, 8, 4))
    save_old_format(2, "2026Q2")
    save_old_format(3, "2026Q3")
    save_old_format(1, "2027Q3")

    body = get("/signals/calls?group=validation").json()

    assert body["unreadable"] == 3
    # INTC's older reading never passes for its newest quarter's.
    assert [
        (c["ticker"], c["fiscal_quarter"], c["state"], c["caution_score"]) for c in body["calls"]
    ] == [
        ("AMD", "2026Q3", "read", 0),
        ("INTC", "2026Q3", "older_format", None),
        ("NVDA", "2027Q3", "older_format", None),
    ]
    # NVDA was read, so its call needs another reading, not another Ingestion.
    chips = body["industries"][0]
    assert chips["companies"] - chips["unread"] == 3
    assert [c["fiscal_quarter"] for c in get("/signals/calls/AMD").json()] == ["2026Q3"]


def test_a_company_with_only_older_readings_is_a_503_naming_the_command(earnings_database):
    save_old_format(1, "2027Q3")

    response = get("/signals/calls/NVDA")

    assert response.status_code == 503
    assert "signals-read --redo" in response.json()["detail"]


@pytest.mark.parametrize("missing", ["improvements", "notes"])
def test_a_report_in_an_older_format_is_a_503_naming_the_command(earnings_database, missing):
    old = report(day=20).model_dump(mode="json", exclude={missing})
    with psycopg.connect(earnings_database) as conn:
        conn.execute("INSERT INTO earnings.validation_reports VALUES (now(), %s)", (Jsonb(old),))

    response = get("/signals/validation")

    assert response.status_code == 503
    assert "signals-validate" in response.json()["detail"]


@pytest.fixture
def stored_transcript(earnings_database, transcript) -> Transcript:
    """CHIPCO's transcript, stored."""
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, READ_AT)
    return transcript


def test_the_shape_marks_the_new_warnings_and_holds_no_transcript_text(
    earnings_database, reading, stored_transcript
):
    with psycopg.connect(earnings_database) as conn:
        store.save_reading(conn, 1, reading, READ_AT)

    response = get("/signals/calls/nvda/2027Q3/shape")

    assert response.status_code == 200
    slices = response.json()["slices"]
    assert len(slices) == 72
    # "Thank you for joining." is 4 of the 16 words; the rest is the quote.
    assert [piece["new_warning"] for piece in slices] == [False] * 18 + [True] * 54
    # Numbers and flags alone, so no word, name or quote can be in it.
    assert set(response.json()) == {"slices"}
    for piece in slices:
        assert {name: type(value) for name, value in piece.items()} == {
            "height": float,
            "long_speech": bool,
            "new_warning": bool,
        }
        assert 0 <= piece["height"] <= 1


@pytest.mark.parametrize("old_format", [False, True])
def test_a_call_without_a_usable_reading_has_a_shape_without_marks(stored_transcript, old_format):
    if old_format:
        save_old_format(1, "2027Q3")

    slices = get(SHAPE_PATH).json()["slices"]

    assert len(slices) == 72
    assert not any(piece["new_warning"] for piece in slices)
    assert max(piece["height"] for piece in slices) == 1


def test_another_quarters_reading_marks_nothing(earnings_database, reading, stored_transcript):
    other = reading.model_copy(update={"fiscal_quarter": "2027Q2"})
    with psycopg.connect(earnings_database) as conn:
        store.save_reading(conn, 1, other, READ_AT)

    assert not any(piece["new_warning"] for piece in get(SHAPE_PATH).json()["slices"])


@pytest.mark.parametrize("asked_before", [False, True])
def test_a_call_without_a_transcript_has_no_shape(earnings_database, transcript, asked_before):
    if asked_before:
        # Stored without turns: the source had none.
        with psycopg.connect(earnings_database) as conn:
            store.save_transcript(conn, 1, transcript.model_copy(update={"turns": []}), READ_AT)

    response = get(SHAPE_PATH)

    assert response.status_code == 404
    assert response.json()["detail"] == "no transcript of NVDA's 2027Q3 call is stored"


def test_a_company_in_neither_group_has_no_shape(earnings_database):
    response = get("/signals/calls/WMT/2027Q3/shape")

    assert response.status_code == 404
    assert "in neither group" in response.json()["detail"]


def test_a_shape_is_only_asked_for_a_fiscal_quarter(earnings_database):
    assert get("/signals/calls/NVDA/latest/shape").status_code == 422


def test_a_transcript_in_an_older_format_is_a_503_naming_the_command(earnings_database):
    with psycopg.connect(earnings_database) as conn:
        conn.execute(
            "INSERT INTO earnings.transcripts (cik, fiscal_quarter, turns, fetched_at) "
            "VALUES (1, '2027Q3', %s, now())",
            (Jsonb([{"old": 1}]),),
        )
        store.judge_transcripts(conn)

    response = get(SHAPE_PATH)

    assert response.status_code == 503
    assert "signals-ingest-calls NVDA" in response.json()["detail"]
