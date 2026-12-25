"""Reading and writing the earnings tables. Every write runs in a transaction of its own (a
savepoint inside an open one), so one Company's failure leaves the others' work in place."""

from dataclasses import dataclass
from datetime import date, datetime
from importlib.resources import files
from typing import Any

import psycopg
from psycopg.rows import class_row, dict_row
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from earnings_signals.calls import (
    Announcement,
    EpsResult,
    FiscalQuarter,
    StoredCall,
    Transcript,
    Turn,
)
from earnings_signals.release_reading import ReleaseReading
from earnings_signals.signals import CallReading
from earnings_signals.validation_report import ValidationReport
from stock_agent import db
from stock_agent.db import DailyPrice
from stock_agent.db import add_company as add_company
from stock_agent.passing import Failure

# The item under which requests for a Company's EPS results are logged.
EPS_ITEM = "eps"


@dataclass(frozen=True)
class RequestHistory:
    """What asking the source for one item has led to so far."""

    item: str
    last_asked: datetime
    last_answered: datetime | None
    failures_since: int
    # All of them, "it has none" included.
    answers: int
    failures: int


class HandCheck(BaseModel):
    """What a person found missing in the Call Readings of one model and set of instructions."""

    calls: int = Field(
        description="Calls checked by hand. They were not chosen at random: calls with a "
        "guidance cut or a customer delay are over-represented."
    )
    missed: int = Field(
        description="Kinds of signal that these calls have and their readings lack, each kind "
        "counted once a call."
    )
    checked_at: AwareDatetime


def apply_schema(conn: psycopg.Connection) -> None:
    db.apply_schema(conn)
    conn.execute(files("earnings_signals").joinpath("schema.sql").read_bytes())
    conn.commit()


def is_ready(conn: psycopg.Connection) -> bool:
    """Whether the earnings tables exist; False before the first earnings Ingestion."""
    return _exists(conn, "earnings.validation_reports")


def save_transcript(
    conn: psycopg.Connection, cik: int, transcript: Transcript, fetched_at: datetime
) -> None:
    """Store the transcript; one without turns records that the source had none."""
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO earnings.transcripts (cik, fiscal_quarter, turns, fetched_at)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (cik, fiscal_quarter) DO UPDATE
            SET turns = EXCLUDED.turns, fetched_at = EXCLUDED.fetched_at
            """,
            (
                cik,
                transcript.fiscal_quarter,
                Jsonb([turn.model_dump() for turn in transcript.turns]),
                fetched_at,
            ),
        )


def find_transcript(
    conn: psycopg.Connection, ticker: str, quarter: FiscalQuarter
) -> Transcript | None:
    """The stored transcript, or None when there is none or the source had none."""
    row = conn.execute(
        """
        SELECT t.turns FROM earnings.transcripts t JOIN companies c USING (cik)
        WHERE c.ticker = %s AND t.fiscal_quarter = %s AND t.turns <> '[]'::jsonb
        """,
        (ticker, quarter),
    ).fetchone()
    if row is None:
        return None
    turns = [Turn.model_validate(turn) for turn in row[0]]
    return Transcript(ticker=ticker, fiscal_quarter=quarter, turns=turns)


def transcript_checks(
    conn: psycopg.Connection, ticker: str
) -> dict[FiscalQuarter, tuple[bool, datetime]]:
    """For each quarter asked for: whether the source had a transcript, and when it was asked."""
    rows = conn.execute(
        """
        SELECT t.fiscal_quarter, t.turns <> '[]'::jsonb, t.fetched_at
        FROM earnings.transcripts t JOIN companies c USING (cik)
        WHERE c.ticker = %s
        """,
        (ticker,),
    ).fetchall()
    return {quarter: (found, fetched_at) for quarter, found, fetched_at in rows}


def save_announcement(conn: psycopg.Connection, cik: int, announcement: Announcement) -> None:
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO earnings.announcements (
                cik, fiscal_quarter, period_end, announced_at, accession_number, release_text
            ) VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (cik, fiscal_quarter) DO UPDATE
            SET period_end = EXCLUDED.period_end, announced_at = EXCLUDED.announced_at,
                accession_number = EXCLUDED.accession_number,
                release_text = EXCLUDED.release_text
            """,
            (
                cik,
                announcement.fiscal_quarter,
                announcement.period_end,
                announcement.announced_at,
                announcement.accession_number,
                announcement.release_text,
            ),
        )


