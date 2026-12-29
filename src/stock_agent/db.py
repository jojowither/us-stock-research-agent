from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from importlib.resources import files

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from stock_agent.error_text import first_line
from stock_agent.facts import Filing, FinancialFact, FinancialMetric
from stock_agent.filing_text import Passage
from stock_agent.market_calendar import HOLIDAY_LIST, IS_TRADING_DAY, LISTED_FROM


@dataclass(frozen=True)
class Company:
    cik: int
    ticker: str
    name: str


@dataclass(frozen=True)
class ReportedFact:
    """A Financial Fact plus the SEC accession number of its Filing, kept for links."""

    fact: FinancialFact
    accession_number: str


class DatabaseUnreachable(Exception):
    """Postgres could not be reached; the message says why, without the password."""


# Long enough for a local Docker container, short enough that a wrong host fails fast.
CONNECT_TIMEOUT_SECONDS = 5


def connect(database_url: str) -> psycopg.Connection:
    """Connect, or raise DatabaseUnreachable naming the host but never the password."""
    try:
        return psycopg.connect(database_url, connect_timeout=CONNECT_TIMEOUT_SECONDS)
    except psycopg.ProgrammingError as error:
        # psycopg's own message may quote part of the URL, password included.
        raise DatabaseUnreachable(
            "DATABASE_URL is not a valid Postgres connection URL, "
            "e.g. postgresql://stock:stock@localhost:5432/stock"
        ) from error
    except psycopg.OperationalError as error:
        where = conninfo_to_dict(database_url)
        raise DatabaseUnreachable(
            f"cannot connect to the database at {where.get('host', 'localhost')}:"
            f"{where.get('port', 5432)} ({_reason(error)}); "
            "is it running? Start it with `docker compose up -d`"
        ) from error


def _reason(error: psycopg.OperationalError) -> str:
    """The server's or the network's reason, without psycopg's per-address repeats."""
    return first_line(error).rsplit(" failed: ", 1)[-1].removeprefix("FATAL:").strip()


# Every table schema.sql creates; a test keeps the two in step. One DROP or TRUNCATE
# naming them all needs no order, since Postgres drops references among them together.
TABLES = ("price_requests", "share_prices", "passages", "financial_facts", "companies")


def drop_tables_sql() -> sql.Composed:
    tables = sql.SQL(", ").join(map(sql.Identifier, TABLES))
    return sql.SQL("DROP TABLE IF EXISTS {}").format(tables)


def apply_schema(conn: psycopg.Connection) -> None:
    # One at a time: two processes that both make a missing table would fail each other.
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('schema', 0))")
    # Bytes, because psycopg only accepts literal strings as SQL text, to block injection.
    conn.execute(files("stock_agent").joinpath("schema.sql").read_bytes())
    conn.commit()


@contextmanager
def only_one(database_url: str, work: str, *, wait: bool) -> Iterator[bool]:
    """Hold the named work for this process alone, whichever program it is, until the block ends or
    the process dies. Yields whether it is held: always with `wait`, which waits for the other
    process; without it, False when another one has it. Raises DatabaseUnreachable."""
    with connect(database_url) as conn:
        # No transaction stays open while the work is done.
        conn.autocommit = True
        if wait:
            conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (work,))
            yield True
        else:
            row = conn.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (work,)
            ).fetchone()
            yield row is not None and row[0]


