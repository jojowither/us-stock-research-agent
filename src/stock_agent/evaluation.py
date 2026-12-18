"""`stock-eval`: run the golden dataset through the real agent and gate on its Financial Facts,
Filing Sections and prices.

The agent answers with the instructions in this checkout, never Langfuse's production prompt
(ADR 0005), from a database holding the SEC data snapshot and synthetic Share Prices
(ADR 0006), so a result depends only on the commit under evaluation.
"""

import argparse
import contextlib
import gzip
import hashlib
import io
import sys
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import psycopg
import yaml
from langfuse import Evaluation
from langfuse.api import DatasetItem
from opentelemetry.sdk.trace.export import SpanExporter
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from pydantic import BaseModel, Field, SecretStr, TypeAdapter, ValidationError
from pydantic_ai.embeddings import EmbeddingModel
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.models import Model

from stock_agent import answering, db, ingestion, price_ingestion
from stock_agent.agent import cited_passages
from stock_agent.calibration import CalibrationAnswer, write_calibration_set
from stock_agent.error_text import first_line
from stock_agent.experiment import (
    LANGFUSE_FAILURES,
    DatasetEntry,
    EvalLangfuse,
)
from stock_agent.facts import FinancialFact, FinancialMetric, Ticker, describe_value
from stock_agent.filing_text import Passage
from stock_agent.judge import Verdict, judge_answer, load_judge_instructions
from stock_agent.prices import PriceChange, SharePrice
from stock_agent.prompt import Instructions, repository_instructions
from stock_agent.revision import git_commit
from stock_agent.settings import (
    IngestSettings,
    ModelSettings,
    PriceIngestSettings,
    Settings,
    explain,
)

# Relative to the working directory: the evaluation runs from a checkout's root.
DEFAULT_EVALS_DIR = Path("evals")
DATASET_FILE = "dataset.yaml"
# The judge's instructions, reviewed in git like the agent's (ADR 0005).
JUDGE_FILE = "judge.txt"
SNAPSHOT_DIR = "snapshot"
# Tiingo's licence forbids sharing real prices (ADR 0006), so the evaluation's are made up.
SYNTHETIC_PRICES_DIR = "synthetic_prices"
# Price Ingestion requires a token; the synthetic prices transport sends no request anywhere.
SYNTHETIC_PRICES_TOKEN = "stock-eval synthetic prices (sends no requests)"
# Ingestion requires a User-Agent; the snapshot transport never sends a request anywhere.
SNAPSHOT_USER_AGENT = "stock-eval snapshot ingestion (sends no requests)"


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
        return describe_value(
            self.ticker, self.metric, self.fiscal_year, self.period_end, self.value
        )


class ExpectedSection(BaseModel):
    """A Filing Section a correct answer must cite a Passage of."""

    ticker: Ticker
    section: str

    def describe(self) -> str:
        return f"{self.ticker} Item {self.section}"


class ExpectedSharePrice(BaseModel):
    """The values a correct answer's Share Price must have."""

    ticker: Ticker
    trading_day: date
    share_price: Decimal

    def matches(self, price: SharePrice) -> bool:
        return (price.ticker, price.trading_day, price.share_price) == (
            self.ticker,
            self.trading_day,
            self.share_price,
        )

    def describe(self) -> str:
        return SharePrice(**self.model_dump(), currency="USD").describe()


class ExpectedPriceChange(BaseModel):
    """The values a correct answer's Price Change must have."""

    ticker: Ticker
    start_trading_day: date
    end_trading_day: date
    price_change_percent: Decimal

    def matches(self, change: PriceChange) -> bool:
        return (
            change.ticker,
            change.start_trading_day,
            change.end_trading_day,
            change.price_change_percent,
        ) == (self.ticker, self.start_trading_day, self.end_trading_day, self.price_change_percent)

    def describe(self) -> str:
        return (
            f"{self.ticker} Price Change from {self.start_trading_day} to "
            f"{self.end_trading_day}: {self.price_change_percent:+.2f}%"
        )


