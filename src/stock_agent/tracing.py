import os
import subprocess
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from langfuse import Langfuse, propagate_attributes
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter
from pydantic_ai.capabilities import Instrumentation
from pydantic_ai.models.instrumented import InstrumentationSettings

from stock_agent.settings import LangfuseSettings

TRACE_NAME = "stock-agent"
# Seconds to wait for Langfuse when sending a trace, so an outage barely delays the CLI.
EXPORT_TIMEOUT = 2
GIT_COMMIT_VARIABLE = "STOCK_AGENT_GIT_COMMIT"


class Tracing:
    """Sends one Langfuse trace per question.

    Spans go through a tracer provider of its own rather than OpenTelemetry's global one,
    which can be set only once per process, so tests can each capture their own spans.
    """

    def __init__(self, settings: LangfuseSettings, span_exporter: SpanExporter | None = None):
        self._provider = TracerProvider()
        self._langfuse = Langfuse(
            public_key=settings.public_key,
            secret_key=settings.secret_key.get_secret_value(),
            base_url=settings.base_url,
            timeout=EXPORT_TIMEOUT,
            tracer_provider=self._provider,
            # None sends spans to Langfuse; tests pass an in-memory exporter instead.
            span_exporter=span_exporter,
        )
        # Pass to agent.run: makes Pydantic AI emit its model and tool spans to this trace.
        self.capability = Instrumentation(
            settings=InstrumentationSettings(tracer_provider=self._provider)
        )

    @asynccontextmanager
    async def trace(self, question: str) -> AsyncIterator[Callable[[str], None]]:
        """Wrap one agent run in a trace; call the yielded function with the answer text."""
        with (
            self._langfuse.start_as_current_observation(name=TRACE_NAME, input=question) as root,
            propagate_attributes(trace_name=TRACE_NAME, metadata={"git_commit": git_commit()}),
        ):

            def record_answer(answer: str) -> None:
                root.update(output=answer)

            yield record_answer

    def flush(self) -> None:
        """Send buffered spans now: the CLI exits right after a run."""
        self._langfuse.flush()


def git_commit() -> str:
    """The commit this code runs from: set at build time when deployed, read from git in a
    checkout, or "unknown"."""
    if commit := os.environ.get(GIT_COMMIT_VARIABLE):
        return commit
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).parent,
            capture_output=True,
            text=True,
            timeout=2,
            check=True,
        )
    except OSError, subprocess.SubprocessError:
        return "unknown"
    return result.stdout.strip() or "unknown"
