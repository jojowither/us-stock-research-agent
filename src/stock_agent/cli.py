import argparse
import asyncio
import sys

from opentelemetry.sdk.trace.export import SpanExporter
from pydantic import ValidationError

from stock_agent import answering
from stock_agent.agent import Answer
from stock_agent.answering import build_model
from stock_agent.prompt import FetchPrompt, instructions_for_run
from stock_agent.settings import Settings, explain
from stock_agent.tracing import Tracing


def render(answer: Answer) -> str:
    sources = answering.describe_sources(answer)
    if not sources:
        return answer.text
    return "\n".join([answer.text, "", "Sources:", *(f"- {source}" for source in sources)])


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
    if (problem := answering.database_problem(settings.database_url)) is not None:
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
