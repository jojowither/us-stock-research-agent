import time
import uuid

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

from stock_agent.settings import LangfuseSettings
from stock_agent.tracing import Tracing


def test_a_silent_langfuse_fails_the_prompt_fetch_within_one_short_timeout(silent_server):
    """One attempt with a ~2 s timeout; the SDK's defaults would wait and retry far longer."""
    settings = LangfuseSettings(
        # A fresh public key: the SDK keeps one client per public key for the process.
        public_key=f"pk-lf-test-{uuid.uuid4()}",
        secret_key=SecretStr("sk-lf-test"),
        base_url=silent_server,
    )
    tracing = Tracing(settings, InMemorySpanExporter())

    started = time.monotonic()
    with pytest.raises(Exception):  # noqa: B017 - the SDK documents no specific type
        tracing.fetch_production_prompt()

    assert time.monotonic() - started < 4
