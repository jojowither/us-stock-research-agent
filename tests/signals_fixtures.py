"""Made-up Companies, calls and releases: a real transcript never enters git (ADR 0008)."""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, LiteralString

import psycopg
import pytest

from earnings_signals import store
from earnings_signals.calls import Announcement, EpsResult, Transcript, Turn
from earnings_signals.held_transcript import HoldReason, StoredText, Verdict
from earnings_signals.release_reading import ReleaseReading
from earnings_signals.signals import (
    CallReading,
    CallSignal,
    Evidence,
    Guidance,
    SignalKind,
    Source,
)
from stock_agent.db import Company

# Tickers from the Validation Group so industry lookups work; every word and number is made up.
CHIPCO = Company(cik=1, ticker="NVDA", name="Chipco (made up)")

DELAY_QUOTE = "Two large customers asked us to move their orders into next year."
OTHER_CALL = "Welcome to the post-earnings call with analysts."
OUTLOOK_QUOTE = "We continue to expect revenue of about 100 million dollars next quarter."


def change_log(conn: psycopg.Connection, statement: LiteralString, params: Any = None) -> None:
    """Run a statement that the logs of readings refuse, to stand for readings made otherwise."""
    conn.execute("SET session_replication_role = replica")
    conn.execute(statement, params)
    conn.execute("SET session_replication_role = DEFAULT")


def as_before_the_logs(conn: psycopg.Connection) -> None:
    """Turn the logs back into the two tables that kept only the latest reading of each call."""
    conn.execute("""
        CREATE TABLE earnings.readings (
            cik bigint NOT NULL REFERENCES companies (cik), fiscal_quarter text NOT NULL,
            reading jsonb NOT NULL, read_at timestamptz NOT NULL,
            PRIMARY KEY (cik, fiscal_quarter)
        );
        CREATE TABLE earnings.release_readings (
            cik bigint NOT NULL REFERENCES companies (cik), fiscal_quarter text NOT NULL,
            reading jsonb NOT NULL, PRIMARY KEY (cik, fiscal_quarter)
        );
        INSERT INTO earnings.readings SELECT DISTINCT ON (cik, fiscal_quarter)
            cik, fiscal_quarter, reading, read_at FROM earnings.call_reading_log
            ORDER BY cik, fiscal_quarter, read_at DESC;
        INSERT INTO earnings.release_readings SELECT DISTINCT ON (cik, fiscal_quarter)
            cik, fiscal_quarter, reading FROM earnings.release_reading_log
            ORDER BY cik, fiscal_quarter, read_at DESC;
        DROP TABLE earnings.call_reading_log, earnings.release_reading_log,
            earnings.source_history, earnings.transcript_verdicts,
            earnings.transcript_doubts CASCADE;
        DROP FUNCTION earnings.refuse_change CASCADE;  -- With the triggers of other tables.
        DROP FUNCTION earnings.keep_version CASCADE;
        ALTER TABLE earnings.eps_results DROP COLUMN fetched_at;
    """)


def call(quarter: str, *lines: str, ticker: str = "NVDA") -> Transcript:
    turns = [Turn(speaker="Pat Example", title="CEO", text=line) for line in lines]
    return Transcript(ticker=ticker, fiscal_quarter=quarter, turns=turns)


def made_up_words(about: str, length: int) -> str:
    """At least `length` characters that no other `about` shares."""
    word = "".join(filter(str.isalnum, about))
    return " ".join(f"{word}{n}" for n in range(length // (len(word) + 1) + 1))


def whole_call(quarter: str, *lines: str, ticker: str = "NVDA") -> Transcript:
    """A call as long as a real one, which the rule for held transcripts lets through."""
    about = f"{ticker} {quarter}"
    turns = [
        Turn(speaker="Operator", title="Operator", text="Welcome to the earnings call."),
        *call(quarter, *lines, ticker=ticker).turns,
        Turn(speaker="Pat Example", title="CEO", text=made_up_words(f"{about} said", 14_000)),
        Turn(speaker="Sam Example", title="Analyst, Example Bank", text="How are orders?"),
        Turn(speaker="Pat Example", title="CEO", text=made_up_words(f"{about} asked", 9_000)),
    ]
    return Transcript(ticker=ticker, fiscal_quarter=quarter, turns=turns)


@pytest.fixture(autouse=True)
def short_calls_are_whole(request, monkeypatch) -> None:
    """Most made-up calls are a few words long, and the rule would hold every one. In its
    place stands one that only holds what OTHER_CALL opens; a test marked `hold_rule` gets the real
    one."""

    def judge(texts: Sequence[StoredText], _: Sequence[StoredText]) -> list[Verdict]:
        return [
            Verdict(HoldReason.FOLLOW_UP_CALL if text.turns[0].text == OTHER_CALL else None)
            for text in texts
        ]

    if request.node.get_closest_marker("hold_rule") is None:
        monkeypatch.setattr(store, "judge", judge)


@pytest.fixture
def transcript() -> Transcript:
    return call("2027Q3", "Thank you for joining.", DELAY_QUOTE)


@pytest.fixture
def previous_transcript() -> Transcript:
    return call("2027Q2", "Thank you for joining.", "Orders are on schedule.")


@pytest.fixture
def announcement() -> Announcement:
    return Announcement(
        ticker="NVDA",
        fiscal_quarter="2027Q3",
        period_end=date(2026, 10, 25),
        announced_at=datetime(2026, 11, 17, 21, 20, tzinfo=UTC),
        accession_number="0000000001-26-000001",
        release_text=f"Chipco reports third quarter results. {OUTLOOK_QUOTE}",
    )


@pytest.fixture
def eps_result() -> EpsResult:
    return EpsResult(
        ticker="NVDA",
        period_end=date(2026, 10, 31),
        reported_on=date(2026, 11, 17),
        report_time="post-market",
        reported_eps=Decimal("1.10"),
        estimated_eps=Decimal("1.00"),
    )


@pytest.fixture
def reading() -> CallReading:
    delay = CallSignal(
        kind=SignalKind.CUSTOMER_DELAY,
        new_in_call=True,
        explanation="Management says customers moved orders out.",
        evidence=[Evidence(source=Source.CALL, quote=DELAY_QUOTE)],
    )
    return CallReading(
        ticker="NVDA",
        fiscal_quarter="2027Q3",
        release_guidance=Guidance.MAINTAINED,
        signals=[delay],
        model="test-model",
        instructions_hash="test",
        had_previous_call=True,
        had_release=True,
    )


@pytest.fixture
def release_reading() -> ReleaseReading:
    """Of `announcement`'s release: no figure found, and no outlook."""
    return ReleaseReading(
        ticker="NVDA",
        fiscal_quarter="2027Q3",
        gives_outlook=False,
        model="test-model",
        instructions_hash="test",
        release_accession="0000000001-26-000001",
        read_at=datetime(2026, 12, 1, tzinfo=UTC),
    )


@pytest.fixture
def earnings_database(empty_database) -> str:
    """The test database with every table and one Company, CHIPCO."""
    with psycopg.connect(empty_database) as conn:
        store.apply_schema(conn)
        store.add_company(conn, CHIPCO)
    return empty_database