class GoldenQuestion(BaseModel):
    """One question of the golden dataset. No expected facts means the answer must have none;
    no expected sections means it must cite no Passage; no expected Share Prices or Price
    Changes means it must have neither."""

    id: str
    question: str
    expected_facts: list[ExpectedFact]
    expected_sections: list[ExpectedSection] = Field(default_factory=list)
    expected_share_prices: list[ExpectedSharePrice] = Field(default_factory=list)
    expected_price_changes: list[ExpectedPriceChange] = Field(default_factory=list)


GOLDEN_DATASET = TypeAdapter(list[GoldenQuestion])


@dataclass(frozen=True)
class Result:
    """How the agent answered one golden question."""

    question: GoldenQuestion
    text: str
    facts: list[FinancialFact]
    # Why there is no answer to check, e.g. a model error; counts as a failure.
    error: str | None = None
    # The judge's verdict on the text; None when the judge did not give one. Never gates.
    verdict: Verdict | None = None
    # Why the judge gave no verdict on an answer, e.g. its own model error.
    judge_error: str | None = None
    cited: list[Passage] = field(default_factory=list)
    share_prices: list[SharePrice] = field(default_factory=list)
    price_changes: list[PriceChange] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.facts_passed and self.sections_passed and self.prices_passed

    @property
    def prices_passed(self) -> bool:
        """The answer has every expected Share Price and Price Change, or none when none is
        expected."""
        if self.error is not None:
            return False
        expected_prices = self.question.expected_share_prices
        expected_changes = self.question.expected_price_changes
        if not expected_prices and not expected_changes:
            return not self.share_prices and not self.price_changes
        return all(
            any(expected.matches(price) for price in self.share_prices)
            for expected in expected_prices
        ) and all(
            any(expected.matches(change) for change in self.price_changes)
            for expected in expected_changes
        )

    def prices_explanation(self) -> str:
        if self.error is not None:
            return self.error
        if self.prices_passed:
            return "every expected price is in the answer"
        return f"expected {self.expected_prices()}; answered {self.answered_prices()}"

    def expected_prices(self) -> str:
        expected = [p.describe() for p in self.question.expected_share_prices] + [
            c.describe() for c in self.question.expected_price_changes
        ]
        return "; ".join(expected) or "none"

    def answered_prices(self) -> str:
        answered = [p.describe() for p in self.share_prices] + [
            f"{c.ticker} Price Change from {c.start_trading_day} to {c.end_trading_day}: "
            f"{c.price_change_percent:+.2f}%"
            for c in self.price_changes
        ]
        return "; ".join(answered) or "none"

    @property
    def facts_passed(self) -> bool:
        if self.error is not None:
            return False
        if not self.question.expected_facts:
            return not self.facts
        return all(
            any(expected.matches(fact) for fact in self.facts)
            for expected in self.question.expected_facts
        )

    @property
    def sections_passed(self) -> bool:
        """The answer cites exactly the expected Filing Sections: each of them, and no other,
        so citing nothing or another Company's 10-K fails."""
        if self.error is not None:
            return False
        return self._cited_sections() == self._expected_sections()

    def explanation(self) -> str:
        if self.error is not None:
            return self.error
        if self.facts_passed:
            return "every expected Financial Fact is in the answer"
        return f"expected {self.expected()}; answered {self.answered()}"

    def sections_explanation(self) -> str:
        if self.error is not None:
            return self.error
        if self.sections_passed:
            return "the answer cites exactly the expected Filing Sections"
        return f"expected {self.expected_sections()}; cited {self.cited_sections()}"

    def expected_sections(self) -> str:
        return ", ".join(sorted(self._expected_sections())) or "none"

    def cited_sections(self) -> str:
        return ", ".join(sorted(self._cited_sections())) or "none"

    def _expected_sections(self) -> set[str]:
        return {section.describe() for section in self.question.expected_sections}

    def _cited_sections(self) -> set[str]:
        return {f"{passage.ticker} Item {passage.section}" for passage in self.cited}

    def expected(self) -> str:
        expected = [fact.describe() for fact in self.question.expected_facts]
        return "; ".join(expected) or "no Financial Facts"

    def answered(self) -> str:
        return "; ".join(fact.describe() for fact in self.facts) or "no Financial Facts"


