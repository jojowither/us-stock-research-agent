"""`stock-eval`: run the golden dataset through the real agent and gate on its Financial Facts.

The agent answers with the instructions in this checkout, never Langfuse's production prompt
(ADR 0005), from a database loaded with the SEC data snapshot, so a result depends only on
the commit under evaluation.
"""

import argparse
import asyncio
import contextlib
import io
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx
import psycopg
import yaml
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from pydantic import BaseModel, TypeAdapter, ValidationError
from pydantic_ai.models import Model

from stock_agent import answering, db, ingestion
from stock_agent.error_text import first_line
from stock_agent.facts import FinancialFact, FinancialMetric, Ticker
from stock_agent.prompt import Instructions, repository_instructions
from stock_agent.settings import IngestSettings, Settings, explain

# Relative to the working directory: the evaluation runs from a checkout's root.
DEFAULT_EVALS_DIR = Path("evals")
DATASET_FILE = "dataset.yaml"
SNAPSHOT_DIR = "snapshot"
# Ingestion requires a User-Agent; the snapshot transport never sends a request anywhere.
SNAPSHOT_USER_AGENT = "stock-eval snapshot loader (sends no requests)"


class ExpectedFact(BaseModel):
    """The values a correct answer's Financial Fact must have."""

    ticker: Ticker
    metric: FinancialMetric
    fiscal_year: int
    period_end: date
    value: int

    def matches(self, fact: FinancialFact) -> bool:
        return (
            fact.ticker == self.ticker
            and fact.metric == self.metric
            and fact.fiscal_year == self.fiscal_year
            and fact.period_end == self.period_end
            and fact.value == self.value
        )

    def describe(self) -> str:
        return _describe(self.ticker, self.metric, self.fiscal_year, self.period_end, self.value)


class GoldenQuestion(BaseModel):
    """One question of the golden dataset; no expected facts means the answer must have none."""

    id: str
    question: str
    expected_facts: list[ExpectedFact]


GOLDEN_DATASET = TypeAdapter(list[GoldenQuestion])


@dataclass(frozen=True)
class Result:
    question: GoldenQuestion
    facts: list[FinancialFact]
    model_error: str | None = None

    @property
    def passed(self) -> bool:
        if self.model_error is not None:
            return False
        if not self.question.expected_facts:
            return not self.facts
        return all(
            any(expected.matches(fact) for fact in self.facts)
            for expected in self.question.expected_facts
        )


def main(argv: list[str] | None = None, *, evals_dir: Path = DEFAULT_EVALS_DIR) -> int:
    parser = argparse.ArgumentParser(
        prog="stock-eval",
        description="Run the golden dataset through the agent and check its Financial Facts.",
    )
    parser.parse_args(argv)

    try:
        settings = Settings()
    except ValidationError as error:
        for problem in error.errors():
            print(f"stock-eval: {explain(problem)}", file=sys.stderr)
        return 2
    try:
        model = answering.build_model(settings)
        dataset = load_dataset(evals_dir / DATASET_FILE)
    except ValueError as error:
        print(f"stock-eval: {error}", file=sys.stderr)
        return 2
    database_url = eval_database_url(settings.database_url)
    if (problem := load_snapshot(database_url, evals_dir / SNAPSHOT_DIR)) is not None:
        print(f"stock-eval: {problem}", file=sys.stderr)
        return 2

    instructions = Instructions(repository_instructions(), version=None)
    results = asyncio.run(_run_all(dataset, instructions, model, database_url))
    print(report(results))
    return 0 if all(result.passed for result in results) else 1


def load_dataset(path: Path) -> list[GoldenQuestion]:
    """The golden dataset at `path`. Raises ValueError saying what is wrong with it."""
    try:
        raw = yaml.safe_load(path.read_text())
    except OSError as error:
        raise ValueError(
            f"cannot read the golden dataset {path} ({error.strerror}); "
            "run stock-eval from the repository root"
        ) from error
    except yaml.YAMLError as error:
        raise ValueError(
            f"the golden dataset {path} is not valid YAML ({first_line(error)})"
        ) from error
    try:
        return GOLDEN_DATASET.validate_python(raw)
    except ValidationError as error:
        raise ValueError(f"the golden dataset {path} is malformed ({first_line(error)})") from error


