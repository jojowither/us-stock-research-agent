import argparse
import sys
from typing import Literal, Protocol

import httpx
from langfuse import Langfuse
from langfuse.api import NotFoundError
from langfuse.api.core.api_error import ApiError
from pydantic import ValidationError

from stock_agent.prompt import PRODUCTION_LABEL, PROMPT_NAME, repository_instructions
from stock_agent.revision import git_commit
from stock_agent.sdk_logs import silence_sdk_logs
from stock_agent.settings import PromptPushSettings, explain


class PromptVersion(Protocol):
    @property
    def prompt(self) -> str: ...
    @property
    def version(self) -> int: ...


class PromptStore(Protocol):
    """The part of the Langfuse client the push uses; tests pass a fake."""

    def get_prompt(
        self, name: str, *, label: str, type: Literal["text"], cache_ttl_seconds: int
    ) -> PromptVersion: ...

    def create_prompt(
        self,
        *,
        name: str,
        prompt: str,
        labels: list[str],
        type: Literal["text"],
        commit_message: str,
    ) -> PromptVersion: ...


def main(argv: list[str] | None = None, *, langfuse: PromptStore | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="stock-prompt", description="Manage the agent's instructions in Langfuse."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "push",
        help="Push the repository's instructions to Langfuse as the production prompt "
        "(ADR 0004); does nothing if they are unchanged.",
    )
    parser.parse_args(argv)

    try:
        settings = PromptPushSettings()
    except ValidationError as error:
        for problem in error.errors():
            print(f"stock-prompt: {explain(problem)}", file=sys.stderr)
        return 2
    silence_sdk_logs()
    store = langfuse or _langfuse_client(settings)
    try:
        print(push(store))
    except ApiError as error:
        detail = f"HTTP {error.status_code}: {_api_message(error.body)}"
        print(f"stock-prompt: Langfuse refused the push ({detail})", file=sys.stderr)
        return 1
    except httpx.HTTPError as error:
        print(
            f"stock-prompt: cannot reach Langfuse at {settings.langfuse_base_url} "
            f"({_first_line(error)})",
            file=sys.stderr,
        )
        return 1
    return 0


def push(store: PromptStore) -> str:
    """Make the repository's instructions the production prompt; says what it did."""
    text = repository_instructions()
    current = _production(store)
    if current is not None and current.prompt == text:
        return f"{PROMPT_NAME} is unchanged; production stays at version {current.version}."
    # Compared here: whether Langfuse skips a version identical to the last is undocumented.
    created = store.create_prompt(
        name=PROMPT_NAME,
        prompt=text,
        labels=[PRODUCTION_LABEL],
        type="text",
        commit_message=f"git {git_commit()}",
    )
    return f"Pushed {PROMPT_NAME} version {created.version} and labelled it {PRODUCTION_LABEL}."


def _production(store: PromptStore) -> PromptVersion | None:
    try:
        return store.get_prompt(
            PROMPT_NAME, label=PRODUCTION_LABEL, type="text", cache_ttl_seconds=0
        )
    except NotFoundError:
        return None


def _langfuse_client(settings: PromptPushSettings) -> Langfuse:
    langfuse = settings.langfuse
    return Langfuse(
        public_key=langfuse.public_key,
        secret_key=langfuse.secret_key.get_secret_value(),
        base_url=langfuse.base_url,
        # Only the prompt API is used; no spans, and no global tracer provider set up.
        tracing_enabled=False,
    )


def _api_message(body: object) -> str:
    if isinstance(body, dict) and "message" in body:
        body = body["message"]
    return _first_line(body if body is not None else "")


def _first_line(text: object) -> str:
    lines = str(text).strip().splitlines()
    return lines[0] if lines else "no details"