def main(
    argv: list[str] | None = None,
    *,
    evals_dir: Path = DEFAULT_EVALS_DIR,
    langfuse_transport: httpx.BaseTransport | None = None,
    span_exporter: SpanExporter | None = None,
    embedding_model: EmbeddingModel | None = None,
) -> int:
    """Run the golden dataset. Tests replace Langfuse's REST API with `langfuse_transport`,
    its trace endpoint with `span_exporter`, and the embedding model with `embedding_model`."""
    parser = argparse.ArgumentParser(
        prog="stock-eval",
        description="Run the golden dataset through the agent and check its Financial Facts.",
    )
    parser.add_argument(
        "--save-answers",
        type=Path,
        metavar="FILE",
        help="also write every answer to FILE, unlabelled, in the judge calibration set's format",
    )
    args = parser.parse_args(argv)
    # Checked before any model request: a run is paid for before its answers are written.
    if args.save_answers is not None and not args.save_answers.parent.is_dir():
        print(
            f"stock-eval: --save-answers: the folder {args.save_answers.parent} does not exist",
            file=sys.stderr,
        )
        return 2

    try:
        settings = Settings()
    except ValidationError as error:
        for problem in error.errors():
            print(f"stock-eval: {explain(problem)}", file=sys.stderr)
        return 2
    langfuse = settings.langfuse
    if langfuse is None:
        for key in settings.missing_langfuse_keys:
            print(
                f"stock-eval: {key} is not set; every evaluation run is recorded in Langfuse",
                file=sys.stderr,
            )
        return 2
    try:
        model = answering.build_model(settings)
        dataset = load_dataset(evals_dir / DATASET_FILE)
        judge_instructions = load_judge_instructions(evals_dir / JUDGE_FILE)
    except ValueError as error:
        print(f"stock-eval: {error}", file=sys.stderr)
        return 2
    # Sync first: a Langfuse failure then stops the run before the snapshot's Passages
    # cost any embedding requests.
    recording = EvalLangfuse(langfuse, span_exporter, langfuse_transport)
    try:
        items = recording.sync_dataset([_dataset_entry(question) for question in dataset])
    except LANGFUSE_FAILURES as error:
        print(
            f"stock-eval: cannot sync the golden dataset to Langfuse ({first_line(error)})",
            file=sys.stderr,
        )
        return 2

    database_url = eval_database_url(settings.database_url)
    snapshot = evals_dir / SNAPSHOT_DIR
    if (problem := ingest_snapshot(database_url, snapshot, settings, embedding_model)) is not None:
        print(f"stock-eval: {problem}", file=sys.stderr)
        return 2
    if (
        problem := ingest_synthetic_prices(database_url, evals_dir / SYNTHETIC_PRICES_DIR)
    ) is not None:
        print(f"stock-eval: {problem}", file=sys.stderr)
        return 2

    instructions = Instructions(repository_instructions(), version=None)
    results, experiment_url = _run_experiment(
        recording, items, dataset, instructions, judge_instructions, model, settings, database_url
    )
    print(report(results, experiment_url))
    if args.save_answers is not None:
        try:
            save_answers(results, args.save_answers)
        except OSError as error:
            print(
                f"stock-eval: cannot write the answers to {args.save_answers} ({error.strerror})",
                file=sys.stderr,
            )
            return 2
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
    """The evaluation's own database next to DATABASE_URL's, so ingesting the snapshot never
    touches data a developer ingested, and data they ingested never changes a result."""
    name = conninfo_to_dict(database_url).get("dbname") or "postgres"
    return make_conninfo(database_url, dbname=f"{name}_eval")


def ingest_snapshot(
    database_url: str,
    snapshot: Path,
    model_settings: ModelSettings,
    embedding_model: EmbeddingModel | None = None,
) -> str | None:
    """Empty the evaluation database and ingest every Company in the snapshot into it,
    embedding its Passages with the evaluation's model credentials. Returns why that failed,
    or None."""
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
            settings=IngestSettings(
                database_url=database_url,
                sec_user_agent=SNAPSHOT_USER_AGENT,
                **{name: getattr(model_settings, name) for name in ModelSettings.model_fields},
            ),
            embedding_model=embedding_model,
        )
    if exit_code != 0:
        return f"ingesting the SEC data snapshot failed ({_first_problem(output.getvalue())})"
    return None


