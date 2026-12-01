from dataclasses import dataclass
from importlib.resources import files

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from stock_agent.facts import Filing, FinancialFact, FinancialMetric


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
    first_line = str(error).splitlines()[0]
    return first_line.rsplit(" failed: ", 1)[-1].removeprefix("FATAL:").strip()


def apply_schema(conn: psycopg.Connection) -> None:
    # Bytes, because psycopg only accepts literal strings as SQL text, to block injection.
    conn.execute(files("stock_agent").joinpath("schema.sql").read_bytes())
    conn.commit()


def save_company(conn: psycopg.Connection, company: Company, facts: list[ReportedFact]) -> None:
    """Store one Company's Financial Facts in a single transaction."""
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO companies (cik, ticker, name) VALUES (%s, %s, %s)
            ON CONFLICT (cik) DO UPDATE SET ticker = EXCLUDED.ticker, name = EXCLUDED.name
            """,
            (company.cik, company.ticker, company.name),
        )
        with conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO financial_facts (
                    cik, metric, fiscal_year, period_end, value, unit, form, filed_on,
                    accession_number
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (cik, metric, fiscal_year) DO UPDATE SET
                    period_end = EXCLUDED.period_end,
                    value = EXCLUDED.value,
                    unit = EXCLUDED.unit,
                    form = EXCLUDED.form,
                    filed_on = EXCLUDED.filed_on,
                    accession_number = EXCLUDED.accession_number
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


def find_facts(conn: psycopg.Connection, metric: FinancialMetric) -> list[FinancialFact]:
    """Every stored Company's Financial Facts for `metric`."""
    with conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            """
            SELECT c.ticker, f.metric, f.fiscal_year, f.period_end, f.value, f.unit,
                   f.form, f.filed_on
            FROM financial_facts f JOIN companies c USING (cik)
            WHERE f.metric = %(metric)s
            ORDER BY c.ticker, f.fiscal_year
            """,
            {"metric": metric},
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
