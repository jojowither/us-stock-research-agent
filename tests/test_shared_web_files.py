"""What the page in web/ takes from the Python code without the API: the made-up answers its own
tests use, and the figures its text names."""

import csv
import re
from pathlib import Path

import pytest

from earnings_signals.api import LatestCalls
from earnings_signals.returns import BETA_DAYS
from earnings_signals.signals import FLAG_SCORE, WEIGHTS
from earnings_signals.validation_report import ValidationReport
from stock_agent.api import MAX_QUESTION_LENGTH

WEB = Path(__file__).parents[1] / "web" / "src"
MADE_UP = WEB / "testing"


def text_of(component: str) -> str:
    return " ".join((WEB / component).read_text(encoding="utf-8").split())


@pytest.mark.parametrize(
    ("model", "name"),
    [(LatestCalls, "listed-calls.json"), (ValidationReport, "validation-report.json")],
)
def test_the_api_could_send_the_made_up_answers(model, name):
    model.model_validate_json((MADE_UP / name).read_text(encoding="utf-8"))


def test_each_rules_decision_can_be_worked_out_again_from_the_csv():
    """web/src/validation/csv.test.ts checks that the page writes this file. From here on only its
    text and the published weights are used."""
    with (MADE_UP / "measured-calls.csv").open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))

    decisions = set()
    for row in rows:
        score = sum(w for kind, w in WEIGHTS.items() if row[f"signal_{kind}_new"] == "True")
        flagged = score >= FLAG_SCORE
        missed = row["own_eps_not_known"] == "" and (
            float(row["own_eps_reported"]) < float(row["own_eps_outlook_low"])
        )
        fell_behind = float(row["reaction_vs_peers_percent"]) < 0
        baseline = missed + (row["release_guidance"] == "lowered") + fell_behind >= 2
        assert row["caution_score"] == str(score)
        assert row["avoided_by_baseline"] == str(baseline)
        assert row["avoided_by_signals_only"] == str(flagged)
        assert row["avoided_by_baseline_plus_signals"] == str(baseline or flagged)
        decisions.add((baseline, flagged))
    assert len(decisions) == 4


def test_the_definitions_name_the_figures_of_the_code():
    text = text_of("validation/Definitions.tsx")

    assert f"avoids a call with a score of {FLAG_SCORE} or more" in text
    weights = {kind: text.count(f"{kind.replace('_', ' ')} {w}") for kind, w in WEIGHTS.items()}
    assert weights == dict.fromkeys(WEIGHTS, 1)
    assert f"over the {BETA_DAYS} trading days before the announcement" in text


def test_the_page_takes_as_long_a_question_as_the_api():
    found = re.search(r"MAX_QUESTION_LENGTH = (\d+);", text_of("ask/AskPage.tsx"))

    assert found is not None
    assert int(found[1]) == MAX_QUESTION_LENGTH