def find_announcements(conn: psycopg.Connection, ticker: str) -> list[Announcement]:
    """The Company's stored announcements, oldest first."""
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT c.ticker, a.fiscal_quarter, a.period_end, a.announced_at,
                   a.accession_number, a.release_text
            FROM earnings.announcements a JOIN companies c USING (cik)
            WHERE c.ticker = %s
            ORDER BY a.announced_at
            """,
            (ticker,),
        ).fetchall()
    return [Announcement.model_validate(row) for row in rows]


def save_eps_results(conn: psycopg.Connection, cik: int, results: list[EpsResult]) -> None:
    """Replace the Company's EPS results."""
    with conn.transaction():
        conn.execute("DELETE FROM earnings.eps_results WHERE cik = %s", (cik,))
        with conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO earnings.eps_results (
                    cik, period_end, reported_on, report_time, reported_eps, estimated_eps
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                [
                    (
                        cik,
                        r.period_end,
                        r.reported_on,
                        r.report_time,
                        r.reported_eps,
                        r.estimated_eps,
                    )
                    for r in results
                ],
            )


def log_request(
    conn: psycopg.Connection, cik: int, item: str, asked_at: datetime, *, answered: bool
) -> None:
    """Record one request to the source; `item` is a fiscal quarter or EPS_ITEM."""
    with conn.transaction():
        conn.execute(
            "INSERT INTO earnings.source_requests (cik, item, asked_at, answered)"
            " VALUES (%s, %s, %s, %s)",
            (cik, item, asked_at, answered),
        )


def requests_since(conn: psycopg.Connection, moment: datetime) -> int:
    """How many requests were made to the source at or after `moment`."""
    row = conn.execute(
        "SELECT count(*) FROM earnings.source_requests WHERE asked_at >= %s", (moment,)
    ).fetchone()
    return 0 if row is None else row[0]


def request_history(conn: psycopg.Connection, ticker: str) -> dict[str, RequestHistory]:
    """What asking for each of the Company's items has led to, by item."""
    with conn.cursor(row_factory=class_row(RequestHistory)) as cursor:
        rows = cursor.execute(
            """
            SELECT s.item, max(s.asked_at) AS last_asked,
                   max(s.asked_at) FILTER (WHERE s.answered) AS last_answered,
                   -- Failures after the last answer; all of them when there was none.
                   count(*) FILTER (WHERE NOT s.answered AND s.asked_at > coalesce(
                       (SELECT max(a.asked_at) FROM earnings.source_requests a
                        WHERE a.cik = s.cik AND a.item = s.item AND a.answered),
                       '-infinity')) AS failures_since,
                   count(*) FILTER (WHERE s.answered) AS answers,
                   count(*) FILTER (WHERE NOT s.answered) AS failures
            FROM earnings.source_requests s JOIN companies c USING (cik)
            WHERE c.ticker = %s
            GROUP BY s.cik, s.item
            """,
            (ticker,),
        ).fetchall()
    return {row.item: row for row in rows}


def find_eps_results(conn: psycopg.Connection, ticker: str) -> list[EpsResult]:
    """The Company's stored EPS results, oldest first."""
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT c.ticker, e.period_end, e.reported_on, e.report_time, e.reported_eps,
                   e.estimated_eps
            FROM earnings.eps_results e JOIN companies c USING (cik)
            WHERE c.ticker = %s
            ORDER BY e.period_end
            """,
            (ticker,),
        ).fetchall()
    return [EpsResult.model_validate(row) for row in rows]


def save_reading(
    conn: psycopg.Connection, cik: int, reading: CallReading, read_at: datetime
) -> None:
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO earnings.readings (cik, fiscal_quarter, reading, read_at)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (cik, fiscal_quarter) DO UPDATE
            SET reading = EXCLUDED.reading, read_at = EXCLUDED.read_at
            """,
            (cik, reading.fiscal_quarter, Jsonb(reading.model_dump(mode="json")), read_at),
        )


