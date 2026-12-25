"""The Checks, the adjusted returns and the CSV file of the Validation page, on made-up reports."""

import csv
import importlib
import io
from decimal import Decimal
from itertools import product
from types import ModuleType

import psycopg
import pytest
from psycopg.types.json import Jsonb
from signals_api_fixtures import get
from ui_fixtures import (
    APP,
    VALIDATION,
    improvement,
    measured,
    open_page,
    report,
    words,
)

from earnings_signals.returns import BETA_DAYS
from earnings_signals.signals import FLAG_SCORE, WEIGHTS, Guidance, SignalKind
from earnings_signals.validation import baseline_avoids, rules_avoiding
from earnings_signals.validation_report import Check, ValidationReport

HELPED = improvement(0.6, 0.1, 1.5)
HURT = improvement(-0.7, -1.5, 0.2)
SMALL = improvement(7.77, None, None, newly_avoided=2)
# The signals avoided other calls, and it made no difference at all.
ZERO = improvement(0.0, -0.5, 0.5)
NOTHING_NEW = improvement(0.0, None, None, newly_avoided=0)
UNMEASURED = improvement(None, None, None, newly_avoided=0)


ZERO_CAVEAT = "An interval that includes zero shows no difference."


# Those that need no Release Reading.
FIRST_CHECKS = list(Check)[:3]


def checks(*improvements: dict, calls: int = 40, used: int = 7) -> list[dict]:
    return [
        {"check": check.value, "calls": calls, "used": used, "improvement": changed}
        for check, changed in zip(FIRST_CHECKS, improvements, strict=True)
    ]


def open_report(api, **changes):
    api.serve("/signals/validation", report(**changes))
    return open_page(VALIDATION)


@pytest.fixture
def measured_calls(monkeypatch) -> ModuleType:
    monkeypatch.syspath_prepend(APP.parent)
    return importlib.import_module("measured_calls")


def rows_of(measured_calls: ModuleType, *calls: dict) -> list[dict[str, str]]:
    text = measured_calls.as_csv([measured_calls.parse_measured_call(call) for call in calls])
    return list(csv.DictReader(io.StringIO(text)))


def test_the_made_up_report_is_one_the_api_could_serve():
    ValidationReport.model_validate(
        report(measured=[measured()], checks=checks(HELPED, HURT, SMALL))
    )


def test_the_checks_stand_below_the_main_answer(api):
    page = open_report(api, checks=checks(HELPED, HURT, SMALL))

    assert page.markdown[0].value == "**No difference shown: the 95% interval includes zero.**"
    # The change of the main result stays the only large figure.
    assert [metric.value for metric in page.metric] == ["+0.60 pts"]
    (table,) = (element.value for element in page.table)
    assert list(table["Check"]) == [
        "Reaction-only baseline",
        "Without announcing peers",
        "Adjusted for beta",
    ]
    for changes, expected in zip(
        table["What changes"],
        (
            "warn whenever the share did worse than its peers right after the announcement",
            "Peers that announced their own results in the same days are left out",
            "The peers' mean is multiplied by beta",
        ),
        strict=True,
    ):
        assert expected in changes
    assert list(table["Calls"]) == [40, 40, 40]
    assert list(table["Avoided only by the signals"]) == [14, 14, 2]
    assert list(table["Change in spread"]) == ["+0.60", "-0.70", "–"]
    assert list(table["95% interval"]) == ["+0.10 to +1.50", "-1.50 to +0.20", "Too few calls"]
    shown = words(page)
    assert "added on 2026-12-25, after a first result had been seen" in shown
    assert "do not replace the main result" in shown
    assert "only calls announced after that date are an honest test of them" in shown


def test_every_check_has_a_name_on_the_page(api):
    every = [
        {"check": check.value, "calls": 0, "used": 0, "improvement": UNMEASURED} for check in Check
    ]

    (table,) = (element.value for element in open_report(api, checks=every).table)

    assert list(table["Check"])[3:] == ["New-period outlook", "Earnings per share from the release"]


