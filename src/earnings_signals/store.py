"""Reading and writing the earnings tables. Every write runs in a transaction of its own (a
savepoint inside an open one), so one Company's failure leaves the others' work in place."""

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from importlib.resources import files
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import class_row, dict_row
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter, ValidationError

from earnings_signals.calls import (
    Announcement,
    EpsResult,
    FiscalQuarter,
    StoredCall,
    Transcript,
    Turn,
)
from earnings_signals.reading_log import LoggedReading, TranscriptVersions
from earnings_signals.release_reading import ReleaseReading
from earnings_signals.signals import CallReading
from earnings_signals.validation_report import ValidationReport
from earnings_signals.wrong_call import RULE, HoldReason, why_held
from stock_agent import db
from stock_agent.db import DailyPrice
from stock_agent.db import add_company as add_company
from stock_agent.passing import Failure

# The item under which requests for a Company's EPS results are logged.
EPS_ITEM = "eps"

type CallKey = tuple[str, FiscalQuarter]

_TURNS = TypeAdapter(list[Turn])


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
    judge_transcripts(conn)
    conn.commit()


def is_ready(conn: psycopg.Connection) -> bool:
    """Whether the earnings tables exist; False before the first earnings Ingestion."""
    return _exists(conn, "earnings.validation_reports")


def save_transcript(
    conn: psycopg.Connection, cik: int, transcript: Transcript, fetched_at: datetime
) -> HoldReason | None:
    """Store the transcript; one without turns records that the source had none. Returns why it is
    held, if it is."""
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
        judge_transcripts(conn)
    return why_held(transcript.turns)


def judge_transcripts(conn: psycopg.Connection) -> None:
    """Store the present rule's verdict on every transcript ever stored that has none yet; in a
    database from before the rule, after bringing its schema up to date."""
    if not _exists(conn, "earnings.transcript_verdicts"):
        # Which comes back here.
        apply_schema(conn)
        return
    unjudged = conn.execute(
        """
        SELECT DISTINCT ON (h.value_md5) h.value_md5, h.value -> 'turns'
        FROM earnings.source_history h
        WHERE h.source = 'transcripts' AND h.value IS NOT NULL AND (
            SELECT v.rule FROM earnings.transcript_verdicts v
            WHERE v.value_md5 = h.value_md5 ORDER BY v.id DESC LIMIT 1
        ) IS DISTINCT FROM %s
        """,
        (RULE,),
    ).fetchall()
    for value_md5, raw in unjudged:
        try:
            held = why_held(_TURNS.validate_python(raw))
        except ValidationError:
            # In an older format, which whoever reads it reports.
            continue
        conn.execute(
            "INSERT INTO earnings.transcript_verdicts (value_md5, rule, held) VALUES (%s, %s, %s)",
            (value_md5, RULE, held),
        )


def transcript_versions(
    conn: psycopg.Connection, tickers: list[str] | None = None
) -> dict[CallKey, TranscriptVersions]:
    """The transcripts ever stored of each call of `tickers`, or of all Companies, by ticker and
    Fiscal Quarter; empty in a database the next Ingestion has yet to migrate."""
    if not _exists(conn, "earnings.transcript_verdicts"):
        return {}
    rows = conn.execute(
        """
        SELECT c.ticker, h.item, coalesce(h.fetched_at, h.recorded_at), v.held
        FROM earnings.source_history h JOIN companies c USING (cik)
        LEFT JOIN LATERAL (
            SELECT held FROM earnings.transcript_verdicts
            WHERE value_md5 = h.value_md5 ORDER BY id DESC LIMIT 1
        ) v ON true
        WHERE h.source = 'transcripts'
            AND (%(tickers)s::text[] IS NULL OR c.ticker = ANY(%(tickers)s))
        ORDER BY h.id
        """,
        {"tickers": tickers},
    ).fetchall()
    found: dict[CallKey, list[tuple[datetime, HoldReason | None]]] = {}
    for ticker, quarter, since, held in rows:
        version = since, None if held is None else HoldReason(held)
        found.setdefault((ticker, quarter), []).append(version)
    return {key: TranscriptVersions(versions) for key, versions in found.items()}