def find_readings(conn: psycopg.Connection, ticker: str) -> list[CallReading]:
    """The Company's stored Call Readings, oldest quarter first."""
    rows = conn.execute(
        """
        SELECT r.reading FROM earnings.readings r JOIN companies c USING (cik)
        WHERE c.ticker = %s
        ORDER BY r.fiscal_quarter
        """,
        (ticker,),
    ).fetchall()
    return [CallReading.model_validate(reading) for (reading,) in rows]


def reading_times(conn: psycopg.Connection, ticker: str) -> dict[FiscalQuarter, datetime]:
    """When each of the Company's stored Call Readings was made; reading a call again moves it."""
    rows = conn.execute(
        """
        SELECT r.fiscal_quarter, r.read_at
        FROM earnings.readings r JOIN companies c USING (cik)
        WHERE c.ticker = %s
        """,
        (ticker,),
    ).fetchall()
    return dict(rows)


def save_release_reading(conn: psycopg.Connection, cik: int, reading: ReleaseReading) -> None:
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO earnings.release_readings (cik, fiscal_quarter, reading)
            VALUES (%s, %s, %s)
            ON CONFLICT (cik, fiscal_quarter) DO UPDATE SET reading = EXCLUDED.reading
            """,
            (cik, reading.fiscal_quarter, Jsonb(reading.model_dump(mode="json"))),
        )


def find_release_readings(
    conn: psycopg.Connection, ticker: str
) -> dict[FiscalQuarter, ReleaseReading | None]:
    """The Company's stored Release Readings, also those of a release replaced since: see
    `release_reading.current_reading`. None for one in an older format."""
    if not _exists(conn, "earnings.release_readings"):
        return {}
    rows = conn.execute(
        """
        SELECT r.fiscal_quarter, r.reading
        FROM earnings.release_readings r JOIN companies c USING (cik)
        WHERE c.ticker = %s
        """,
        (ticker,),
    ).fetchall()
    readings: dict[FiscalQuarter, ReleaseReading | None] = {}
    for quarter, raw in rows:
        try:
            readings[quarter] = ReleaseReading.model_validate(raw)
        except ValidationError:
            readings[quarter] = None
    return readings


def add_release_failure(
    conn: psycopg.Connection,
    cik: int,
    quarter: FiscalQuarter,
    accession_number: str,
    model: str,
    instructions_hash: str,
) -> None:
    """Count a failure to read one release, from one again when what it was read with changed."""
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO earnings.release_failures AS f
                (cik, fiscal_quarter, accession_number, model, instructions_hash, tries)
            VALUES (%s, %s, %s, %s, %s, 1)
            ON CONFLICT (cik, fiscal_quarter) DO UPDATE SET
                accession_number = EXCLUDED.accession_number,
                model = EXCLUDED.model,
                instructions_hash = EXCLUDED.instructions_hash,
                tries = CASE
                    WHEN (f.accession_number, f.model, f.instructions_hash) =
                        (EXCLUDED.accession_number, EXCLUDED.model, EXCLUDED.instructions_hash)
                    THEN f.tries + 1 ELSE 1 END
            """,
            (cik, quarter, accession_number, model, instructions_hash),
        )


def release_failures(
    conn: psycopg.Connection, model: str, instructions_hash: str
) -> dict[tuple[int, FiscalQuarter, str], int]:
    """How often each release was not read by this model under these instructions, by CIK, quarter
    and accession number."""
    if not _exists(conn, "earnings.release_failures"):
        return {}
    rows = conn.execute(
        """
        SELECT cik, fiscal_quarter, accession_number, tries
        FROM earnings.release_failures WHERE model = %s AND instructions_hash = %s
        """,
        (model, instructions_hash),
    ).fetchall()
    return {(cik, quarter, accession): tries for cik, quarter, accession, tries in rows}


def _exists(conn: psycopg.Connection, table: str) -> bool:
    """Whether a table that came after the others is there. The API and a dry run read a database
    whose schema is only brought up to date by the next Ingestion."""
    return conn.execute("SELECT to_regclass(%s)", (table,)).fetchone() != (None,)


