import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from pydantic import SecretStr
from pydantic_ai.models.function import FunctionModel

from earnings_signals import store
from earnings_signals.calls import Announcement, Transcript, Turn
from earnings_signals.groups import VALIDATION_GROUP, Group, companies
from earnings_signals.signals import CallSignal, Evidence, SignalKind, Source
from earnings_signals.validation_report import (
    Improvement,
    Rule,
    RuleResult,
    ValidationReport,
    Weeks,
)
from stock_agent import api
from stock_agent.db import Company, DailyPrice, save_share_prices
from stock_agent.settings import Settings

READ_AT = datetime(2026, 12, 1, tzinfo=UTC)
SHAPE_PATH = "/signals/calls/NVDA/2027Q3/shape"
PATHS = [
    "/signals/calls?group=validation",
    "/signals/calls/NVDA",
    "/signals/validation",
    SHAPE_PATH,
]


def must_not_be_called(messages, info):
    raise AssertionError("the API called the model")


def get(path: str):
    settings = Settings(google_api_key=SecretStr("test-key"))
    return TestClient(api.create_app(settings, FunctionModel(must_not_be_called))).get(path)


@pytest.fixture
def save(earnings_database, reading, announcement):
    """Store one read call, announced on `announced` when given."""

    def run(ticker: str, cik: int, quarter: str, announced: date | None, *kinds: SignalKind):
        signals = [
            CallSignal(
                kind=kind,
                new_in_call=True,
                explanation="Made up.",
                evidence=[Evidence(source=Source.CALL, quote="Made up words.")],
            )
            for kind in kinds
        ]
        read = reading.model_copy(
            update={"ticker": ticker, "fiscal_quarter": quarter, "signals": signals}
        )
        with psycopg.connect(earnings_database) as conn:
            store.add_company(conn, Company(cik=cik, ticker=ticker, name=f"{ticker} (made up)"))
            store.save_reading(conn, cik, read, READ_AT)
            if announced is not None:
                at = datetime(announced.year, announced.month, announced.day, 21, tzinfo=UTC)
                update = {"ticker": ticker, "fiscal_quarter": quarter, "announced_at": at}
                store.save_announcement(conn, cik, announcement.model_copy(update=update))

    return run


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
    # Tested on its own below.
    del call["published"]
    assert call == {
        "ticker": "NVDA",
        "name": "Chipco (made up)",
        "industry": "semiconductors",
        "group": "validation",
        "fiscal_quarter": "2027Q3",
        "state": "read",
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
        "previous_score": None,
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
        store.save_eps_results(conn, 1, [eps_result])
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
        "reaction_vs_peers": pytest.approx(-12),
        "reported_earlier": False,
        "trading_cost": None,
    }
    (listed,) = get("/signals/calls?group=validation").json()["calls"]
    assert listed["published"] == published()


def test_a_release_before_the_open_has_its_reaction_from_the_day_before(announced_call, eps_result):
    store_peer_prices(PEERS)
    early = eps_result.model_copy(update={"report_time": "pre-market"})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_eps_results(conn, 1, [early])

    numbers = published()

    assert (numbers["reaction_from"], numbers["entry_day"]) == ("2026-11-16", "2026-11-18")
    assert numbers["reaction"] == pytest.approx(12.5)
    assert numbers["reaction_vs_peers"] == pytest.approx(0.3)


def test_a_release_reported_on_an_earlier_day_says_so(announced_call, eps_result):
    earlier = eps_result.model_copy(update={"reported_on": MONDAY})
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_eps_results(conn, 1, [earlier])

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
            "reaction_vs_peers",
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
    assert "trading_calendar.py" in response.json()["detail"]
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
        store.save_eps_results(conn, 1, [early])
    assert published()["trading_cost"] == MILLION


def test_results_reported_on_an_earlier_day_end_the_cost_before_that_day(
    announced_call, eps_result
):
    store_traded_days("NVDA", 1, last=date(2026, 11, 13))
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        for day in (MONDAY, TUESDAY):
            conn.execute("INSERT INTO share_prices VALUES (1, %s, 50, 100)", (day,))
        earlier = eps_result.model_copy(update={"reported_on": MONDAY})
        store.save_eps_results(conn, 1, [earlier])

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


@pytest.fixture
def announce(earnings_database, announcement):
    """Store a Company's announcements, by Fiscal Quarter."""

    def run(ticker: str, cik: int, quarters: dict[str, datetime]):
        with psycopg.connect(earnings_database) as conn:
            store.add_company(conn, Company(cik=cik, ticker=ticker, name=f"{ticker} (made up)"))
            for quarter, at in quarters.items():
                update = {"ticker": ticker, "fiscal_quarter": quarter, "announced_at": at}
                store.save_announcement(conn, cik, announcement.model_copy(update=update))

    return run


