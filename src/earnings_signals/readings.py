"""What every command that uses Call Readings needs: the stored ones, the texts they rest on, and
what they were made with. Loads neither the model nor tracing, unlike `reading`."""

import hashlib
import json
from collections.abc import Callable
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
from earnings_signals.calls import (
    Announcement,
    FiscalQuarter,
    StoredCall,
    Transcript,
    eastern_date,
    previous_quarter,
)
from earnings_signals.groups import counts_from
from earnings_signals.reading_log import NONE_STORED, ChosenReading, choose_reading
from earnings_signals.release_instructions import release_instructions_hash
from earnings_signals.release_reading import ReleaseReading
from earnings_signals.signals import (
    VALIDATED_MODEL,
    CallReading,
    CallSignal,
    Evidence,
    Guidance,
    OutlookItem,
)
from stock_agent import db
from stock_agent.error_text import first_line
from stock_agent.passing import Failure
from stock_agent.settings import DatabaseSettings, explain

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


NOT_CHECKED = (
    "stored transcripts have not been checked by the present rule for held ones; run "
    "`uv run signals-update` first"
)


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


def from_database[T](
    query: Callable[[psycopg.Connection], T], doing: str, *, read_only: bool = False
) -> T:
    """What `query` gives, committed. Raises Failure when it cannot; `doing` says what failed, as
    in "the database could not list the readings"."""
    try:
        settings = DatabaseSettings()
    except ValidationError as error:
        problems = "; ".join(explain(problem) for problem in error.errors())
        raise Failure(problems, setup=True) from None
    try:
        with db.connect(settings.database_url) as conn:
            conn.read_only = read_only
            require_tables(conn)
            return query(conn)
    except db.DatabaseUnreachable as error:
        raise Failure(str(error), setup=True) from error
    except psycopg.Error as error:
        raise Failure(f"the database could not {doing} ({first_line(error)})") from error


def require_verdicts(conn: psycopg.Connection) -> None:
    """For a command that stores nothing of its own before it uses transcripts. Raises Failure."""
    if not store.are_transcripts_checked(conn):
        raise Failure(NOT_CHECKED, setup=True)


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
    """The stored transcript, if any and not held. Raises Failure for one in an older format."""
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
    return call.announced_at is not None and eastern_date(call.announced_at) >= counts_from(
        call.ticker
    )


def chosen_call_readings(
    conn: psycopg.Connection, tickers: list[str] | None = None, *, model: str = VALIDATED_MODEL
) -> dict[store.CallKey, ChosenReading[CallReading]]:
    """The Call Reading that counts for each read call of `tickers`, or of all Companies, by ticker
    and Fiscal Quarter; see `reading_log.choose_reading` for when none does."""
    log = store.call_reading_log(conn, tickers)
    accessions = store.release_accessions(conn, tickers)
    transcripts = store.calls_with_transcript(conn, tickers)
    versions = store.transcript_versions(conn, tickers)
    instructions = instructions_hash()
    found = {}
    for key, readings in log.items():
        previous = (key[0], previous_quarter(key[1]))
        chosen = choose_reading(
            readings,
            model=model,
            instructions=instructions,
            release_accession=accessions.get(key),
            previous_call_stored=previous in transcripts,
            transcripts=versions.get(key, NONE_STORED),
            previous_transcripts=versions.get(previous, NONE_STORED),
        )
        if chosen is not None:
            found[key] = chosen
    return found


def chosen_release_readings(
    conn: psycopg.Connection, tickers: list[str] | None = None, *, model: str = VALIDATED_MODEL
) -> dict[store.CallKey, ChosenReading[ReleaseReading]]:
    """The same for Release Readings."""
    accessions = store.release_accessions(conn, tickers)
    instructions = release_instructions_hash()
    return {
        key: chosen
        for key, readings in store.release_reading_log(conn, tickers).items()
        if (
            chosen := choose_reading(
                readings,
                model=model,
                instructions=instructions,
                release_accession=accessions.get(key),
            )
        )
    }


def find_release(
    conn: psycopg.Connection, ticker: str, quarter: FiscalQuarter
) -> Announcement | None:
    """The announcement with the quarter's release; None also when the Company published none
    through the SEC, which is stored as an empty text."""
    announcements = {a.fiscal_quarter: a for a in find_announcements(conn, ticker)}
    # Whether it has a text is not decided here: `chosen_call_readings` must agree, or a call would
    # be read without a release that is taken to be stored, again and again.
    if (ticker, quarter) not in store.release_accessions(conn, [ticker]):
        return None
    return announcements.get(quarter)