def add_company(conn: psycopg.Connection, company: Company) -> None:
    """Store the Company, or its new ticker and name, leaving what it already has in place."""
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO companies (cik, ticker, name) VALUES (%s, %s, %s)
            ON CONFLICT (cik) DO UPDATE SET ticker = EXCLUDED.ticker, name = EXCLUDED.name
            """,
            (company.cik, company.ticker, company.name),
        )


def save_company(conn: psycopg.Connection, company: Company, facts: list[ReportedFact]) -> None:
    """Replace one Company's Financial Facts in a single transaction.

    Replacing rather than only upserting drops a Fiscal Year the SEC no longer
    reports, so the table always matches the latest Ingestion; a failure rolls
    back to the previous Financial Facts.
    """
    with conn.transaction():
        add_company(conn, company)
        conn.execute("DELETE FROM financial_facts WHERE cik = %s", (company.cik,))
        with conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO financial_facts (
                    cik, metric, fiscal_year, period_end, value, unit, form, filed_on,
                    accession_number
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    (
                        company.cik,
                        r.fact.metric,
                        r.fact.fiscal_year,
                        r.fact.period_end,
                        r.fact.value,
                        r.fact.unit,
                        r.fact.filing.form,
                        r.fact.filing.filed_on,
                        r.accession_number,
                    )
                    for r in facts
                ],
            )


@dataclass(frozen=True)
class StoredPassage:
    """A Passage as Ingestion stores it: its text, place and embedding."""

    section: str
    position: int
    text: str
    embedding_key: str
    embedding: list[float]


def stored_embeddings(conn: psycopg.Connection, keys: list[str]) -> dict[str, list[float]]:
    """The embeddings already stored under any of `keys`."""
    # In a transaction of its own, so a failed read rolls back only itself, not the other
    # Companies' writes in this Ingestion.
    with conn.transaction():
        rows = conn.execute(
            "SELECT DISTINCT ON (embedding_key) embedding_key, embedding::text FROM passages"
            " WHERE embedding_key = ANY(%s)",
            (keys,),
        ).fetchall()
    return {key: _vector(text) for key, text in rows}


def save_passages(
    conn: psycopg.Connection,
    cik: int,
    accession_number: str,
    filing: Filing,
    passages: list[StoredPassage],
) -> None:
    """Replace one Company's Passages with those of one Filing, in a single transaction."""
    with conn.transaction():
        conn.execute("DELETE FROM passages WHERE cik = %s", (cik,))
        with conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO passages (
                    id, cik, accession_number, form, filed_on, section, position, text,
                    embedding_key, embedding
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector)
                """,
                [
                    (
                        f"{accession_number}-{p.section}-{p.position}",
                        cik,
                        accession_number,
                        filing.form,
                        filing.filed_on,
                        p.section,
                        p.position,
                        p.text,
                        p.embedding_key,
                        _vector_text(p.embedding),
                    )
                    for p in passages
                ],
            )


def find_passages(conn: psycopg.Connection, ticker: str) -> list[Passage]:
    """The Company's stored Passages, in their order in the Filing."""
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT p.id, c.ticker, p.accession_number, p.form, p.filed_on, p.section,
                   p.position, p.text
            FROM passages p JOIN companies c USING (cik)
            WHERE c.ticker = %s
            ORDER BY p.section, p.position
            """,
            (ticker,),
        ).fetchall()
    return [_passage(row) for row in rows]


# Hybrid search: the best candidates by meaning and by words, fused by Reciprocal Rank
# Fusion. k = 60 is the constant of the paper that introduced it (Cormack et al., 2009).
SEARCH_CANDIDATES = 20
RRF_K = 60


def search_passages(
    conn: psycopg.Connection, ticker: str, query: str, query_embedding: list[float], limit: int
) -> list[Passage]:
    """The Company's Passages that best match `query`: each scores 1 / (k + rank) for its
    rank by embedding similarity and for its rank by full-text match, summed."""
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cursor:
        # The vector index finds the nearest Passages of every Company, then the Company
        # filter drops the others; scanning on until enough remain keeps by_meaning at its
        # candidates. pgvector 1.0 defaults to this, but a server may be set otherwise.
        cursor.execute("SET LOCAL hnsw.iterative_scan = strict_order")
        rows = cursor.execute(
            """
            WITH company AS (
                SELECT cik FROM companies WHERE ticker = %(ticker)s
            ),
            by_meaning AS (
                SELECT p.id,
                       row_number() OVER (ORDER BY p.embedding <=> %(embedding)s::vector) AS rank
                FROM passages p JOIN company USING (cik)
                ORDER BY p.embedding <=> %(embedding)s::vector
                LIMIT %(candidates)s
            ),
            by_words AS (
                SELECT p.id,
                       row_number() OVER (ORDER BY ts_rank_cd(p.search, q) DESC) AS rank
                FROM passages p JOIN company USING (cik),
                     -- Any word of the query, not all: the agent writes a few keywords, and
                     -- a Passage holding more of them ranks higher. The words are stemmed
                     -- already, so the 'simple' configuration keeps them as they are.
                     to_tsquery('simple', array_to_string(ARRAY(
                         SELECT quote_literal(word)
                         FROM unnest(tsvector_to_array(to_tsvector('english', %(query)s))) word
                     ), ' | ')) q
                WHERE p.search @@ q
                ORDER BY ts_rank_cd(p.search, q) DESC
                LIMIT %(candidates)s
            ),
            fused AS (
                SELECT id, sum(1.0 / (%(k)s + rank)) AS score
                FROM (SELECT * FROM by_meaning UNION ALL SELECT * FROM by_words) ranked
                GROUP BY id
            )
            SELECT p.id, c.ticker, p.accession_number, p.form, p.filed_on, p.section,
                   p.position, p.text
            FROM fused JOIN passages p USING (id) JOIN companies c USING (cik)
            ORDER BY fused.score DESC, p.section, p.position
            LIMIT %(limit)s
            """,
            {
                "ticker": ticker,
                "query": query,
                "embedding": _vector_text(query_embedding),
                "candidates": SEARCH_CANDIDATES,
                "k": RRF_K,
                "limit": limit,
            },
        ).fetchall()
    return [_passage(row) for row in rows]


def _passage(row: dict) -> Passage:
    return Passage(
        id=row["id"],
        ticker=row["ticker"],
        accession_number=row["accession_number"],
        filing=Filing(form=row["form"], filed_on=row["filed_on"]),
        section=row["section"],
        position=row["position"],
        text=row["text"],
    )


def _vector_text(vector: list[float]) -> str:
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


def _vector(text: str) -> list[float]:
    return [float(x) for x in text.strip("[]").split(",")]


def any_company_stored(conn: psycopg.Connection) -> bool:
    """Whether Ingestion has stored any Company; False before the first Ingestion too."""
    if conn.execute("SELECT to_regclass('companies')").fetchone() == (None,):
        return False
    return conn.execute("SELECT EXISTS (SELECT 1 FROM companies)").fetchone() == (True,)


def has_company(conn: psycopg.Connection, ticker: str) -> bool:
    """Whether Ingestion has stored a Company under `ticker`."""
    row = conn.execute("SELECT 1 FROM companies WHERE ticker = %s", (ticker,)).fetchone()
    return row is not None


def find_facts(
    conn: psycopg.Connection, metric: FinancialMetric, ticker: str
) -> list[FinancialFact]:
    """The Company's Financial Facts for `metric`, oldest Fiscal Year first."""
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT c.ticker, f.metric, f.fiscal_year, f.period_end, f.value, f.unit,
                   f.form, f.filed_on
            FROM financial_facts f JOIN companies c USING (cik)
            WHERE f.metric = %s AND c.ticker = %s
            ORDER BY f.fiscal_year
            """,
            (metric, ticker),
        ).fetchall()
    return [
        FinancialFact(
            ticker=row["ticker"],
            metric=row["metric"],
            fiscal_year=row["fiscal_year"],
            period_end=row["period_end"],
            value=row["value"],
            unit=row["unit"],
            filing=Filing(form=row["form"], filed_on=row["filed_on"]),
        )
        for row in rows
    ]


@dataclass(frozen=True)
class DailyPrice:
    """One Trading Day's prices as price Ingestion stores them."""

    trading_day: date
    share_price: Decimal
    adjusted_close: Decimal
    # Both None in rows stored before these were kept. The volume is in shares as traded.
    adjusted_open: Decimal | None = None
    volume: int | None = None
    # How many shares one became on this day; None when the source names no split.
    split_factor: Decimal | None = None


