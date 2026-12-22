"""Answering one question with the real agent: the path `stock-agent`, `stock-api` and
`stock-eval` share."""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import psycopg
from google.auth.exceptions import GoogleAuthError
from google.oauth2 import service_account
from pydantic_ai.agent import AgentRunResult
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import AgentRunError, ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.models import Model
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.providers.google_cloud import GoogleCloudProvider

from stock_agent import db
from stock_agent.agent import Answer, agent, data_server
from stock_agent.error_text import first_line
from stock_agent.prompt import Instructions
from stock_agent.settings import ApiKeyAuth, ModelSettings, ServiceAccountAuth
from stock_agent.tracing import Tracing

# What a failed model run raises; describe_model_failure explains each.
ModelFailure = AgentRunError | GoogleAuthError
MODEL_FAILURES = (AgentRunError, GoogleAuthError)


async def answer(
    question: str,
    instructions: Instructions,
    model: Model,
    model_settings: ModelSettings,
    database_url: str,
    tracing: Tracing | None = None,
    capabilities: Sequence[AbstractCapability[Any]] = (),
) -> AgentRunResult[Answer]:
    """Run the agent on `question`, looking up Financial Facts and searching Passages in
    `database_url`; the data server embeds queries with the model `model_settings` name. `tracing`
    wraps the run in a trace of its own; `capabilities` are passed to the agent as they are,
    e.g. instrumentation for a trace someone else opened. Raises one of MODEL_FAILURES when
    the model cannot produce an answer."""

    async def run(extra: list[AbstractCapability[Any]]) -> AgentRunResult[Answer]:
        return await agent.run(
            question,
            model=model,
            instructions=instructions.text,
            toolsets=[data_server(database_url, model_settings)],
            capabilities=[*capabilities, *extra],
        )

    if tracing is None:
        return await run([])
    async with tracing.trace(question, instructions) as record_answer:
        result = await run([tracing.capability])
        record_answer(result.output.text)
    return result


def database_problem(database_url: str) -> str | None:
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


def describe_sources(answer: Answer) -> list[str]:
    """One line for each Financial Fact, Citation and price the answer relied on."""
    return [
        *(
            f"{fact.ticker} {fact.metric} FY{fact.fiscal_year} (period ended {fact.period_end}): "
            f"{fact.value:,} {fact.unit} — {fact.filing.form} filed {fact.filing.filed_on}"
            for fact in answer.facts
        ),
        *(citation.describe() for citation in answer.citations),
        *(price.describe() for price in answer.share_prices),
        *(change.describe() for change in answer.price_changes),
    ]


def build_model(settings: ModelSettings) -> GoogleModel:
    """The Gemini model the settings name. Raises ValueError for an unreadable key file."""
    return GoogleModel(settings.gemini_model_name, provider=google_provider(settings))


def google_provider(settings: ModelSettings) -> GoogleProvider | GoogleCloudProvider:
    """The provider for the settings' credentials, shared by the chat and embedding models.
    Raises ValueError for an unreadable key file."""
    match settings.auth:
        case ServiceAccountAuth(key_file=key_file, location=location):
            credentials = _load_service_account(key_file)
            return GoogleCloudProvider(
                credentials=credentials, project=credentials.project_id, location=location
            )
        case ApiKeyAuth(api_key=api_key):
            return GoogleProvider(api_key=api_key.get_secret_value())


def describe_model_failure(error: ModelFailure) -> str:
    """One line saying why the model run failed, for stderr or a report."""
    if isinstance(error, GoogleAuthError):
        return f"authentication with the service account failed ({first_line(error)})"
    if isinstance(error, UnexpectedModelBehavior):
        return f"the model did not produce a valid answer ({error.message})."
    if isinstance(error, ModelHTTPError):
        detail = f"HTTP {error.status_code}: {_provider_message(error.body)}"
    else:
        detail = error.message
    return f"the model request failed ({detail}). Try again later."


def _load_service_account(path: Path) -> service_account.Credentials:
    try:
        return service_account.Credentials.from_service_account_file(path)
    except OSError as error:
        raise ValueError(
            f"GOOGLE_APPLICATION_CREDENTIALS: {path} cannot be read ({error.strerror})"
        ) from error
    except ValueError as error:
        raise ValueError(
            f"GOOGLE_APPLICATION_CREDENTIALS: {path} is not a valid service account key "
            f"({first_line(error)})"
        ) from error


def _provider_message(body: object) -> str:
    # Gemini wraps errors as {"error": {"message": ...}}; the rest of the body is quota detail.
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        body = body["error"].get("message", body)
    return first_line(body if body is not None else "")
