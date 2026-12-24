import os
from datetime import UTC, date, datetime

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
from pydantic import SecretStr
from pydantic_ai.models.function import FunctionModel

from earnings_signals import store
from earnings_signals.calls import Announcement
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
from stock_agent.db import Company
from stock_agent.settings import Settings

READ_AT = datetime(2026, 12, 1, tzinfo=UTC)
PATHS = ["/signals/calls?group=validation", "/signals/calls/NVDA", "/signals/validation"]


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
    assert call == {
        "ticker": "NVDA",
        "name": "Chipco (made up)",
        "industry": "semiconductors",
        "group": "validation",
        "fiscal_quarter": "2027Q3",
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
        "newer_unread": None,
    }


def test_the_latest_calls_are_ranked_by_score_then_newest(save):
    delay, tone = SignalKind.CUSTOMER_DELAY, SignalKind.CAUTIOUS_TONE
    save("AMD", 2, "2026Q3", date(2026, 11, 3), tone)
    save("INTC", 3, "2026Q3", None, tone)
    save("MSFT", 4, "2027Q1", date(2026, 11, 9), tone)
    save("NVDA", 1, "2027Q3", date(2026, 10, 1), delay)
    # An older quarter never stands in for the latest one, whatever its score.
    save("AMD", 2, "2026Q2", date(2026, 8, 4), delay, SignalKind.GUIDANCE_CUT)
    save("OKLO", 5, "2026Q3", date(2026, 11, 5), delay)

    calls = get("/signals/calls?group=validation").json()["calls"]

    assert [
        (c["ticker"], c["fiscal_quarter"], c["caution_score"], c["flagged"]) for c in calls
    ] == [
        ("NVDA", "2027Q3", 2, True),
        ("MSFT", "2027Q1", 1, False),
        ("AMD", "2026Q3", 1, False),
        ("INTC", "2026Q3", 1, False),
    ]
    watched = get("/signals/calls?group=watch").json()["calls"]
    assert [(c["ticker"], c["group"], c["industry"]) for c in watched] == [
        ("OKLO", "watch", "nuclear")
    ]


def test_a_newer_announced_quarter_without_a_reading_is_named(save, announcement):
    save("AMD", 2, "2026Q2", date(2026, 8, 4))
    save("INTC", 3, "2026Q3", date(2026, 10, 22))
    at = datetime(2026, 11, 3, 21, tzinfo=UTC)
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        for quarter in ("2026Q1", "2026Q3"):
            update = {"ticker": "AMD", "fiscal_quarter": quarter, "announced_at": at}
            store.save_announcement(conn, 2, announcement.model_copy(update=update))

    calls = get("/signals/calls?group=validation").json()["calls"]

    amd, intc = sorted(calls, key=lambda call: call["ticker"])
    assert amd["fiscal_quarter"] == "2026Q2"
    assert amd["newer_unread"]["fiscal_quarter"] == "2026Q3"
    assert datetime.fromisoformat(amd["newer_unread"]["announced_at"]) == at
    assert intc["newer_unread"] is None
    assert [c["fiscal_quarter"] for c in get("/signals/calls/AMD").json()] == ["2026Q2"]


def test_companies_without_a_reading_are_counted_by_industry(save):
    save("AMD", 2, "2026Q3", date(2026, 11, 3))

    body = get("/signals/calls?group=validation").json()

    chips, software = (len(VALIDATION_GROUP[name]) for name in ("semiconductors", "software"))
    assert body["industries"] == [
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
        round_trip_cost_percent=0.2,
        models=["test-model"],
        results=[result],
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

    assert listed == {**own, "newer_unread": None}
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


def test_a_reading_in_an_older_format_is_skipped_and_counted(save):
    save("AMD", 2, "2026Q3", date(2026, 11, 3))
    save("INTC", 3, "2026Q2", date(2026, 8, 4))
    save_old_format(2, "2026Q2")
    save_old_format(3, "2026Q3")
    save_old_format(1, "2027Q3")

    body = get("/signals/calls?group=validation").json()

    assert [c["ticker"] for c in body["calls"]] == ["AMD", "INTC"]
    assert body["unreadable"] == 3
    # INTC's listed quarter is not its latest; AMD's is.
    assert body["newest_unreadable"] == ["INTC", "NVDA"]
    assert [c["newer_unread"] for c in body["calls"]] == [None, None]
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