def held_transcripts(
    conn: psycopg.Connection, tickers: list[str] | None = None
) -> dict[CallKey, HoldReason]:
    """The calls whose stored transcript is held, and why. Everything else here treats it as not
    there."""
    return {
        key: held
        for key, versions in transcript_versions(conn, tickers).items()
        if (held := versions.held) is not None
    }


def find_transcript(
    conn: psycopg.Connection, ticker: str, quarter: FiscalQuarter
) -> Transcript | None:
    """The stored transcript, or None when there is none, the source had none or it is held."""
    if (ticker, quarter) in held_transcripts(conn, [ticker]):
        return None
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
    """For each quarter asked for: whether the source had a transcript that is not held, and when
    it was asked."""
    rows = conn.execute(
        """
        SELECT t.fiscal_quarter, t.turns <> '[]'::jsonb, t.fetched_at
        FROM earnings.transcripts t JOIN companies c USING (cik)
        WHERE c.ticker = %s
        """,
        (ticker,),
    ).fetchall()
    held = held_transcripts(conn, [ticker])
    return {
        quarter: (found and (ticker, quarter) not in held, fetched_at)
        for quarter, found, fetched_at in rows
    }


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


class Source(StrEnum):
    """What a source gives that can change later without anybody noticing; the tables' names."""

    ANNOUNCEMENTS = "announcements"
    EPS_RESULTS = "eps_results"


@dataclass(frozen=True)
class SourceVersion:
    """One version of an item, as the source gave it."""

    id: int
    item: str
    # None when the item was removed. Of an announcement only its time.
    value: dict[str, object] | None
    recorded_at: datetime


def source_versions(conn: psycopg.Connection, source: Source) -> dict[str, list[SourceVersion]]:
    """Every version of the source's items by ticker, oldest first; empty in a database the next
    Ingestion has yet to migrate."""
    if not _exists(conn, "earnings.source_history"):
        return {}
    rows = conn.execute(
        """
        SELECT c.ticker, h.id, h.item,
               CASE WHEN h.source = 'announcements' AND h.value IS NOT NULL
                    THEN jsonb_build_object('announced_at', h.value -> 'announced_at')
                    ELSE h.value END,
               h.recorded_at
        FROM earnings.source_history h JOIN companies c USING (cik)
        WHERE h.source = %s ORDER BY h.id
        """,
        (source,),
    ).fetchall()
    found: dict[str, list[SourceVersion]] = {}
    for ticker, *version in rows:
        found.setdefault(ticker, []).append(SourceVersion(*version))
    return found


def history_end(conn: psycopg.Connection) -> int:
    """The last row of the source history."""
    row = conn.execute("SELECT coalesce(max(id), 0) FROM earnings.source_history").fetchone()
    assert row is not None
    return row[0]


def changes_listed_until(conn: psycopg.Connection) -> int | None:
    """The last row of the source history signals-update has listed the changes of; None when it
    never has."""
    if not _exists(conn, "earnings.listed_changes"):
        return None
    row = conn.execute("SELECT max(until_id) FROM earnings.listed_changes").fetchone()
    return None if row is None else row[0]


def save_listed_changes(conn: psycopg.Connection, until_id: int) -> None:
    with conn.transaction():
        conn.execute(
            "INSERT INTO earnings.listed_changes (listed_at, until_id)"
            " VALUES (clock_timestamp(), %s)",
            (until_id,),
        )