# In the order of DailyPrice's fields.
_PRICE_COLUMNS = "trading_day, share_price, adjusted_close, adjusted_open, volume, split_factor"


def find_company(conn: psycopg.Connection, ticker: str) -> Company | None:
    """The stored Company under `ticker`, or None when Ingestion never stored it."""
    row = conn.execute(
        "SELECT cik, ticker, name FROM companies WHERE ticker = %s", (ticker,)
    ).fetchone()
    return None if row is None else Company(cik=row[0], ticker=row[1], name=row[2])


def stored_companies(conn: psycopg.Connection) -> list[Company]:
    """Every Company Ingestion has stored, by ticker."""
    rows = conn.execute("SELECT cik, ticker, name FROM companies ORDER BY ticker").fetchall()
    return [Company(cik=cik, ticker=ticker, name=name) for cik, ticker, name in rows]


@dataclass(frozen=True)
class StoredHistory:
    """How far one Company's stored prices reach."""

    ticker: str
    newest: date | None
    # Whether that newest Trading Day has both its open and its volume.
    has_open_and_volume: bool


def newest_trading_days(conn: psycopg.Connection) -> list[StoredHistory]:
    """How far every stored Company's prices reach, in the order to ask for newer ones.

    Those without any open or volume come first, as they have no prices or were stored before
    these were kept; before the oldest prices, since a delisted Company's stay the oldest for
    good. Then the oldest prices first. Of those up to the same day, the ones whose newest day
    lacks the open or volume come last: they are asked for on every run, and must not take the
    others' turn."""
    rows = conn.execute(
        f"""
        SELECT ticker, newest.trading_day,
               newest.adjusted_open IS NOT NULL AND newest.volume IS NOT NULL AS complete
        FROM companies LEFT JOIN LATERAL (
            SELECT trading_day, adjusted_open, volume FROM share_prices
            WHERE share_prices.cik = companies.cik AND {IS_TRADING_DAY}
            ORDER BY trading_day DESC LIMIT 1
        ) AS newest ON true
        ORDER BY EXISTS (
                     SELECT FROM share_prices
                     WHERE share_prices.cik = companies.cik
                       AND (adjusted_open IS NOT NULL OR volume IS NOT NULL)
                 ),
                 newest.trading_day NULLS FIRST,
                 complete DESC,
                 ticker
        """,
        {"holidays": HOLIDAY_LIST},
    ).fetchall()
    return [StoredHistory(*row) for row in rows]


