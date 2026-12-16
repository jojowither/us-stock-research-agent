import argparse
import asyncio
import sys

import psycopg
from opentelemetry.sdk.trace.export import SpanExporter
from pydantic import ValidationError

from stock_agent import answering, db
from stock_agent.agent import Answer
from stock_agent.answering import build_model
from stock_agent.error_text import first_line
from stock_agent.filing_text import SECTION_TITLES
from stock_agent.prompt import FetchPrompt, instructions_for_run
from stock_agent.settings import Settings, explain
from stock_agent.tracing import Tracing


def render(answer: Answer) -> str:
    if not answer.facts and not answer.citations:
        return answer.text
    lines = [answer.text, "", "Sources:"]
    for fact in answer.facts:
        lines.append(
            f"- {fact.ticker} {fact.metric} FY{fact.fiscal_year} (period ended {fact.period_end}): "
            f"{fact.value:,} {fact.unit} — {fact.filing.form} filed {fact.filing.filed_on}"
        )
    for citation in answer.citations:
        section = " ".join(
            filter(None, ["Item", citation.section, SECTION_TITLES.get(citation.section)])
        )
        lines.append(
            f"- {citation.ticker} {citation.filing.form} filed {citation.filing.filed_on}, "
            f"{section} (Passage {citation.passage_id})"
        )
    return "\n".join(lines)


def main(
    argv: list[str] | None = None,
    *,
    span_exporter: SpanExporter | None = None,
    fetch_prompt: FetchPrompt | None = None,
) -> int:
    """Answer one question. Tests replace Langfuse: `span_exporter` receives the trace and
    `fetch_prompt` serves the production prompt; both are used only when keys are set."""
    parser = argparse.ArgumentParser(
        prog="stock-agent", description="Ask about US companies' reported financials."
    )
    parser.add_argument("question")
    args = parser.parse_args(argv)

    try:
        settings = Settings()
    except ValidationError as error:
        for problem in error.errors():
            print(f"stock-agent: {explain(problem)}", file=sys.stderr)
        return 2
    if (problem := _database_problem(settings.database_url)) is not None:
        print(f"stock-agent: {problem}", file=sys.stderr)
        return 2
    try:
        model = build_model(settings)
    except ValueError as error:
        print(f"stock-agent: {error}", file=sys.stderr)
        return 2
    if (missing := settings.missing_langfuse_key) is not None:
        print(f"stock-agent: {missing} is not set, so this run is not traced", file=sys.stderr)
    langfuse = settings.langfuse
    tracing = None if langfuse is None else Tracing(langfuse, span_exporter)
    instructions = instructions_for_run(
        None if tracing is None else fetch_prompt or tracing.fetch_production_prompt
    )
    if tracing is not None and instructions.version is None:
        print(
            "stock-agent: the production prompt could not be fetched from Langfuse, "
            "so this run uses the repository's instructions",
            file=sys.stderr,
        )
    try:
        result = asyncio.run(
            answering.answer(
                args.question, instructions, model, settings, settings.database_url, tracing
            )
        )
    except answering.MODEL_FAILURES as error:
        print(f"stock-agent: {answering.describe_model_failure(error)}", file=sys.stderr)
        exit_code = 1
    else:
        print(render(result.output))
        exit_code = 0
    if tracing is not None and not tracing.flush():
        print(
            "stock-agent: the trace was not sent to Langfuse; the answer is unaffected",
            file=sys.stderr,
        )
    return exit_code


def _database_problem(database_url: str) -> str | None:
    """Why the agent cannot answer from the database, checked before any model request,
    so a stopped or empty database is not answered as "no data"."""
    try:
        with db.connect(database_url) as conn:
            if not db.any_company_stored(conn):
                return "no Companies are stored yet; ingest them with `uv run stock-ingest`"
    except db.DatabaseUnreachable as error:
        return str(error)
    except psycopg.Error as error:
        return f"the database is reachable but could not be read ({first_line(error)})"
    return None