def save_look(conn: psycopg.Connection, cik: int, looked_for_at: datetime) -> None:
    """Record that the Company's announcements were looked for, whether or not one was new."""
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO earnings.announcement_looks AS stored (cik, looked_for_at)
            VALUES (%s, %s)
            ON CONFLICT (cik) DO UPDATE
            SET looked_for_at = greatest(stored.looked_for_at, EXCLUDED.looked_for_at)
            """,
            (cik, looked_for_at),
        )


def last_looks(conn: psycopg.Connection) -> dict[str, datetime]:
    """When each Company's announcements were last looked for, by ticker; one whose time is not
    known is left out."""
    if not _exists(conn, "earnings.announcement_looks"):
        return {}
    rows = conn.execute(
        "SELECT c.ticker, l.looked_for_at"
        " FROM earnings.announcement_looks l JOIN companies c USING (cik)"
    ).fetchall()
    return dict(rows)


def price_days(conn: psycopg.Connection, since: date) -> dict[str, list[date]]:
    """The Trading Days from `since` on that each Company has a price of, by ticker."""
    rows = conn.execute(
        """
        SELECT c.ticker, array_agg(s.trading_day) FROM share_prices s JOIN companies c USING (cik)
        -- A price of zero counts as none wherever returns are computed.
        WHERE s.trading_day >= %s AND s.adjusted_close > 0 GROUP BY c.ticker
        """,
        (since,),
    ).fetchall()
    return dict(rows)


def last_price_days(conn: psycopg.Connection) -> dict[str, date]:
    """The last Trading Day each Company has a price of, by ticker."""
    rows = conn.execute(
        """
        SELECT c.ticker, last.trading_day FROM companies c
        -- One step in the index for each Company, not a scan of every price.
        CROSS JOIN LATERAL (
            SELECT trading_day FROM share_prices s WHERE s.cik = c.cik
            ORDER BY trading_day DESC LIMIT 1
        ) last
        """
    ).fetchall()
    return dict(rows)


def save_eps_results(
    conn: psycopg.Connection, cik: int, results: list[EpsResult], fetched_at: datetime
) -> None:
    """Replace the Company's EPS results. One whose figures the source gives again unchanged keeps
    the time it was first fetched, also when that is not known."""
    with conn.transaction():
        conn.execute(
            "DELETE FROM earnings.eps_results WHERE cik = %s AND period_end <> ALL(%s)",
            (cik, [r.period_end for r in results]),
        )
        with conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO earnings.eps_results AS stored (
                    cik, period_end, reported_on, report_time, reported_eps, estimated_eps,
                    fetched_at, complete_since
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (cik, period_end) DO UPDATE
                SET reported_on = EXCLUDED.reported_on, report_time = EXCLUDED.report_time,
                    reported_eps = EXCLUDED.reported_eps, estimated_eps = EXCLUDED.estimated_eps,
                    fetched_at = EXCLUDED.fetched_at,
                    -- A correction keeps the time, but not one of the day it was reported on: that
                    -- day decides which announcement the figures belong to.
                    complete_since = CASE
                        WHEN EXCLUDED.complete_since IS NOT NULL
                            AND stored.reported_eps IS NOT NULL
                            AND stored.estimated_eps IS NOT NULL
                            AND stored.reported_on = EXCLUDED.reported_on
                        THEN stored.complete_since ELSE EXCLUDED.complete_since END
                WHERE (stored.reported_on, stored.report_time, stored.reported_eps,
                       stored.estimated_eps)
                    IS DISTINCT FROM (EXCLUDED.reported_on, EXCLUDED.report_time,
                                      EXCLUDED.reported_eps, EXCLUDED.estimated_eps)
                """,
                [
                    (
                        cik,
                        r.period_end,
                        r.reported_on,
                        r.report_time,
                        r.reported_eps,
                        r.estimated_eps,
                        fetched_at,
                        None if r.numbers is None else fetched_at,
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


def eps_complete_since(conn: psycopg.Connection, ticker: str) -> dict[date, datetime]:
    """When both figures of each of the Company's EPS results were first stored, by the end of its
    period; one whose time is not known is left out."""
    # Read as JSON, which has no such key in a database the next Ingestion has yet to migrate.
    rows = conn.execute(
        """
        SELECT period_end, (to_jsonb(e) ->> 'complete_since')::timestamptz AS since
        FROM earnings.eps_results e JOIN companies c USING (cik) WHERE c.ticker = %s
        """,
        (ticker,),
    ).fetchall()
    return {period_end: since for period_end, since in rows if since is not None}


def eps_answers(conn: psycopg.Connection, ticker: str) -> list[datetime]:
    """When the source answered a request for the Company's EPS results, "it has none" included;
    oldest first."""
    rows = conn.execute(
        """
        SELECT s.asked_at FROM earnings.source_requests s JOIN companies c USING (cik)
        WHERE c.ticker = %s AND s.item = %s AND s.answered ORDER BY s.asked_at
        """,
        (ticker, EPS_ITEM),
    ).fetchall()
    return [asked_at for (asked_at,) in rows]


def save_reading(
    conn: psycopg.Connection, cik: int, reading: CallReading, read_at: datetime
) -> None:
    """Add a Call Reading to the log, beside any made before."""
    with conn.transaction():
        conn.execute(
            "INSERT INTO earnings.call_reading_log (cik, fiscal_quarter, reading, read_at)"
            " VALUES (%s, %s, %s, %s)",
            (cik, reading.fiscal_quarter, Jsonb(reading.model_dump(mode="json")), read_at),
        )


def save_release_reading(conn: psycopg.Connection, cik: int, reading: ReleaseReading) -> None:
    """Add a Release Reading to the log, beside any made before."""
    with conn.transaction():
        conn.execute(
            "INSERT INTO earnings.release_reading_log (cik, fiscal_quarter, reading, read_at)"
            " VALUES (%s, %s, %s, %s)",
            (cik, reading.fiscal_quarter, Jsonb(reading.model_dump(mode="json")), reading.read_at),
        )


def call_reading_log(
    conn: psycopg.Connection, tickers: list[str] | None = None
) -> dict[CallKey, list[LoggedReading[CallReading]]]:
    """Every Call Reading ever made, of `tickers` or of all Companies, by ticker and Fiscal
    Quarter. Use `readings.chosen_call_readings` for the one that counts."""
    return _logged(conn, _call_log(conn), CallReading, tickers)


def release_reading_log(
    conn: psycopg.Connection, tickers: list[str] | None = None
) -> dict[CallKey, list[LoggedReading[ReleaseReading]]]:
    """The same for Release Readings; see `readings.chosen_release_readings`."""
    if _exists(conn, "earnings.release_reading_log"):
        log = sql.SQL(
            "SELECT cik, fiscal_quarter, reading, read_at, migrated,"
            " NULL AS overwrote_instructions FROM earnings.release_reading_log"
        )
    elif _exists(conn, "earnings.release_readings"):
        log = sql.SQL(
            "SELECT cik, fiscal_quarter, reading, (reading ->> 'read_at')::timestamptz AS read_at,"
            " true AS migrated, NULL AS overwrote_instructions FROM earnings.release_readings"
            " WHERE reading ->> 'read_at' IS NOT NULL"
        )
    else:
        return {}
    return _logged(conn, log, ReleaseReading, tickers)


def _call_log(conn: psycopg.Connection) -> sql.SQL:
    """A query for the log's rows, or for those of the table before it, which the next Ingestion
    moves over."""
    if _exists(conn, "earnings.call_reading_log"):
        return sql.SQL(
            "SELECT cik, fiscal_quarter, reading, read_at, migrated, overwrote_instructions"
            " FROM earnings.call_reading_log"
        )
    return sql.SQL(
        "SELECT cik, fiscal_quarter, reading, read_at, true AS migrated,"
        " NULL AS overwrote_instructions FROM earnings.readings"
    )


def _logged[Reading: (CallReading, ReleaseReading)](
    conn: psycopg.Connection, log: sql.SQL, kind: type[Reading], tickers: list[str] | None
) -> dict[CallKey, list[LoggedReading[Reading]]]:
    rows = conn.execute(
        sql.SQL(
            """
            SELECT c.ticker, r.fiscal_quarter, r.reading, r.read_at, r.migrated,
                   r.overwrote_instructions
            FROM ({}) r JOIN companies c USING (cik)
            WHERE %(tickers)s::text[] IS NULL OR c.ticker = ANY(%(tickers)s)
            ORDER BY c.ticker, r.fiscal_quarter, r.read_at
            """
        ).format(log),
        {"tickers": tickers},
    ).fetchall()
    found: dict[CallKey, list[LoggedReading[Reading]]] = {}
    for ticker, quarter, raw, read_at, migrated, overwrote in rows:
        try:
            reading = kind.model_validate(raw)
        except ValidationError:
            reading = None
        logged = LoggedReading(reading, read_at, migrated, overwrote)
        found.setdefault((ticker, quarter), []).append(logged)
    return found


def release_accessions(
    conn: psycopg.Connection, tickers: list[str] | None = None
) -> dict[CallKey, str]:
    """The number of each Earnings Release stored now, by ticker and Fiscal Quarter. A quarter
    announced without a release is not in it."""
    rows = conn.execute(
        """
        SELECT c.ticker, a.fiscal_quarter, a.accession_number
        FROM earnings.announcements a JOIN companies c USING (cik)
        WHERE a.release_text ~ '\\S'
            AND (%(tickers)s::text[] IS NULL OR c.ticker = ANY(%(tickers)s))
        """,
        {"tickers": tickers},
    ).fetchall()
    return {(ticker, quarter): accession for ticker, quarter, accession in rows}


def calls_with_transcript(
    conn: psycopg.Connection, tickers: list[str] | None = None
) -> set[CallKey]:
    """The calls that `find_transcript` finds, by ticker and Fiscal Quarter."""
    rows = conn.execute(
        """
        SELECT c.ticker, t.fiscal_quarter
        FROM earnings.transcripts t JOIN companies c USING (cik)
        WHERE t.turns <> '[]'::jsonb
            AND (%(tickers)s::text[] IS NULL OR c.ticker = ANY(%(tickers)s))
        """,
        {"tickers": tickers},
    ).fetchall()
    return {(ticker, quarter) for ticker, quarter in rows} - held_transcripts(conn, tickers).keys()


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


def announced_or_read_quarters(conn: psycopg.Connection, tickers: list[str]) -> list[QuarterRow]:
    """Every quarter of `tickers` that is announced or read, by ticker, newest quarter first."""
    with conn.cursor(row_factory=class_row(QuarterRow)) as cursor:
        return cursor.execute(
            sql.SQL(
                """
                SELECT c.ticker, c.name, fiscal_quarter, a.announced_at
                FROM earnings.announcements a
                FULL JOIN (SELECT DISTINCT cik, fiscal_quarter FROM ({}) log) r
                    USING (cik, fiscal_quarter)
                JOIN companies c USING (cik)
                WHERE c.ticker = ANY(%s)
                ORDER BY c.ticker, fiscal_quarter DESC
                """
            ).format(_call_log(conn)),
            (tickers,),
        ).fetchall()


def stored_calls(conn: psycopg.Connection) -> list[StoredCall]:
    """Every quarter with an announcement or a transcript, by ticker, newest quarter first."""
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            sql.SQL(
                """
                SELECT c.ticker, fiscal_quarter, a.announced_at,
                       coalesce(t.turns <> '[]'::jsonb, false) AS has_transcript,
                       r.cik IS NOT NULL AS has_reading
                FROM earnings.announcements a
                FULL JOIN earnings.transcripts t USING (cik, fiscal_quarter)
                LEFT JOIN (SELECT DISTINCT cik, fiscal_quarter FROM ({}) log) r
                    USING (cik, fiscal_quarter)
                JOIN companies c USING (cik)
                ORDER BY c.ticker, fiscal_quarter DESC
                """
            ).format(_call_log(conn))
        ).fetchall()
    held = held_transcripts(conn)
    for row in rows:
        if (row["ticker"], row["fiscal_quarter"]) in held:
            row["has_transcript"] = False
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