def test_a_check_that_used_nothing_is_not_compared_with_the_main_result(api):
    # The third is the main result again: the same change, but nothing was tested.
    unused = checks(HELPED, HURT, HELPED)
    unused[2]["used"] = 0

    page = open_report(api, improvements=[HELPED], checks=unused)

    (table,) = (element.value for element in page.table)
    assert list(table["Calls tested"]) == [7, 7, 0]
    assert list(table["Change in spread"]) == ["+0.60", "-0.70", "Nothing tested yet"]
    assert list(table["95% interval"])[2] == "–"
    shown = words(page)
    assert "main result: 1 of the 2 that can be compared; 1 cannot." in shown
    assert "differs from it in its calls too, not only in its rule" in shown


def test_checks_that_all_used_nothing_are_not_compared(api):
    page = open_report(api, improvements=[HELPED], checks=checks(HELPED, HELPED, HELPED, used=0))

    shown = words(page)
    assert "None of the checks can be compared" in shown
    assert "tested nothing yet" in shown
    assert ZERO_CAVEAT not in shown


def test_an_estimate_without_a_reported_figure_is_in_the_csv(measured_calls):
    only = measured(eps={"reported": None, "estimated": "1.00"}, release_eps="0.90")
    (row,) = rows_of(measured_calls, only | {"release_eps_basis": "non_gaap"})

    assert (row["eps_reported"], row["eps_estimated"]) == ("", "1.00")
    assert (row["eps_from_release"], row["eps_from_release_basis"]) == ("0.90", "non_gaap")


def test_a_check_below_the_minimum_shows_its_counts_only(api):
    page = open_report(api, checks=checks(SMALL, NOTHING_NEW, UNMEASURED, calls=8))

    (table,) = (element.value for element in page.table)
    assert list(table["Calls"]) == [8, 8, 8]
    assert list(table["Avoided only by the signals"]) == [2, 0, 0]
    assert list(table["Change in spread"]) == ["–", "No call newly avoided", "–"]
    assert list(table["95% interval"]) == ["Too few calls", "–", "Too few calls"]
    assert "7.77" not in words(page) + table.to_string()


@pytest.mark.parametrize(
    ("main", "others", "expected"),
    [
        (HELPED, (HELPED, HELPED, HELPED), "3 of the 3 that can be compared."),
        (HURT, (HURT, HURT, HURT), "3 of the 3 that can be compared."),
        (HURT, (HELPED, HURT, HELPED), "1 of the 3 that can be compared."),
        (HELPED, (HURT, HURT, HURT), "0 of the 3 that can be compared."),
        (HELPED, (HELPED, SMALL, HURT), "1 of the 2 that can be compared; 1 cannot."),
        (HELPED, (HURT, SMALL, NOTHING_NEW), "0 of the 1 that can be compared; 2 cannot."),
        (HELPED, (HELPED, ZERO, HURT), "1 of the 2 that can be compared; 1 cannot."),
    ],
)
def test_one_sentence_says_whether_the_checks_point_the_same_way(
    api,
    main,
    others,
    expected,
):
    shown = words(open_report(api, improvements=[main], checks=checks(*others)))

    # In one paragraph, so that a count of agreeing checks is never read without its limits.
    (paragraph,) = [line for line in shown.splitlines() if line.startswith("Checks that point")]
    assert paragraph.startswith(f"Checks that point the same way as the main result: {expected} ")
    assert "on the same side of zero" in paragraph
    assert ZERO_CAVEAT in paragraph
    assert "mostly the same calls, so they do not confirm the result independently" in paragraph


