"""Recording `stock-eval` runs in Langfuse: the golden dataset as a Langfuse Dataset, each run
as an experiment with one trace per question and its scores."""

from collections.abc import Sequence
from dataclasses import dataclass

import httpx
from langfuse import Langfuse
from langfuse.api import DatasetItem, DatasetStatus, NotFoundError
from langfuse.api.core.api_error import ApiError
from langfuse.experiment import (
    EvaluatorFunction,
    ExperimentResult,
    RunEvaluatorFunction,
    TaskFunction,
)
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SpanExporter
from pydantic_ai.capabilities import Instrumentation
from pydantic_ai.models.instrumented import InstrumentationSettings

from stock_agent.settings import LangfuseSettings
from stock_agent.tracing import langfuse_exporter

DATASET_NAME = "stock-agent-golden"
EXPERIMENT_NAME = "stock-eval"
# An evaluation waits for its results anyway; the CLI's two seconds would drop data.
LANGFUSE_TIMEOUT = 15

# What a Langfuse call raises when Langfuse refuses or cannot be reached.
LANGFUSE_FAILURES = (ApiError, httpx.HTTPError)


@dataclass(frozen=True)
class DatasetEntry:
    """A golden question as Langfuse stores it: id, input and expected output."""

    id: str
    input: dict
    expected_output: dict


class EvalLangfuse:
    """A Langfuse client for one evaluation, with spans through a tracer provider of its own
    (as in `Tracing`). `transport` and `span_exporter` replace the network in tests."""

    def __init__(
        self,
        settings: LangfuseSettings,
        span_exporter: SpanExporter | None = None,
        transport: httpx.BaseTransport | None = None,
    ):
        provider = TracerProvider()
        self._client = Langfuse(
            public_key=settings.public_key,
            secret_key=settings.secret_key.get_secret_value(),
            base_url=settings.base_url,
            timeout=LANGFUSE_TIMEOUT,
            tracer_provider=provider,
            span_exporter=span_exporter or langfuse_exporter(settings, LANGFUSE_TIMEOUT),
            httpx_client=None
            if transport is None
            else httpx.Client(transport=transport, timeout=LANGFUSE_TIMEOUT),
        )
        # Pass to the agent: puts its model and tool spans inside the question's trace.
        self.capability = Instrumentation(
            settings=InstrumentationSettings(tracer_provider=provider)
        )

    def sync_dataset(self, entries: Sequence[DatasetEntry]) -> list[DatasetItem]:
        """Make the Langfuse Dataset hold `entries`: upsert each by its id, and archive items
        whose ids are gone, which keeps earlier runs' history. Returns the Dataset's items for
        `entries`, in their order. Raises one of LANGFUSE_FAILURES."""
        try:
            existing = self._client.get_dataset(DATASET_NAME).items
        except NotFoundError:
            self._client.create_dataset(
                name=DATASET_NAME,
                description="stock-eval's golden dataset; the repository's evals/dataset.yaml "
                "is the source of truth.",
            )
            existing = []
        for entry in entries:
            self._client.create_dataset_item(
                dataset_name=DATASET_NAME,
                id=entry.id,
                input=entry.input,
                expected_output=entry.expected_output,
                status=DatasetStatus.ACTIVE,
            )
        ids = [entry.id for entry in entries]
        for item in existing:
            if item.id not in ids and item.status == DatasetStatus.ACTIVE:
                # Sent in full: Langfuse does not document whether an upsert keeps omitted fields.
                self._client.create_dataset_item(
                    dataset_name=DATASET_NAME,
                    id=item.id,
                    input=item.input,
                    expected_output=item.expected_output,
                    status=DatasetStatus.ARCHIVED,
                )
        items = {item.id: item for item in self._client.get_dataset(DATASET_NAME).items}
        return [items[id] for id in ids]

    def run_experiment(
        self,
        items: list[DatasetItem],
        task: TaskFunction,
        evaluators: list[EvaluatorFunction],
        run_evaluators: list[RunEvaluatorFunction],
        metadata: dict[str, str],
    ) -> ExperimentResult:
        """Run `task` on each item, one at a time, and record the run in Langfuse. A task that
        raises is left out of the result, so `task` must report its own failures."""
        return self._client.run_experiment(
            name=EXPERIMENT_NAME,
            description=f"commit {metadata.get('git_commit', 'unknown')}",
            data=items,
            task=task,
            evaluators=evaluators,
            run_evaluators=run_evaluators,
            # One question at a time: each starts a data server process and spends quota.
            max_concurrency=1,
            metadata=metadata,
        )