def eval_database_url(database_url: str) -> str:
    """The evaluation's own database next to DATABASE_URL's, so loading the snapshot never
    touches data a developer ingested, and data they ingested never changes a result."""
    name = conninfo_to_dict(database_url).get("dbname") or "postgres"
    return make_conninfo(database_url, dbname=f"{name}_eval")


def load_snapshot(database_url: str, snapshot: Path) -> str | None:
    """Empty the evaluation database and ingest every Company in the snapshot into it.
    Returns why that failed, or None."""
    try:
        _create_empty_database(database_url)
    except db.DatabaseUnreachable as error:
        return str(error)
    except psycopg.Error as error:
        return f"cannot prepare the evaluation database ({first_line(error)})"

    tickers = _snapshot_tickers(snapshot)
    if not tickers:
        return f"the SEC data snapshot {snapshot} holds no Company"
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        exit_code = ingestion.main(
            tickers,
            transport=_snapshot_transport(snapshot),
            request_gap=0,
            settings=IngestSettings(database_url=database_url, sec_user_agent=SNAPSHOT_USER_AGENT),
        )
    if exit_code != 0:
        return f"loading the SEC data snapshot failed:\n{output.getvalue().rstrip()}"
    return None


def _create_empty_database(database_url: str) -> None:
    name = str(conninfo_to_dict(database_url)["dbname"])
    with db.connect(make_conninfo(database_url, dbname="postgres")) as admin:
        admin.autocommit = True
        exists = admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if exists is None:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    with db.connect(database_url) as conn:
        conn.execute("DROP TABLE IF EXISTS financial_facts, companies")


def _snapshot_tickers(snapshot: Path) -> list[str]:
    """The Companies in the snapshot's tickers file that have their companyfacts saved."""
    try:
        companies = TypeAdapter(dict[str, ingestion.SecCompany]).validate_json(
            (snapshot / "company_tickers.json").read_bytes()
        )
    except OSError, ValidationError:
        return []
    return [
        company.ticker
        for company in companies.values()
        if (snapshot / _facts_file(company.cik_str)).exists()
    ]


def _facts_file(cik: int) -> str:
    return Path(ingestion.COMPANY_FACTS_URL.format(cik=cik)).name


def _snapshot_transport(snapshot: Path) -> httpx.MockTransport:
    """Answer Ingestion's SEC requests from the snapshot's files, named as in the SEC's URLs."""

    def respond(request: httpx.Request) -> httpx.Response:
        file = snapshot / Path(request.url.path).name
        if not file.is_file():
            return httpx.Response(404)
        return httpx.Response(200, content=file.read_bytes())

    return httpx.MockTransport(respond)


async def _run_all(
    dataset: list[GoldenQuestion], instructions: Instructions, model: Model, database_url: str
) -> list[Result]:
    results = []
    for question in dataset:
        try:
            run = await answering.answer(question.question, instructions, model, database_url)
        except answering.MODEL_FAILURES as error:
            results.append(Result(question, [], answering.describe_model_failure(error)))
        else:
            results.append(Result(question, run.output.facts))
    return results


def report(results: list[Result]) -> str:
    lines = []
    for result in results:
        if result.passed:
            lines.append(f"PASS {result.question.id}")
            continue
        lines.append(f"FAIL {result.question.id}: {result.question.question}")
        if result.model_error is not None:
            lines.append(f"  model error: {result.model_error}")
            continue
        expected = [fact.describe() for fact in result.question.expected_facts]
        answered = [_describe_fact(fact) for fact in result.facts]
        lines.append(f"  expected: {'; '.join(expected) or 'no Financial Facts'}")
        lines.append(f"  answered: {'; '.join(answered) or 'no Financial Facts'}")
    passed = sum(result.passed for result in results)
    lines.append(f"Facts pass rate: {passed}/{len(results)}")
    return "\n".join(lines)


def _describe_fact(fact: FinancialFact) -> str:
    return _describe(fact.ticker, fact.metric, fact.fiscal_year, fact.period_end, fact.value)


def _describe(ticker: str, metric: str, fiscal_year: int, period_end: date, value: int) -> str:
    return f"{ticker} {metric} FY{fiscal_year} (period ended {period_end}): {value:,}"