@pytest.mark.parametrize(
    ("main", "others", "expected"),
    [
        (HELPED, (SMALL, NOTHING_NEW, UNMEASURED), "None of the checks can be compared"),
        (HELPED, (ZERO, ZERO, ZERO), "or a change of exactly zero"),
        (ZERO, (HELPED, HURT, ZERO), "The change in the main result is exactly zero"),
        (SMALL, (HELPED, HELPED, HELPED), "The main result has too few calls"),
        (UNMEASURED, (HELPED, HELPED, HELPED), "The main result has too few calls"),
        (NOTHING_NEW, (HELPED, HELPED, HELPED), "The signals changed nothing in the main result"),
    ],
)
def test_without_an_interval_on_both_sides_nothing_is_compared(
    api,
    main,
    others,
    expected,
):
    shown = words(open_report(api, improvements=[main], checks=checks(*others)))

    assert expected in shown
    assert "the same way" not in shown
    assert "same side of zero" not in shown
    has_interval = any(other["low"] is not None for other in others)
    assert (ZERO_CAVEAT in shown) == has_interval


def test_both_adjusted_returns_are_beside_the_present_one(api):
    unknown = measured(
        "AMD", relative_without_announcing=None, beta=None, relative_beta_adjusted=None
    )
    page = open_report(api, measured=[measured(), unknown])

    (table,) = [d.value for d in page.dataframe if "Call" in d.value]
    at = list(table.columns).index("After 5 days")
    assert list(table.columns)[at + 1 : at + 3] == ["Without announcing peers", "Adjusted for beta"]
    without, adjusted = (list(table[name].dropna()) for name in table.columns[at + 1 : at + 3])
    # Of the two calls only the first has them.
    assert (len(table), without, adjusted) == (2, [-3.125], [-6.0])
    assert "too few peers or prices" in words(page)


def test_the_csv_holds_what_the_rules_decided_on(measured_calls):
    signals = [
        {"kind": "guidance_cut", "new_in_call": False},
        # The same kind twice counts as new when one of them is.
        {"kind": "customer_delay", "new_in_call": True},
        {"kind": "customer_delay", "new_in_call": False},
    ]
    unknown = {
        "eps": None,
        "beta": None,
        "relative_beta_adjusted": None,
        "relative_without_announcing": None,
    }

    nvda, amd = rows_of(
        measured_calls, measured(signals=signals), measured("AMD", signals=[], **unknown)
    )

    assert {name: nvda[name] for name in nvda if name.startswith("signal_")} == {
        "signal_guidance_cut": "True",
        "signal_guidance_cut_new": "False",
        "signal_cautious_tone": "False",
        "signal_cautious_tone_new": "False",
        "signal_customer_delay": "True",
        "signal_customer_delay_new": "True",
        "signal_milestone_delay": "False",
        "signal_milestone_delay_new": "False",
        "signal_funding_pressure": "False",
        "signal_funding_pressure_new": "False",
    }
    numbers = {
        "eps_reported": "1.10",
        "eps_estimated": "1.00",
        "release_guidance": "maintained",
        "reaction_percent": "1.5",
        "reaction_vs_peers_percent": "0.5",
        "beta": "1.25",
        "relative_without_announcing_percent": "-3.125",
        "relative_beta_adjusted_percent": "-6.0",
    }
    assert {name: nvda[name] for name in numbers} == numbers
    assert {name for name, value in amd.items() if value == ""} >= {
        "eps_reported",
        "eps_estimated",
        "beta",
        "relative_without_announcing_percent",
        "relative_beta_adjusted_percent",
    }
    # The columns do not depend on which signals were found.
    assert list(nvda) == list(amd)


def test_a_signal_the_csv_has_no_column_for_is_not_dropped_in_silence(measured_calls):
    unknown = measured(signals=[{"kind": "made_up", "new_in_call": True}])

    with pytest.raises(ValueError, match="made_up"):
        measured_calls.parse_measured_call(unknown)


