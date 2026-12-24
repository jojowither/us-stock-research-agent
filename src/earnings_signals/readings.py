"""What every command that uses Call Readings needs: the stored ones, the texts they rest on, and
what they were made with. Loads neither the model nor tracing, unlike `reading`."""

import hashlib
import json
from importlib.resources import files
from typing import Any, Self

import psycopg
from pydantic import (
    BaseModel,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from earnings_signals import store
from earnings_signals.calls import Announcement, FiscalQuarter, StoredCall, Transcript, eastern_date
from earnings_signals.signals import (
    VALIDATED_FROM,
    CallReading,
    CallSignal,
    Evidence,
    Guidance,
    OutlookItem,
)
from stock_agent.passing import Failure

QUARTER = TypeAdapter(FiscalQuarter)
# The fields of a Call Signal that only help a reader check it.
READER_FIELDS: dict[str, TypeAdapter[Any]] = {
    "lowered": TypeAdapter(OutlookItem | None),
    "earlier_outlook": TypeAdapter(Evidence | None),
}


class ReadSignals(BaseModel):
    """The warnings management gave on the call."""

    release_guidance: Guidance = Field(
        description="What the earnings release does to the company's own outlook; 'none' when "
        "it gives no outlook, only a first one for a new period, or no release was given."
    )
    signals: list[CallSignal] = Field(
        description="One entry for each kind found, each kind at most once; empty when none."
    )
    # Private, so the model is not told of it.
    _malformed: int = PrivateAttr(default=0)

    @property
    def malformed(self) -> int:
        """How many reader fields the model filled in with something of the wrong shape."""
        return self._malformed

    @model_validator(mode="wrap")
    @classmethod
    def _without_malformed_reader_fields(
        cls, data: Any, validate: ModelWrapValidatorHandler[Self]
    ) -> Self:
        # An error in one would send the whole answer back to the model, which could then drop
        # the signal, or fail the call.
        malformed = 0
        if isinstance(data, dict) and isinstance(data.get("signals"), list):
            signals = []
            for signal in data["signals"]:
                if isinstance(signal, dict):
                    bad = {name for name in READER_FIELDS if _is_malformed(name, signal)}
                    malformed += len(bad)
                    signal = {name: value for name, value in signal.items() if name not in bad}
                signals.append(signal)
            data = {**data, "signals": signals}
        read = validate(data)
        read._malformed = malformed
        return read


def _is_malformed(name: str, signal: dict[str, Any]) -> bool:
    try:
        READER_FIELDS[name].validate_python(signal.get(name))
    except ValidationError:
        return True
    return False


def reading_instructions() -> str:
    return files("earnings_signals").joinpath("reading_instructions.txt").read_text("utf-8")


def instructions_hash() -> str:
    """Names the current instructions: a reading made under others has another hash."""
    # The field descriptions are instructions too: the model is sent the schema with them.
    schema = json.dumps(ReadSignals.model_json_schema(), sort_keys=True)
    return hashlib.sha256(f"{reading_instructions()}\n{schema}".encode()).hexdigest()[:12]


def valid_quarter(value: str | None) -> FiscalQuarter | None:
    """The --quarter argument, None when it was not given; raises Failure."""
    if value is None:
        return None
    try:
        return QUARTER.validate_python(value)
    except ValidationError:
        raise Failure(f"{value!r} is not a fiscal quarter like 2027Q3", setup=True) from None


def require_tables(conn: psycopg.Connection) -> None:
    if not store.is_ready(conn):
        raise Failure(
            "the earnings tables do not exist yet; run `uv run signals-ingest-announcements` first",
            setup=True,
        )


def stored_calls(conn: psycopg.Connection, quarter: FiscalQuarter | None) -> list[StoredCall]:
    """Every stored call, or those of `quarter`. Raises Failure without any announcement,
    unless a quarter is named: its calls are read with or without one."""
    try:
        calls = store.stored_calls(conn)
    except ValidationError:
        raise Failure(
            "a call is stored under a quarter this version cannot read; delete the rows of "
            "earnings.announcements and earnings.transcripts whose fiscal_quarter is not like "
            "2027Q3, then run `uv run signals-ingest-announcements`"
        ) from None
    if quarter is not None:
        return [call for call in calls if call.fiscal_quarter == quarter]
    if all(call.announced_at is None for call in calls):
        raise Failure(
            "no announcements are stored yet; run `uv run signals-ingest-announcements` first"
        )
    return calls


def find_transcript(
    conn: psycopg.Connection, ticker: str, quarter: FiscalQuarter
) -> Transcript | None:
    """The stored transcript, if any. Raises Failure for one in an older format."""
    try:
        return store.find_transcript(conn, ticker, quarter)
    except ValidationError:
        # Deleted first, since calls Ingestion never asks again for a transcript it has.
        raise Failure(
            f"the {quarter} transcript of {ticker} is stored in an older format; delete its row "
            f"in earnings.transcripts, then run `uv run signals-ingest-calls {ticker}`"
        ) from None


def find_announcements(conn: psycopg.Connection, ticker: str) -> list[Announcement]:
    """The Company's announcements, oldest first. Raises Failure for one in an older format."""
    try:
        return store.find_announcements(conn, ticker)
    except ValidationError:
        raise Failure(
            f"an announcement of {ticker} is stored in an older format; delete the Company's "
            "rows in earnings.announcements, then run "
            f"`uv run signals-ingest-announcements {ticker}`"
        ) from None


def can_be_validated(call: StoredCall) -> bool:
    """Whether the validation can count the call, by its announcement's date in New York."""
    return call.announced_at is not None and eastern_date(call.announced_at) >= VALIDATED_FROM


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
            for announcement in find_announcements(conn, ticker)
            if announcement.fiscal_quarter == quarter and announcement.release_text.strip()
        ),
        None,
    )