def save_hand_check(
    conn: psycopg.Connection, model: str, instructions_hash: str, check: HandCheck
) -> None:
    """Replace what was found before for the same model and instructions."""
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO earnings.hand_checks (model, instructions_hash, calls, missed, checked_at)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (model, instructions_hash) DO UPDATE
            SET calls = EXCLUDED.calls, missed = EXCLUDED.missed, checked_at = EXCLUDED.checked_at
            """,
            (model, instructions_hash, check.calls, check.missed, check.checked_at),
        )


def find_hand_check(
    conn: psycopg.Connection, model: str, instructions_hash: str
) -> HandCheck | None:
    if not _exists(conn, "earnings.hand_checks"):
        return None
    with conn.cursor(row_factory=class_row(HandCheck)) as cursor:
        return cursor.execute(
            "SELECT calls, missed, checked_at FROM earnings.hand_checks"
            " WHERE model = %s AND instructions_hash = %s",
            (model, instructions_hash),
        ).fetchone()


@dataclass(frozen=True)
class QuarterRow:
    """A quarter of one Company with an announcement, a Call Reading or both."""

    ticker: str
    name: str
    fiscal_quarter: FiscalQuarter
    announced_at: datetime | None
    # As stored, since one of an older format must not hide the others; None when not read.
    reading: dict[str, Any] | None
    read_at: datetime | None


def announced_or_read_quarters(conn: psycopg.Connection, tickers: list[str]) -> list[QuarterRow]:
    """Every quarter of `tickers` that is announced or read, by ticker, newest quarter first."""
    with conn.cursor(row_factory=class_row(QuarterRow)) as cursor:
        return cursor.execute(
            """
            SELECT c.ticker, c.name, fiscal_quarter, a.announced_at, r.reading, r.read_at
            FROM earnings.announcements a
            FULL JOIN earnings.readings r USING (cik, fiscal_quarter)
            JOIN companies c USING (cik)
            WHERE c.ticker = ANY(%s)
            ORDER BY c.ticker, fiscal_quarter DESC
            """,
            (tickers,),
        ).fetchall()


def stored_calls(conn: psycopg.Connection) -> list[StoredCall]:
    """Every quarter with an announcement or a transcript, by ticker, newest quarter first."""
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT c.ticker, fiscal_quarter, a.announced_at,
                   coalesce(t.turns <> '[]'::jsonb, false) AS has_transcript,
                   r.cik IS NOT NULL AS has_reading
            FROM earnings.announcements a
            FULL JOIN earnings.transcripts t USING (cik, fiscal_quarter)
            LEFT JOIN earnings.readings r USING (cik, fiscal_quarter)
            JOIN companies c USING (cik)
            ORDER BY c.ticker, fiscal_quarter DESC
            """
        ).fetchall()
    return [StoredCall.model_validate(row) for row in rows]


def daily_prices(conn: psycopg.Connection, ticker: str, start: date) -> list[DailyPrice]:
    """The Company's stored prices from `start` on, oldest first. Raises Failure in a database
    whose prices are all from before the open and volume were kept."""
    try:
        rows = _daily_prices(conn, ticker, start)
    except psycopg.errors.UndefinedColumn as error:
        raise Failure(
            "the stored prices have no opening price or volume yet; run "
            "`uv run stock-ingest-prices` first",
            setup=True,
        ) from error
    return [DailyPrice(*row) for row in rows]


def _daily_prices(conn: psycopg.Connection, ticker: str, start: date) -> list[tuple[Any, ...]]:
    return conn.execute(
        """
        SELECT s.trading_day, s.share_price, s.adjusted_close, s.adjusted_open, s.volume
        FROM share_prices s JOIN companies c USING (cik)
        WHERE c.ticker = %s AND s.trading_day >= %s
        ORDER BY s.trading_day
        """,
        (ticker, start),
    ).fetchall()


def save_report(conn: psycopg.Connection, report: ValidationReport) -> None:
    with conn.transaction():
        conn.execute(
            "INSERT INTO earnings.validation_reports (created_at, report) VALUES (%s, %s)",
            (report.created_at, Jsonb(report.model_dump(mode="json"))),
        )


def latest_report(conn: psycopg.Connection) -> ValidationReport | None:
    row = conn.execute(
        "SELECT report FROM earnings.validation_reports ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    return None if row is None else ValidationReport.model_validate(row[0])
