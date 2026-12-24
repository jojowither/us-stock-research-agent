"""What signals-validate and signals-label share with signals-read."""

import subprocess
import sys

import psycopg
import pytest
from pydantic import Field

from earnings_signals import readings, store
from earnings_signals.signals import Guidance
from stock_agent.passing import Failure


@pytest.mark.parametrize("command", ["validation", "labelling"])
def test_the_commands_that_only_use_readings_load_neither_gemini_nor_langfuse(command):
    script = (
        f"import sys, earnings_signals.{command}\n"
        "print([m for m in ('google.genai', 'langfuse') if m in sys.modules])"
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


def test_an_announcement_stored_in_an_older_shape_fails_in_one_line(
    earnings_database, announcement
):
    with psycopg.connect(earnings_database) as conn:
        store.save_announcement(conn, 1, announcement)
        conn.execute("UPDATE earnings.announcements SET fiscal_quarter = 'Q3'")

        with pytest.raises(Failure) as failure:
            readings.find_release(conn, "NVDA", "2027Q3")

    assert not failure.value.setup
    assert str(failure.value) == (
        "an announcement of NVDA is stored in an older format; delete the Company's rows in "
        "earnings.announcements, then run `uv run signals-ingest-announcements NVDA`"
    )
