"""What signals-validate and signals-label share with signals-read."""

import subprocess
import sys

import pytest
from pydantic import Field

from earnings_signals import readings
from earnings_signals.signals import Guidance


@pytest.mark.parametrize("command", ["validation", "labelling"])
def test_the_commands_that_only_use_readings_load_no_model_or_tracing_library(command):
    script = (
        f"import sys, earnings_signals.{command}\n"
        "print([m for m in ('pydantic_ai', 'google.genai', 'langfuse') if m in sys.modules])"
    )
    loaded = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)

    assert loaded.stdout == "[]\n", loaded.stderr


def test_the_hash_changes_with_the_instructions_and_with_what_the_schema_tells_the_model(
    monkeypatch,
):
    class Reworded(readings.ReadSignals):
        release_guidance: Guidance = Field(description="Worded otherwise.")

    before = readings.instructions_hash()
    with monkeypatch.context() as patch:
        patch.setattr(readings, "ReadSignals", Reworded)
        reworded = readings.instructions_hash()
    with monkeypatch.context() as patch:
        patch.setattr(readings, "reading_instructions", lambda: "Other instructions.")
        instructed = readings.instructions_hash()

    assert len({before, reworded, instructed}) == 3
    assert readings.instructions_hash() == before
