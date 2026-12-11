from collections.abc import Callable
from dataclasses import dataclass
from importlib.resources import files

# The Langfuse text prompt holding the agent's instructions.
PROMPT_NAME = "stock-agent-instructions"
# The label `main` owns (ADR 0004): pushed by CI, fetched by every run.
PRODUCTION_LABEL = "production"

# Returns the text and version of the production prompt; raises when it cannot.
type FetchPrompt = Callable[[], tuple[str, int]]


@dataclass(frozen=True)
class Instructions:
    """The instructions a run uses, and the Langfuse prompt version they came from."""

    text: str
    # None: the repository's copy, used when Langfuse could not serve a version.
    version: int | None


def repository_instructions() -> str:
    """The agent's instructions as reviewed in git (ADR 0004): the text pushed to Langfuse,
    and the fallback when Langfuse cannot serve it."""
    return files("stock_agent").joinpath("instructions.txt").read_text(encoding="utf-8")


def instructions_for_run(fetch: FetchPrompt | None) -> Instructions:
    """The production prompt from Langfuse, or the repository's copy when there is no
    Langfuse to ask or it fails: a missing prompt never stops the agent from answering."""
    if fetch is None:
        return Instructions(repository_instructions(), version=None)
    try:
        text, version = fetch()
    # The Langfuse SDK documents only that fetching "propagates any exceptions".
    except Exception:
        return Instructions(repository_instructions(), version=None)
    return Instructions(text, version)