def price_days(conn: psycopg.Connection, cik: int) -> list[date]:
    """The Trading Days whose prices the Company must not lose, oldest first: without those since
    `LISTED_FROM` on which nothing was traded and the close stayed the same. The source sends such
    a row for a halted share or a closed market, and may take it back; Ingestion warns when one of
    these days is missing. It does not for older days, so they must stay."""
    rows = conn.execute(
        f"""
        SELECT trading_day FROM (
            SELECT trading_day,
                   trading_day >= %(listed_from)s AND volume = 0
                       AND share_price = lag(share_price) OVER (ORDER BY trading_day) AS idle
            FROM share_prices WHERE cik = %(cik)s AND {IS_TRADING_DAY}
        ) days
        WHERE idle IS NOT TRUE ORDER BY trading_day
        """,
        {"cik": cik, "holidays": HOLIDAY_LIST, "listed_from": LISTED_FROM},
    ).fetchall()
    return [day for (day,) in rows]


def save_share_prices(conn: psycopg.Connection, cik: int, prices: list[DailyPrice]) -> None:
    """Replace one Company's prices in a single transaction: a new split or dividend restates
    every earlier Adjusted Close, so old rows are never kept beside new ones."""
    with conn.transaction():
        conn.execute("DELETE FROM share_prices WHERE cik = %s", (cik,))
        add_share_prices(conn, cik, prices)


def add_share_prices(conn: psycopg.Connection, cik: int, prices: list[DailyPrice]) -> None:
    """Store Trading Days beside the stored ones."""
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO share_prices"
            " (cik, trading_day, share_price, adjusted_close, adjusted_open, volume,"
            " split_factor)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            [
                (
                    cik,
                    p.trading_day,
                    p.share_price,
                    p.adjusted_close,
                    p.adjusted_open,
                    p.volume,
                    p.split_factor,
                )
                for p in prices
            ],
        )


def correct_volume(conn: psycopg.Connection, cik: int, price: DailyPrice) -> None:
    conn.execute(
        "UPDATE share_prices SET volume = %s WHERE cik = %s AND trading_day = %s",
        (price.volume, cik, price.trading_day),
    )


def lock_prices(conn: psycopg.Connection, cik: int) -> None:
    """Until the transaction ends, no other process changes the Company's prices: Airflow and a
    command can fetch the same Company at once."""
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended('share_prices ' || %s::text, 0))", (cik,)
    )


def newest_prices(conn: psycopg.Connection, cik: int, count: int) -> list[DailyPrice]:
    """The Company's last `count` stored Trading Days, oldest first."""
    rows = conn.execute(
        f"""
        SELECT {_PRICE_COLUMNS} FROM share_prices WHERE cik = %(cik)s AND {IS_TRADING_DAY}
        ORDER BY trading_day DESC LIMIT %(count)s
        """,
        {"cik": cik, "count": count, "holidays": HOLIDAY_LIST},
    ).fetchall()
    return [DailyPrice(*row) for row in reversed(rows)]


