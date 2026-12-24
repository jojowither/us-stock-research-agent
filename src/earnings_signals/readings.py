"""What every command that uses Call Readings needs: the stored ones, the texts they rest on, and
what they were made with. Loads neither the model nor tracing, unlike `reading`."""

import hashlib
import json
from importlib.resources import files

import psycopg
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from earnings_signals import store
from earnings_signals.calls import Announcement, FiscalQuarter, StoredCall, Transcript
from earnings_signals.returns import announcement_date
from earnings_signals.signals import VALIDATED_FROM, CallReading, CallSignal, Guidance

QUARTER = TypeAdapter(FiscalQuarter)


class CommandFailure(Exception):
    """The command cannot go on; the message says why in one line, and what to run."""

    def __init__(self, message: str, *, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class ReadSignals(BaseModel):
    """The warnings management gave on the call."""

    release_guidance: Guidance = Field(
        description="What the earnings release does to the company's own outlook; 'none' when "
        "it gives no outlook or no release was given."
    )
    signals: list[CallSignal] = Field(
        description="One entry for each kind found, each kind at most once; empty when none."
    )


def reading_instructions() -> str:
    return files("earnings_signals").joinpath("reading_instructions.txt").read_text("utf-8")


def instructions_hash() -> str:
    """Names the current instructions: a reading made under others has another hash."""
    # The field descriptions are instructions too: the model is sent the schema with them.
    schema = json.dumps(ReadSignals.model_json_schema(), sort_keys=True)
    return hashlib.sha256(f"{reading_instructions()}\n{schema}".encode()).hexdigest()[:12]


def valid_quarter(value: str | None) -> FiscalQuarter | None:
    """The --quarter argument, None when it was not given; raises CommandFailure."""
    if value is None:
        return None
    try:
        return QUARTER.validate_python(value)
    except ValidationError:
        raise CommandFailure(
            f"{value!r} is not a fiscal quarter like 2027Q3", exit_code=2
        ) from None


def require_tables(conn: psycopg.Connection) -> None:
    if not store.is_ready(conn):
        raise CommandFailure(
            "the earnings tables do not exist yet; run `uv run signals-ingest-announcements` first",
            exit_code=2,
        )


def stored_calls(conn: psycopg.Connection, quarter: FiscalQuarter | None) -> list[StoredCall]:
    """Every stored call, or those of `quarter`. Raises CommandFailure without any announcement,
    unless a quarter is named: its calls are read with or without one."""
    try:
        calls = store.stored_calls(conn)
    except ValidationError:
        raise CommandFailure(
            "a call is stored under a quarter this version cannot read; delete the rows of "
            "earnings.announcements and earnings.transcripts whose fiscal_quarter is not like "
            "2027Q3, then run `uv run signals-ingest-announcements`"
        ) from None
    if quarter is not None:
        return [call for call in calls if call.fiscal_quarter == quarter]
    if all(call.announced_at is None for call in calls):
        raise CommandFailure(
            "no announcements are stored yet; run `uv run signals-ingest-announcements` first"
        )
    return calls


def find_transcript(
    conn: psycopg.Connection, ticker: str, quarter: FiscalQuarter
) -> Transcript | None:
    """The stored transcript, if any. Raises CommandFailure for one in an older format."""
    try:
        return store.find_transcript(conn, ticker, quarter)
    except ValidationError:
        # Deleted first, since calls Ingestion never asks again for a transcript it has.
        raise CommandFailure(
            f"the {quarter} transcript of {ticker} is stored in an older format; delete its row "
            f"in earnings.transcripts, then run `uv run signals-ingest-calls {ticker}`"
        ) from None


def can_be_validated(call: StoredCall) -> bool:
    """Whether the validation can count the call, by its announcement's date in New York."""
    return call.announced_at is not None and announcement_date(call.announced_at) >= VALIDATED_FROM


def stored_readings(conn: psycopg.Connection) -> dict[tuple[str, str], CallReading | None]:
    """Every stored Call Reading by ticker and Fiscal Quarter; None for one stored in an older
    format, on which store.find_readings fails."""
    rows = conn.execute(
        "SELECT c.ticker, r.fiscal_quarter, r.reading "
        "FROM earnings.readings r JOIN companies c USING (cik) ORDER BY 1, 2"
    ).fetchall()
    readings: dict[tuple[str, str], CallReading | None] = {}
    for ticker, quarter, raw in rows:
        try:
            readings[ticker, quarter] = CallReading.model_validate(raw)
        except ValidationError:
            readings[ticker, quarter] = None
    return readings


def find_release(
    conn: psycopg.Connection, ticker: str, quarter: FiscalQuarter
) -> Announcement | None:
    """The announcement with the quarter's release; None also when the Company published none
    through the SEC, which is stored as an empty text."""
    return next(
        (
            announcement
            for announcement in store.find_announcements(conn, ticker)
            if announcement.fiscal_quarter == quarter and announcement.release_text.strip()
        ),
        None,
    )
