"""The CSV of the web page's list is the one of the Streamlit page: both are checked against the
same file. src/list/csv.test.ts is the other half."""

import importlib
import json
from pathlib import Path

import pytest

from earnings_signals.api import LatestCalls

ROOT = Path(__file__).parents[1]
SHARED = ROOT / "web" / "src" / "testing"


def test_the_shared_listing_gives_the_shared_csv(monkeypatch):
    monkeypatch.syspath_prepend(ROOT / "ui")
    listed_calls = importlib.import_module("listed_calls")
    listing = (SHARED / "listed-calls.json").read_text(encoding="utf-8")
    calls = [listed_calls.parse_listed_call(call) for call in json.loads(listing)["calls"]]

    text = listed_calls.as_csv(calls, 250_000)

    assert text.encode() == (SHARED / "listed-calls.csv").read_bytes()
    # The API could send it, so it is a fair test of the page.
    assert LatestCalls.model_validate_json(listing).calls[0].ticker == "AAA"


@pytest.mark.parametrize(
    ("cell", "written"),
    [
        ("-0.20", "-0.20"),
        ("-1.5E-7", "-1.5E-7"),
        (-0.2, -0.2),
        (None, None),
        ("-0.20 a share", "'-0.20 a share"),
        ("\tTab", "'\tTab"),
        ("\rReturn", "'\rReturn"),
        ("a=1", "a=1"),
    ],
)
def test_only_a_text_that_a_spreadsheet_would_run_is_guarded(monkeypatch, cell, written):
    monkeypatch.syspath_prepend(ROOT / "ui")
    assert importlib.import_module("listed_calls").guarded(cell) == written
