"""Fetching transcripts in turn: Airflow and a command that plan the same requests at once would
spend the day's requests twice on the same calls."""

from datetime import datetime

import httpx
from pydantic import ValidationError

from earnings_signals import call_ingestion
from earnings_signals.call_ingestion import CallIngestion, ingest_calls
from earnings_signals.settings import CallIngestSettings
from stock_agent import db
from stock_agent.passing import Failure

WORK = "transcripts"


def ingest_calls_in_turn(
    *,
    transport: httpx.BaseTransport | None = None,
    request_gap: float = call_ingestion.REQUEST_GAP,
    now: datetime | None = None,
    settings: CallIngestSettings | None = None,
    dry_run: bool = False,
) -> CallIngestion:
    """`ingest_calls` for both groups, once no other process is at it. Raises Failure as it does."""

    def ingest() -> CallIngestion:
        return ingest_calls(
            transport=transport,
            request_gap=request_gap,
            now=now,
            settings=settings,
            dry_run=dry_run,
        )

    try:
        settings = settings or CallIngestSettings()
    except ValidationError:
        return ingest()  # It says what is wrong with them.
    if dry_run:
        return ingest()
    try:
        with db.only_one(settings.database_url, WORK, wait=True):
            return ingest()
    except db.DatabaseUnreachable as error:
        raise Failure(str(error), passing=True, setup=True) from error
