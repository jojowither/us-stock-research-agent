import base64
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager

from langfuse import Langfuse, propagate_attributes
from opentelemetry.exporter.otlp.proto.http import Compression
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from pydantic_ai.capabilities import Instrumentation
from pydantic_ai.models.instrumented import InstrumentationSettings

from stock_agent.prompt import PRODUCTION_LABEL, PROMPT_NAME, Instructions
from stock_agent.revision import git_commit
from stock_agent.sdk_logs import silence_sdk_logs
from stock_agent.settings import LangfuseSettings

TRACE_NAME = "stock-agent"
# Seconds to wait for Langfuse when sending a trace or fetching the prompt, so an outage
# barely delays an answer. A fresh process has no prompt cache, so every CLI run fetches.
LANGFUSE_TIMEOUT = 2
PROMPT_FETCH_RETRIES = 0


class Tracing:
    """Sends one Langfuse trace per question.

    Spans go through a tracer provider of its own rather than OpenTelemetry's global one,
    which can be set only once per process, so tests can each capture their own spans.
    """

    def __init__(self, settings: LangfuseSettings, span_exporter: SpanExporter | None = None):
        silence_sdk_logs()
        # None sends spans to Langfuse; tests pass an in-memory exporter instead.
        self._exporter = _OutcomeRecordingExporter(span_exporter or langfuse_exporter(settings))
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
            label=PRODUCTION_LABEL,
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
        failed to reach Langfuse or the deadline passed first.

        The exporter's LANGFUSE_TIMEOUT is what bounds the wait: OpenTelemetry's batch
        processor ignores the deadline given here and blocks until the export returns. The
        deadline still makes the provider report an overrun as False, which the SDK's own
        flush would not."""
        flushed = self._provider.force_flush(timeout_millis=LANGFUSE_TIMEOUT * 1000)
        return flushed and not self._exporter.failed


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


def langfuse_exporter(
    settings: LangfuseSettings, timeout: float = LANGFUSE_TIMEOUT
) -> OTLPSpanExporter:
    """Langfuse's OpenTelemetry endpoint, as its docs describe it for any OTel client.
    Built here rather than by the SDK so its export results can be observed."""
    credentials = f"{settings.public_key}:{settings.secret_key.get_secret_value()}"
    return OTLPSpanExporter(
        endpoint=f"{settings.base_url.rstrip('/')}/api/public/otel/v1/traces",
        headers={
            "Authorization": "Basic " + base64.b64encode(credentials.encode()).decode(),
            "x-langfuse-ingestion-version": "4",
        },
        timeout=timeout,
        compression=Compression.Gzip,
    )