def ask_for(cik: int, quarter: str, *, found: bool) -> None:
    turns = [Turn(speaker="Pat Example", title="CEO", text="Made up.")] if found else []
    transcript = Transcript(ticker="AMD", fiscal_quarter=quarter, turns=turns)
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        store.save_transcript(conn, cik, transcript, READ_AT)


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
        "waiting_for_transcript",
    )
    assert (amd["caution_score"], amd["flagged"], amd["signals"]) == (None, None, None)
    assert amd["previous_score"] == 2
    assert amd["published"]["reaction"] == pytest.approx(-10)
    assert amd["published"]["entry_day"] == "2026-11-18"
    assert (intc["ticker"], intc["state"], intc["caution_score"]) == ("INTC", "read", 0)
    # A Company's own calls are the read ones.
    assert [c["fiscal_quarter"] for c in get("/signals/calls/AMD").json()] == ["2026Q2"]


def state_of(ticker: str) -> str:
    group = "watch" if ticker == "OKLO" else "validation"
    calls = get(f"/signals/calls?group={group}").json()["calls"]
    return next(c["state"] for c in calls if c["ticker"] == ticker)


def test_an_unread_call_waits_for_the_transcripts_it_needs(announce):
    now = datetime.now(UTC)
    announce(
        "AMD",
        2,
        {"2026Q2": now - timedelta(days=95), "2026Q3": now - timedelta(days=2)},
    )
    assert state_of("AMD") == "waiting_for_transcript"
    ask_for(2, "2026Q3", found=False)
    assert state_of("AMD") == "waiting_for_transcript"
    ask_for(2, "2026Q3", found=True)
    assert state_of("AMD") == "waiting_for_previous_transcript"
    # The source has none, so nothing more will come.
    ask_for(2, "2026Q2", found=False)
    assert state_of("AMD") == "ready_to_read"


def test_a_call_waits_for_a_missing_announcement_only_between_stored_ones(announce):
    announce("AMD", 2, {"2026Q3": READ_AT})
    ask_for(2, "2026Q3", found=True)
    assert state_of("AMD") == "ready_to_read"

    # Now the one of 2026Q2 is missing in between, so storing it must have failed.
    announce("AMD", 2, {"2026Q1": datetime(2026, 5, 5, tzinfo=UTC)})
    assert state_of("AMD") == "waiting_for_previous_transcript"


def test_no_transcript_is_expected_a_month_after_the_announcement(announce):
    month_ago = datetime.now(UTC) - timedelta(days=30)
    announce("AMD", 2, {"2026Q3": month_ago + timedelta(minutes=5)})
    announce("INTC", 3, {"2026Q3": month_ago})
    # Ingestion still asks for one it never asked for.
    announce("TXN", 4, {"2026Q3": month_ago})
    ask_for(2, "2026Q3", found=False)
    ask_for(3, "2026Q3", found=False)

    assert state_of("AMD") == "waiting_for_transcript"
    assert state_of("INTC") == "no_transcript_expected"
    assert state_of("TXN") == "waiting_for_transcript"


def test_a_call_signals_read_leaves_out_is_not_ready(announce):
    # Announced before 2026-04-01 in New York, though not in UTC.
    announce("AMD", 2, {"2026Q1": datetime(2026, 4, 1, 1, tzinfo=UTC)})
    ask_for(2, "2026Q1", found=True)
    # Two quarters are fetched for the Watch Group, by announcement: here not the previous one.
    announce(
        "OKLO",
        5,
        {
            "2026Q2": datetime(2026, 8, 4, tzinfo=UTC),
            "2026Q1": datetime(2026, 8, 5, tzinfo=UTC),
            "2026Q3": datetime(2026, 11, 4, tzinfo=UTC),
        },
    )
    ask_for(5, "2026Q3", found=True)

    assert state_of("AMD") == "left_out"
    assert state_of("OKLO") == "left_out"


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
        conn.execute("DROP TABLE earnings.readings")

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
            "INSERT INTO earnings.readings VALUES (%s, %s, %s, now())",
            (cik, quarter, Jsonb({"old": 1})),
        )


def test_a_reading_from_before_the_earlier_outlook_was_asked_is_told_apart(
    earnings_database, reading
):
    old = reading.model_dump(mode="json")
    for field in ("lowered", "earlier_outlook"):
        del old["signals"][0][field]
    with psycopg.connect(earnings_database) as conn:
        conn.execute("INSERT INTO earnings.readings VALUES (1, '2027Q3', %s, now())", (Jsonb(old),))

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

    response = get(SHAPE_PATH)

    assert response.status_code == 503
    assert "signals-ingest-calls NVDA" in response.json()["detail"]