def test_each_rules_decision_can_be_worked_out_again_from_the_csv(measured_calls):
    """The report's decisions come from the validation's own functions; from here on only the
    text of the CSV file and the published weights are used."""
    found = [
        [],
        [("cautious_tone", True)],
        [("guidance_cut", False)],
        [("customer_delay", True), ("customer_delay", True)],
    ]
    eps_pairs = [None, ("0.99", "1.00"), ("1.00", "1.00"), ("-0.10", "-0.20")]
    # The share's own reaction has the other sign, so that the two cannot be mixed up.
    calls = []
    for signals, eps, guidance, against_peers in product(
        found, eps_pairs, Guidance, (-0.004, 0.0, 2.5)
    ):
        flagged = signals == found[3]
        baseline = baseline_avoids(
            None if eps is None else (Decimal(eps[0]), Decimal(eps[1])), guidance, against_peers
        )
        calls.append(
            measured(
                signals=[{"kind": kind, "new_in_call": new} for kind, new in signals],
                eps=None if eps is None else {"reported": eps[0], "estimated": eps[1]},
                release_guidance=guidance.value,
                reaction=-against_peers,
                reaction_vs_peers=against_peers,
                avoided_by=[r.value for r in rules_avoiding(baseline=baseline, flagged=flagged)],
            )
        )

    rows = rows_of(measured_calls, *calls)

    assert len(rows) == 192
    for row, call in zip(rows, calls, strict=True):
        score = sum(w for kind, w in WEIGHTS.items() if row[f"signal_{kind}_new"] == "True")
        flagged = score >= FLAG_SCORE
        fell_behind = float(row["reaction_vs_peers_percent"]) < 0
        missed = row["eps_reported"] != "" and (
            float(row["eps_reported"]) < float(row["eps_estimated"])
        )
        baseline = missed + (row["release_guidance"] == "lowered") + fell_behind >= 2
        assert row["avoided_by_baseline"] == str(baseline)
        assert row["avoided_by_signals_only"] == str(flagged)
        assert row["avoided_by_baseline_plus_signals"] == str(baseline or flagged)
        assert fell_behind == (call["reaction_vs_peers"] < 0)


def test_the_definitions_say_how_to_work_the_decisions_out(api):
    page = open_report(api, checks=checks(HELPED, HURT, SMALL))

    (definitions,) = [e for e in page.expander if e.label == "Fixed definitions"]
    text = " ".join(definitions.markdown[0].value.split())
    assert f"avoids a call with a score of {FLAG_SCORE} or more" in text
    names = {
        SignalKind.GUIDANCE_CUT: "guidance cut",
        SignalKind.CUSTOMER_DELAY: "customer delay",
        SignalKind.MILESTONE_DELAY: "milestone delay",
        SignalKind.FUNDING_PRESSURE: "funding pressure",
        SignalKind.CAUTIOUS_TONE: "cautious tone",
    }
    for kind, weight in WEIGHTS.items():
        assert f"{names[kind]} {weight}" in text
    assert "at least two of these three" in text
    assert f"{BETA_DAYS} trading days" in text
    assert "A missing estimate is no warning" in text
    assert "below the revenue just reported, which can be the season alone" in text
    assert "without an estimate it is no warning either" in text
    assert (
        "Without announcing peers leaves out those that announced from the announcement to the "
        "exit day" in text
    )


@pytest.mark.parametrize(
    "missing",
    ["checks", "signals", "relative_beta_adjusted", "outlook", "avoided_with_release_eps"],
)
def test_a_report_without_the_new_fields_says_it_is_in_an_older_format(
    api,
    earnings_database,
    missing,
):
    old = report(measured=[measured()])
    del (old if missing in old else old["measured"][0])[missing]
    with psycopg.connect(earnings_database) as conn:
        conn.execute("INSERT INTO earnings.validation_reports VALUES (now(), %s)", (Jsonb(old),))
    answer = get("/signals/validation")

    api.serve("/signals/validation", answer.json(), answer.status_code)
    page = open_page(VALIDATION)

    assert not page.exception
    assert "computed in an older format; run `uv run signals-validate`" in page.error[0].value