def prices_since(conn: psycopg.Connection, cik: int, start: date) -> list[DailyPrice]:
    """The Company's stored prices from `start` on, oldest first."""
    rows = conn.execute(
        f"""
        SELECT {_PRICE_COLUMNS} FROM share_prices
        WHERE cik = %(cik)s AND trading_day >= %(start)s AND {IS_TRADING_DAY}
        ORDER BY trading_day
        """,
        {"cik": cik, "start": start, "holidays": HOLIDAY_LIST},
    ).fetchall()
    return [DailyPrice(*row) for row in rows]


def log_price_request(
    conn: psycopg.Connection, cik: int, asked_at: datetime, *, refused: bool, size: int
) -> int:
    """Returns the id to name it by in `mark_history_replaced`."""
    row = conn.execute(
        "INSERT INTO price_requests (cik, asked_at, refused, bytes) VALUES (%s, %s, %s, %s)"
        " RETURNING id",
        (cik, asked_at, refused, size),
    ).fetchone()
    if row is None:
        raise RuntimeError("Postgres returned no id for a price request")
    return row[0]


def mark_history_replaced(conn: psycopg.Connection, request_id: int) -> None:
    conn.execute("UPDATE price_requests SET replaced_history = true WHERE id = %s", (request_id,))


def has_price_requests(conn: psycopg.Connection) -> bool:
    """Whether this version's price Ingestion has made its table yet."""
    row = conn.execute("SELECT to_regclass('price_requests') IS NOT NULL").fetchone()
    return row is not None and row[0]


def price_requests_since(conn: psycopg.Connection, moment: datetime) -> list[datetime]:
    """When each request after `moment` that was not refused was made, newest first."""
    rows = conn.execute(
        "SELECT asked_at FROM price_requests WHERE asked_at > %s AND NOT refused"
        " ORDER BY asked_at DESC",
        (moment,),
    ).fetchall()
    return [asked_at for (asked_at,) in rows]


def price_bytes_since(conn: psycopg.Connection, moment: datetime) -> int:
    row = conn.execute(
        "SELECT coalesce(sum(bytes), 0)::bigint FROM price_requests WHERE asked_at > %s", (moment,)
    ).fetchone()
    return 0 if row is None else row[0]


def first_price_request(conn: psycopg.Connection) -> datetime | None:
    row = conn.execute("SELECT min(asked_at) FROM price_requests").fetchone()
    return None if row is None else row[0]


@dataclass(frozen=True)
class WholeHistory:
    """What is known of when a Company's whole price history was last stored."""

    # None for one stored before requests were logged.
    stored_at: datetime | None
    first_request_at: datetime | None


def whole_history(conn: psycopg.Connection, cik: int) -> WholeHistory:
    row = conn.execute(
        "SELECT max(asked_at) FILTER (WHERE replaced_history), min(asked_at)"
        " FROM price_requests WHERE cik = %s AND NOT refused",
        (cik,),
    ).fetchone()
    return WholeHistory(None, None) if row is None else WholeHistory(*row)


def last_price_on_or_before(
    conn: psycopg.Connection, ticker: str, day: date | None
) -> DailyPrice | None:
    """The Company's prices on the last Trading Day on or before `day` (the latest stored
    Trading Day when `day` is None), or None when no Trading Day is stored there."""
    row = conn.execute(
        f"""
        SELECT s.trading_day, s.share_price, s.adjusted_close
        FROM share_prices s JOIN companies c USING (cik)
        WHERE c.ticker = %(ticker)s AND {IS_TRADING_DAY}
          AND (%(day)s::date IS NULL OR s.trading_day <= %(day)s::date)
        ORDER BY s.trading_day DESC
        LIMIT 1
        """,
        {"ticker": ticker, "day": day, "holidays": HOLIDAY_LIST},
    ).fetchone()
    return None if row is None else DailyPrice(*row)


def stored_trading_days(conn: psycopg.Connection, ticker: str) -> tuple[date, date] | None:
    """The first and last Trading Day the Company has prices for, or None when it has none."""
    row = conn.execute(
        f"""
        SELECT min(s.trading_day), max(s.trading_day)
        FROM share_prices s JOIN companies c USING (cik)
        WHERE c.ticker = %(ticker)s AND {IS_TRADING_DAY}
        """,
        {"ticker": ticker, "holidays": HOLIDAY_LIST},
    ).fetchone()
    return None if row is None or row[0] is None else (row[0], row[1])
