import base64
import logging
import os
import subprocess
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

from langfuse import Langfuse, propagate_attributes
from opentelemetry.exporter.otlp.proto.http import Compression
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from pydantic_ai.capabilities import Instrumentation
from pydantic_ai.models.instrumented import InstrumentationSettings

from stock_agent.prompt import PROMPT_NAME, Instructions
from stock_agent.settings import LangfuseSettings

TRACE_NAME = "stock-agent"
# Seconds to wait for Langfuse when sending a trace or fetching the prompt, so an outage
# barely delays the CLI. A fresh process has no prompt cache, so every run fetches.
LANGFUSE_TIMEOUT = 2
PROMPT_FETCH_RETRIES = 0
GIT_COMMIT_VARIABLE = "STOCK_AGENT_GIT_COMMIT"


class Tracing:
    """Sends one Langfuse trace per question.

    Spans go through a tracer provider of its own rather than OpenTelemetry's global one,
    which can be set only once per process, so tests can each capture their own spans.
    """

    def __init__(self, settings: LangfuseSettings, span_exporter: SpanExporter | None = None):
        silence_sdk_logs()
        # None sends spans to Langfuse; tests pass an in-memory exporter instead.
        self._exporter = _OutcomeRecordingExporter(span_exporter or _langfuse_exporter(settings))
        self._provider = TracerProvider()
        self._langfuse = Langfuse(
            public_key=settings.public_key,
            secret_key=settings.secret_key.get_secret_value(),
            base_url=settings.base_url,
            timeout=LANGFUSE_TIMEOUT,
            tracer_provider=self._provider,
            span_exporter=self._exporter,
        )
        # Pass to agent.run: makes Pydantic AI emit its model and tool spans to this trace.
        self.capability = Instrumentation(
            settings=InstrumentationSettings(tracer_provider=self._provider)
        )

    def fetch_production_prompt(self) -> tuple[str, int]:
        """The text and version of the production prompt; raises when Langfuse cannot serve it."""
        prompt = self._langfuse.get_prompt(
            PROMPT_NAME,
            label="production",
            type="text",
            fetch_timeout_seconds=LANGFUSE_TIMEOUT,
            max_retries=PROMPT_FETCH_RETRIES,
        )
        return prompt.prompt, prompt.version

    @asynccontextmanager
    async def trace(
        self, question: str, instructions: Instructions
    ) -> AsyncIterator[Callable[[str], None]]:
        """Wrap one agent run in a trace; call the yielded function with the answer text."""
        metadata: dict[str, str | bool] = {"git_commit": git_commit()}
        if instructions.version is None:
            metadata["prompt_fallback"] = True
        # Langfuse links only generations to a prompt, never a fallback copy.
        prompt = (
            None
            if instructions.version is None
            else {"name": PROMPT_NAME, "version": instructions.version}
        )
        with (
            self._langfuse.start_as_current_observation(name=TRACE_NAME, input=question) as root,
            propagate_attributes(trace_name=TRACE_NAME, metadata=metadata, prompt=prompt),
        ):

            def record_answer(answer: str) -> None:
                root.update(output=answer)

            yield record_answer

    def flush(self) -> bool:
        """Send buffered spans now, as the CLI exits right after a run; False if any span
        failed to reach Langfuse (the SDK's own flush does not say)."""
        self._langfuse.flush()
        return not self._exporter.failed


class _OutcomeRecordingExporter(SpanExporter):
    """Passes spans on to another exporter and remembers whether any export failed."""

    def __init__(self, exporter: SpanExporter):
        self._exporter = exporter
        self.failed = False

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        result = self._exporter.export(spans)
        if result is not SpanExportResult.SUCCESS:
            self.failed = True
        return result

    def shutdown(self) -> None:
        self._exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._exporter.force_flush(timeout_millis)


def _langfuse_exporter(settings: LangfuseSettings) -> OTLPSpanExporter:
    """Langfuse's OpenTelemetry endpoint, as its docs describe it for any OTel client.
    Built here rather than by the SDK so its export results can be observed."""
    credentials = f"{settings.public_key}:{settings.secret_key.get_secret_value()}"
    return OTLPSpanExporter(
        endpoint=f"{settings.base_url.rstrip('/')}/api/public/otel/v1/traces",
        headers={
            "Authorization": "Basic " + base64.b64encode(credentials.encode()).decode(),
            "x-langfuse-ingestion-version": "4",
        },
        timeout=LANGFUSE_TIMEOUT,
        compression=Compression.Gzip,
    )


def silence_sdk_logs() -> None:
    """Keep the Langfuse and OpenTelemetry SDKs' failure logs off stderr.

    Reaching stderr through Python's last-resort handler, they would bury the command's
    output under a dozen lines; the commands report each failure in one line of their own.
    """
    for name in ("langfuse", "opentelemetry"):
        logging.getLogger(name).setLevel(logging.CRITICAL + 1)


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
