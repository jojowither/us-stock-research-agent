import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

import psycopg
from google.auth.exceptions import GoogleAuthError
from google.oauth2 import service_account
from opentelemetry.sdk.trace.export import SpanExporter
from pydantic import ValidationError
from pydantic_ai.agent import AgentRunResult
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import AgentRunError, ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.providers.google_cloud import GoogleCloudProvider

from stock_agent import db
from stock_agent.agent import Answer, agent, data_server
from stock_agent.prompt import FetchPrompt, Instructions, instructions_for_run
from stock_agent.settings import ApiKeyAuth, ServiceAccountAuth, Settings, explain
from stock_agent.tracing import Tracing


def render(answer: Answer) -> str:
    if not answer.facts:
        return answer.text
    lines = [answer.text, "", "Sources:"]
    for fact in answer.facts:
        lines.append(
            f"- {fact.ticker} {fact.metric} FY{fact.fiscal_year} (period ended {fact.period_end}): "
            f"{fact.value:,} {fact.unit} — {fact.filing.form} filed {fact.filing.filed_on}"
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
            _answer(args.question, instructions, model, settings.database_url, tracing)
        )
    except (AgentRunError, GoogleAuthError) as error:
        print(f"stock-agent: {_describe_model_failure(error)}", file=sys.stderr)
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


async def _answer(
    question: str,
    instructions: Instructions,
    model: GoogleModel,
    database_url: str,
    tracing: Tracing | None,
) -> AgentRunResult[Answer]:
    async def run(capabilities: list[AbstractCapability[Any]]) -> AgentRunResult[Answer]:
        return await agent.run(
            question,
            model=model,
            instructions=instructions.text,
            toolsets=[data_server(database_url)],
            capabilities=capabilities,
        )

    if tracing is None:
        return await run([])
    async with tracing.trace(question, instructions) as record_answer:
        result = await run([tracing.capability])
        record_answer(result.output.text)
    return result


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
        return f"the database is reachable but could not be read ({_first_line(error)})"
    return None


def build_model(settings: Settings) -> GoogleModel:
    match settings.auth:
        case ServiceAccountAuth(key_file=key_file, location=location):
            credentials = _load_service_account(key_file)
            provider = GoogleCloudProvider(
                credentials=credentials, project=credentials.project_id, location=location
            )
        case ApiKeyAuth(api_key=api_key):
            provider = GoogleProvider(api_key=api_key.get_secret_value())
    return GoogleModel(settings.gemini_model_name, provider=provider)


def _load_service_account(path: Path) -> service_account.Credentials:
    try:
        return service_account.Credentials.from_service_account_file(path)
    except ValueError as error:
        raise ValueError(
            f"GOOGLE_APPLICATION_CREDENTIALS: {path} is not a valid service account key "
            f"({_first_line(error)})"
        ) from error


def _describe_model_failure(error: AgentRunError | GoogleAuthError) -> str:
    if isinstance(error, GoogleAuthError):
        return f"authentication with the service account failed ({_first_line(error)})"
    if isinstance(error, UnexpectedModelBehavior):
        return f"the model did not produce a valid answer ({error.message})."
    if isinstance(error, ModelHTTPError):
        detail = f"HTTP {error.status_code}: {_provider_message(error.body)}"
    else:
        detail = error.message
    return f"the model request failed ({detail}). Try again later."


def _provider_message(body: object) -> str:
    # Gemini wraps errors as {"error": {"message": ...}}; the rest of the body is quota detail.
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        body = body["error"].get("message", body)
    return _first_line(body if body is not None else "")


def _first_line(text: object) -> str:
    lines = str(text).strip().splitlines()
    return lines[0] if lines else "no details"