def _first_problem(ingestion_output: str, prefix: str = "stock-ingest: ") -> str:
    """The first problem Ingestion reported, without its program name; its other lines say
    which Companies it ingested."""
    problems = [line for line in ingestion_output.splitlines() if line.startswith(prefix)]
    return problems[0].removeprefix(prefix) if problems else first_line(ingestion_output)


def ingest_synthetic_prices(database_url: str, prices: Path) -> str | None:
    """Ingest the synthetic Share Prices of each Company with a file in `prices`, through
    stock-ingest-prices, after the snapshot. Returns why that failed, or None."""
    tickers = sorted(file.stem.replace("-", ".") for file in prices.glob("*.json"))
    if not tickers:
        return None
    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        exit_code = price_ingestion.main(
            tickers,
            transport=_synthetic_prices_transport(prices),
            settings=PriceIngestSettings(
                database_url=database_url, tiingo_api_key=SecretStr(SYNTHETIC_PRICES_TOKEN)
            ),
        )
    if exit_code != 0:
        problem = _first_problem(output.getvalue(), "stock-ingest-prices: ")
        return f"ingesting the synthetic Share Prices failed ({problem})"
    return None


def _synthetic_prices_transport(prices: Path) -> httpx.MockTransport:
    """Answer price Ingestion's Tiingo requests from the synthetic prices files, by ticker."""

    def respond(request: httpx.Request) -> httpx.Response:
        ticker = request.url.path.removeprefix("/tiingo/daily/").removesuffix("/prices")
        file = prices / f"{ticker}.json"
        if not file.is_file():
            return httpx.Response(404)
        return httpx.Response(200, content=file.read_bytes())

    return httpx.MockTransport(respond)


def _create_empty_database(database_url: str) -> None:
    name = str(conninfo_to_dict(database_url)["dbname"])
    with db.connect(make_conninfo(database_url, dbname="postgres")) as admin:
        admin.autocommit = True
        exists = admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if exists is None:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    with db.connect(database_url) as conn:
        conn.execute("DROP TABLE IF EXISTS share_prices, passages, financial_facts, companies")


def _snapshot_tickers(snapshot: Path) -> list[str]:
    """The Companies in the snapshot's tickers file that have their companyfacts saved."""
    try:
        companies = TypeAdapter(dict[str, ingestion.SecCompany]).validate_json(
            snapshot_file(snapshot, ingestion.COMPANY_TICKERS_URL).read_bytes()
        )
    except OSError, ValidationError:
        return []
    return [
        company.ticker
        for company in companies.values()
        if snapshot_file(snapshot, ingestion.COMPANY_FACTS_URL.format(cik=company.cik_str)).exists()
    ]


def snapshot_file(snapshot: Path, url: str) -> Path:
    """Where the snapshot keeps the SEC's answer to `url`: under the URL's path, which
    tells apart files the SEC names alike (a Company's companyfacts and submissions). A
    10-K's HTML, up to 13 MB, is kept gzip-compressed, its name ending in ".gz"."""
    path = snapshot / urlsplit(url).path.lstrip("/")
    return path.with_name(f"{path.name}.gz") if path.suffix in {".htm", ".html"} else path


def read_snapshot(snapshot: Path, url: str) -> bytes | None:
    """The SEC's answer to `url` as the snapshot keeps it, or None when it has none."""
    file = snapshot_file(snapshot, url)
    if not file.is_file():
        return None
    content = file.read_bytes()
    return gzip.decompress(content) if file.suffix == ".gz" else content


def _snapshot_transport(snapshot: Path) -> httpx.MockTransport:
    """Answer Ingestion's SEC requests from the snapshot's files."""

    def respond(request: httpx.Request) -> httpx.Response:
        content = read_snapshot(snapshot, str(request.url))
        if content is None:
            return httpx.Response(404)
        return httpx.Response(200, content=content)

    return httpx.MockTransport(respond)


def _dataset_entry(question: GoldenQuestion) -> DatasetEntry:
    return DatasetEntry(
        id=question.id,
        input={"question": question.question},
        expected_output={
            "facts": [fact.model_dump(mode="json") for fact in question.expected_facts],
            "sections": [section.model_dump() for section in question.expected_sections],
            "share_prices": [
                price.model_dump(mode="json") for price in question.expected_share_prices
            ],
            "price_changes": [
                change.model_dump(mode="json") for change in question.expected_price_changes
            ],
        },
    )


