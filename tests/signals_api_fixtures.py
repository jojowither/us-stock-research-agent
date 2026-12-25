"""Asking the API about made-up calls, and storing them for it."""

import os
from datetime import UTC, date, datetime

import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from pydantic_ai.models.function import FunctionModel

from earnings_signals import store
from earnings_signals.calls import Transcript, Turn
from earnings_signals.signals import CallSignal, Evidence, SignalKind, Source
from stock_agent import api
from stock_agent.db import Company
from stock_agent.settings import Settings

READ_AT = datetime(2026, 12, 1, tzinfo=UTC)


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