def _run_experiment(
    recording: EvalLangfuse,
    items: list[DatasetItem],
    dataset: list[GoldenQuestion],
    instructions: Instructions,
    judge_instructions: str,
    model: Model,
    model_settings: ModelSettings,
    database_url: str,
) -> tuple[list[Result], str | None]:
    """Answer every question as a Langfuse experiment. Returns the results in the dataset's
    order and the experiment's link."""
    by_id = {question.id: question for question in dataset}
    results: dict[str, Result] = {}

    async def task(*, item: Any, **_: Any) -> dict[str, Any]:
        question = by_id[item.id]
        try:
            run = await answering.answer(
                question.question,
                instructions,
                model,
                model_settings,
                database_url,
                capabilities=[recording.capability],
            )
        except answering.MODEL_FAILURES as error:
            # Returned, not raised: the SDK leaves a raising task out of the experiment.
            failure = f"{_failure_kind(error)}: {answering.describe_model_failure(error)}"
            result = Result(question, "", [], failure)
        else:
            cited = cited_passages(run.all_messages(), run.output.citations)
            result = Result(
                question,
                run.output.text,
                run.output.facts,
                cited=cited,
                share_prices=run.output.share_prices,
                price_changes=run.output.price_changes,
            )
            try:
                verdict = await judge_answer(
                    question.question,
                    result.text,
                    result.facts,
                    result.cited,
                    judge_instructions,
                    model,
                    capabilities=[recording.capability],
                    share_prices=result.share_prices,
                    price_changes=result.price_changes,
                )
            except answering.MODEL_FAILURES as error:
                # Not retried, as for the agent: the judge never gates, so the run goes on.
                judge_error = f"judge error: {answering.describe_model_failure(error)}"
                result = replace(result, judge_error=judge_error)
            else:
                result = replace(result, verdict=verdict)
        results[question.id] = result
        return {
            "question_id": question.id,
            "text": result.text,
            "facts": [fact.model_dump(mode="json") for fact in result.facts],
            "citations": [passage.id for passage in result.cited],
            "share_prices": [price.model_dump(mode="json") for price in result.share_prices],
            "price_changes": [change.model_dump(mode="json") for change in result.price_changes],
            "error": result.error,
        }

    def facts_correct(*, output: dict[str, Any], **_: Any) -> Evaluation:
        result = results[output["question_id"]]
        return Evaluation(
            name="facts_correct",
            value=1.0 if result.facts_passed else 0.0,
            comment=result.explanation(),
        )

    def sections_correct(*, output: dict[str, Any], **_: Any) -> Evaluation:
        result = results[output["question_id"]]
        return Evaluation(
            name="sections_correct",
            value=1.0 if result.sections_passed else 0.0,
            comment=result.sections_explanation(),
        )

    def prices_correct(*, output: dict[str, Any], **_: Any) -> Evaluation:
        result = results[output["question_id"]]
        return Evaluation(
            name="prices_correct",
            value=1.0 if result.prices_passed else 0.0,
            comment=result.prices_explanation(),
        )

    def judge_pass(*, output: dict[str, Any], **_: Any) -> list[Evaluation]:
        verdict = results[output["question_id"]].verdict
        if verdict is None:
            return []
        return [
            Evaluation(
                name="judge_pass", value=1.0 if verdict.passed else 0.0, comment=verdict.reason
            )
        ]

    def facts_pass_rate(**_: Any) -> Evaluation:
        # Over the whole dataset: a question the SDK dropped still counts against the run.
        passed = sum(result.facts_passed for result in results.values())
        return Evaluation(
            name="facts_pass_rate",
            value=passed / len(dataset),
            comment=f"{passed}/{len(dataset)} questions passed",
        )

    def sections_pass_rate(**_: Any) -> Evaluation:
        passed = sum(result.sections_passed for result in results.values())
        return Evaluation(
            name="sections_pass_rate",
            value=passed / len(dataset),
            comment=f"{passed}/{len(dataset)} questions passed",
        )

    def prices_pass_rate(**_: Any) -> Evaluation:
        passed = sum(result.prices_passed for result in results.values())
        return Evaluation(
            name="prices_pass_rate",
            value=passed / len(dataset),
            comment=f"{passed}/{len(dataset)} questions passed",
        )

    def judge_pass_rate(**_: Any) -> list[Evaluation]:
        # Over the answers the judge gave a verdict on: it never judges a missing answer.
        verdicts = [result.verdict for result in results.values() if result.verdict is not None]
        if not verdicts:
            return []
        passed = sum(verdict.passed for verdict in verdicts)
        return [
            Evaluation(
                name="judge_pass_rate",
                value=passed / len(verdicts),
                comment=f"{passed}/{len(verdicts)} judged answers passed",
            )
        ]

    experiment = recording.run_experiment(
        items,
        task,
        evaluators=[facts_correct, sections_correct, prices_correct, judge_pass],
        run_evaluators=[facts_pass_rate, sections_pass_rate, prices_pass_rate, judge_pass_rate],
        metadata={
            "git_commit": git_commit(),
            "instructions_sha256": _sha256(instructions.text),
            "judge_instructions_sha256": _sha256(judge_instructions),
        },
    )
    ordered = [
        results.get(question.id)
        or Result(question, "", [], "no result: the run raised an error the log above shows")
        for question in dataset
    ]
    return ordered, experiment.experiment_url


def _failure_kind(error: answering.ModelFailure) -> str:
    """'agent error' when the model answered but never passed the agent's checks, which only
    a change to the agent or its instructions fixes; 'model error' when running again may."""
    return "agent error" if isinstance(error, UnexpectedModelBehavior) else "model error"


def save_answers(results: list[Result], path: Path) -> None:
    """Write each answer the agent gave to `path` as an unlabelled calibration entry."""
    entries = [
        CalibrationAnswer(
            id=result.question.id,
            question=result.question.question,
            answer=result.text,
            facts=result.facts,
            cited_passages=result.cited,
            share_prices=result.share_prices,
            price_changes=result.price_changes,
            label=None,
        )
        for result in results
        if result.error is None
    ]
    write_calibration_set(entries, path)


def report(results: list[Result], experiment_url: str | None) -> str:
    lines = []
    for result in results:
        if result.passed:
            lines.append(f"PASS {result.question.id}")
        else:
            lines.append(f"FAIL {result.question.id}: {result.question.question}")
            if result.error is not None:
                lines.append(f"  {result.error}")
            if result.error is None and not result.facts_passed:
                lines.append(f"  expected: {result.expected()}")
                lines.append(f"  answered: {result.answered()}")
            if result.error is None and not result.sections_passed:
                lines.append(f"  expected sections: {result.expected_sections()}")
                lines.append(f"  cited sections: {result.cited_sections()}")
            if result.error is None and not result.prices_passed:
                lines.append(f"  expected prices: {result.expected_prices()}")
                lines.append(f"  answered prices: {result.answered_prices()}")
        if result.verdict is not None:
            outcome = "pass" if result.verdict.passed else "fail"
            lines.append(f"  judge: {outcome} ({result.verdict.reason})")
        elif result.judge_error is not None:
            lines.append(f"  {result.judge_error}")
    passed = sum(result.facts_passed for result in results)
    lines.append(f"Facts pass rate: {passed}/{len(results)}")
    passed = sum(result.sections_passed for result in results)
    lines.append(f"Filing Sections pass rate: {passed}/{len(results)}")
    passed = sum(result.prices_passed for result in results)
    lines.append(f"Prices pass rate: {passed}/{len(results)}")
    lines.append(_judge_pass_rate(results))
    lines.append(f"Langfuse experiment: {experiment_url or 'link unavailable'}")
    return "\n".join(lines)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _judge_pass_rate(results: list[Result]) -> str:
    verdicts = [result.verdict for result in results if result.verdict is not None]
    line = f"Judge pass rate: {sum(verdict.passed for verdict in verdicts)}/{len(verdicts)}"
    if (unjudged := len(results) - len(verdicts)) > 0:
        line += f" ({unjudged} answer{'s' if unjudged > 1 else ''} not judged)"
    return line
