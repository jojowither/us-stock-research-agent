"""The Validation page: the main answer, the costs and the measured calls."""

import csv
import importlib
import io

import pytest
from ui_fixtures import (
    APP,
    VALIDATION,
    improvement,
    measured,
    open_page,
    report,
    result,
    words,
)

TRICKY = "Costs of $5 to $6, *maybe* [more](http://x.test) :smile: <b>later</b>."


def test_the_validation_leads_with_the_main_comparison(api):
    results = [
        result("baseline", 0.9, -0.8, 2.7),
        result("baseline_plus_signals", 1.5, 0.1, 3.0),
        result("baseline", 2.1, -2.8, 5.7, days=20),
        result("baseline", None, None, None, weeks="macro"),
    ]
    improvements = [improvement(9, 8, 10, days=20), improvement(0.6, -0.4, 1.5)]
    api.serve("/signals/validation", report(*results, improvements=improvements))

    page = open_page(VALIDATION)

    shown = words(page)
    assert "**No difference shown: the 95% interval includes zero.**" in shown
    assert "95% interval: -0.40 to +1.50" in shown
    assert "Calls only the signals avoided: 14" in shown
    assert "Published numbers: no difference shown: the 95% interval includes zero." in shown
    assert "too few" not in shown.lower()
    assert "no interval" not in shown
    assert "Numbers + signals: the kept calls did better" in shown
    assert [metric.value for metric in page.metric] == ["+0.60 pts", "+0.90 pts", "+1.50 pts"]
    assert "Calls avoided: 12, kept: 34" in shown
    assert "46 calls measured, 7 left out" in shown
    costs, _, all_rules, macro, later, excluded = (table.value for table in page.dataframe)
    assert list(all_rules["Rule"]) == ["Published numbers", "Numbers + signals"]
    assert list(all_rules["95% interval"]) == ["-0.80 to +2.70", "+0.10 to +3.00"]
    assert list(later["Spread"]) == ["+2.10"]
    assert list(macro["95% interval"]) == ["Too few calls"]
    assert list(costs["After buying"]) == ["+0.05", "+0.05", "+0.05"]
    assert dict(zip(excluded["Reason"], excluded["Calls"], strict=True)) == {
        "no price": 3,
        "no estimate": 4,
    }


def test_every_caveat_is_shown_as_written_and_outside_an_expander(api):
    notes = ["Costs of $5 to $6 are *made up*.", "Made up: 3 calls share a day."]
    api.serve("/signals/validation", report(result("baseline", 0.9, 0.2, 2.7), notes=notes))

    page = open_page(VALIDATION)

    assert not page.exception
    assert [text.value for text in page.text] == notes
    assert not [text for expander in page.expander for text in expander.text]
    assert [subheader.value for subheader in page.subheader] == [
        "Do the signals improve on the published numbers?",
        "When the signals are judged",
        "The calls behind the result",
        "Kept calls after trading costs",
        "Keep in mind",
        "More detail",
    ]
    # Right under the answer, so that nobody stops reading there.
    assert "Points to keep in mind follow below" in page.markdown[1].value


def test_the_other_improvements_are_in_the_secondary_section(api):
    improvements = [
        improvement(0.6, -0.4, 1.5),
        improvement(1.1, -2.0, 4.0, newly_avoided=13, days=20),
        improvement(0.7, None, None, newly_avoided=2, weeks="macro"),
        improvement(0.0, None, None, newly_avoided=0, weeks="quiet"),
    ]
    api.serve("/signals/validation", report(improvements=improvements))

    table = open_page(VALIDATION).dataframe[1].value

    assert list(table["Calls"]) == [
        "Fed or inflation weeks, 5 trading days",
        "Quiet weeks, 5 trading days",
        "All weeks, 20 trading days",
    ]
    assert list(table["Change in spread"]) == ["–", "No call newly avoided", "+1.10"]
    assert list(table["95% interval"]) == ["Too few calls", "–", "-2.00 to +4.00"]
    assert list(table["Newly avoided"]) == [2, 0, 13]


@pytest.mark.parametrize(
    ("improvements", "expected"),
    [
        ([improvement(0.0, 0.0, 0.0, newly_avoided=0)], "The signals changed nothing"),
        ([improvement(None, None, None, newly_avoided=0)], "Too few calls to tell"),
        ([improvement(0.6, None, None)], "Too few calls to tell"),
        ([improvement(None, None, None)], "Too few calls to tell"),
        ([], "Too few calls to tell"),
        ([improvement(0.6, 0.1, 1.5)], "Adding the signals widened the spread"),
        ([improvement(-0.6, -1.5, -0.1)], "Adding the signals narrowed the spread"),
    ],
)
def test_the_main_question_is_answered_from_the_improvement(api, improvements, expected):
    results = [result("baseline", 0.9, 0.2, 2.7), result("baseline_plus_signals", 1.5, 0.1, 3.0)]
    api.serve("/signals/validation", report(*results, improvements=improvements))

    assert expected in words(open_page(VALIDATION))


def test_too_small_a_sample_shows_its_calls_and_no_average_anywhere(api):
    small = [
        result(rule, 7.77, None, None, weeks=weeks, days=days)
        | {"kept_mean": 7.77, "kept_mean_after_costs": 7.77, "kept_mean_after_hedged_costs": 7.77}
        for rule in ("baseline", "baseline_plus_signals", "signals_only")
        for weeks, days in (("all", 5), ("macro", 5), ("all", 20))
    ]
    changes = [improvement(7.77, None, None, newly_avoided=1, days=days) for days in (5, 20)]
    body = report(
        *small,
        improvements=changes,
        in_time_results=small[:1],
        in_time_improvement=changes[0],
        measured=[measured(in_time=True), measured("AMD")],
    )
    api.serve("/signals/validation", body)

    page = open_page(VALIDATION)

    shown = words(page) + "".join(table.value.to_string() for table in page.dataframe)
    assert "Calls only the signals avoided: 1" in shown
    assert "Calls avoided: 12, kept: 34" in shown
    assert "7.77" not in shown
    assert "55%" not in shown
    assert "7 of 12" in shown
    assert not page.metric


def test_no_call_newly_avoided_replaces_a_change_of_zero(api):
    api.serve(
        "/signals/validation", report(improvements=[improvement(0.0, None, None, newly_avoided=0)])
    )

    page = open_page(VALIDATION)

    assert "Change in spread after 5 trading days: no call newly avoided" in words(page)
    assert "+0.00" not in words(page)
    assert not page.metric


def test_the_costs_name_their_assumptions_and_the_break_even(api):
    results = [
        result("baseline", 0.9, -0.8, 2.7),
        result("baseline_plus_signals", 1.5, 0.1, 3.0) | {"kept_mean": -0.1},
        # The Trading Cost of a kept call is unknown.
        result("signals_only", 1.5, 0.1, 3.0)
        | {"kept_mean_after_costs": None, "kept_mean_after_hedged_costs": None},
    ]
    api.serve("/signals/validation", report(*results, excluded={}))

    page = open_page(VALIDATION)

    costs = page.dataframe[0].value
    assert list(costs["Before costs"]) == ["+0.25", "-0.10", "+0.25"]
    assert list(costs["After buying"]) == ["+0.05", "+0.05", "–"]
    assert list(costs["With hedging"]) == ["-0.15", "-0.15", "–"]
    assert list(costs["Break-even"]) == ["0.25", "None", "0.25"]
    shown = words(page)
    assert "a position of USD 1,000,000" in shown
    assert "fee for borrowing shares is not included" in shown


def test_the_calls_in_time_are_counted_and_reported_apart(api):
    body = report(
        measured=[measured(in_time=True), measured("AMD"), measured("TXN")],
        in_time_results=[result("baseline", 3.3, 1.0, 5.0)],
        in_time_improvement=improvement(2.2, 0.2, 4.0),
    )
    api.serve("/signals/validation", body)

    page = open_page(VALIDATION)

    assert "**2 of 3 calls are a backtest**" in page.markdown[1].value
    (apart,) = [e for e in page.expander if "in time alone" in e.label]
    assert apart.metric[0].value == "+2.20 pts"
    assert list(apart.dataframe[0].value["Spread"]) == ["+3.30"]
    # The main result keeps all calls.
    assert page.metric[0].value == "+0.60 pts"


def test_without_a_call_in_time_no_result_is_shown_for_them(api):
    api.serve("/signals/validation", report(measured=[measured()]))

    page = open_page(VALIDATION)

    assert "**1 of 1 calls are a backtest**" in words(page)
    assert not [e for e in page.expander if "in time alone" in e.label]


def test_calls_that_are_all_in_time_are_no_backtest(api):
    api.serve("/signals/validation", report(measured=[measured(in_time=True)]))

    page = open_page(VALIDATION)

    assert page.markdown[1].value.startswith("Every call was read before the entry")
    assert "calls are a backtest" not in words(page)


LATER = {
    "trading_days": 20,
    "exit_day": "2026-12-17",
    "own": 1.0,
    "peers_mean": 3.0,
    "relative": -2.0,
}


def test_the_measured_calls_are_listed(api):
    calls = [
        measured(secondary=LATER),
        measured("AMD", avoided_by=["baseline", "baseline_plus_signals"], in_time=True),
        measured("TXN", avoided_by=[], opening_gap=None, cost_percent=None),
        measured("ADI", avoided_by=["baseline", "baseline_plus_signals", "signals_only"]),
    ]
    api.serve("/signals/validation", report(measured=calls))

    (table,) = [d.value for d in open_page(VALIDATION).dataframe if "Call" in d.value]

    assert list(table["Call"]) == ["NVDA 2027Q3", "AMD 2027Q3", "TXN 2027Q3", "ADI 2027Q3"]
    assert set(table["Announced"]) == {"2026-11-17"}
    assert list(table["After 5 days"]) == [-5.625] * 4
    assert list(table["After 20 days"])[0] == -2.0
    assert list(table["Avoided by"]) == ["Signals", "Numbers", "–", "Both"]
    assert list(table["In time"]) == ["No", "Yes", "No", "No"]
    assert list(table["Opening gap"])[0] == -2.5
    assert list(table["Cost"])[0] == 0.31


def test_a_chosen_call_shows_its_peers_and_who_announced_meanwhile(api):
    api.serve("/signals/validation", report(measured=[measured("TXN"), measured()]))

    page = open_page(VALIDATION)
    before = len(page.dataframe)
    page.selectbox[0].set_value(1).run()

    shown = words(page)
    assert "**Entry:** close of 2026-11-18" in shown
    assert "share -4.12%, peers' mean +1.50%, difference -5.62" in shown
    assert "Numbers + signals, Signals only" in shown
    assert "1 of 2 peers announced their own results" in shown
    assert len(page.dataframe) == before + 1
    peers = page.dataframe[1].value
    assert list(peers["Peer"]) == ["AVGO", "AMD"]
    assert list(peers["Return"]) == [4.0, -1.0]
    assert list(peers["Announced meanwhile"]) == ["Yes", "No"]


NOT_COMPARED = (
    "not compared: it differs by more than 40%, so the scope has probably changed, for example by "
    "a merger"
)


def test_the_csv_has_every_column_with_plain_values(monkeypatch):
    monkeypatch.syspath_prepend(APP.parent)
    measured_calls = importlib.import_module("measured_calls")
    from_release = {
        "outlook": "new_period",
        "next_quarter_change": None,
        "next_quarter_not_compared": "scope_changed",
        "eps_condition": {
            "basis": "gaap",
            "low": "0.80",
            "high": "0.90",
            "reported": None,
            "against": None,
            "not_known": "result_refused",
            "waits_for": None,
        },
        "avoided_with_new_period_outlook": True,
        "avoided_by_old_definition": True,
        "avoided_with_analysts_estimate": True,
    }
    calls = [
        measured(secondary=LATER, **from_release),
        measured("AMD", eps=None, eps_pair_basis=None, opening_gap=None, cost_percent=None),
    ]

    text = measured_calls.as_csv([measured_calls.parse_measured_call(call) for call in calls])

    nvda, amd = csv.DictReader(io.StringIO(text))
    assert nvda == {
        "ticker": "NVDA",
        "fiscal_quarter": "2027Q3",
        "announced_at": "2026-11-18T01:20:00+00:00",
        "entry_day": "2026-11-18",
        "trading_days": "5",
        "exit_day": "2026-11-25",
        "return_percent": "-4.125",
        "peers_mean_percent": "1.5",
        "relative_percent": "-5.625",
        "relative_without_announcing_percent": "-3.125",
        "beta": "1.25",
        "relative_beta_adjusted_percent": "-6.0",
        "later_trading_days": "20",
        "later_exit_day": "2026-12-17",
        "later_return_percent": "1.0",
        "later_peers_mean_percent": "3.0",
        "later_relative_percent": "-2.0",
        "own_eps_basis": "gaap",
        "own_eps_reported": "",
        "own_eps_outlook_low": "0.80",
        "own_eps_outlook_high": "0.90",
        "own_eps_not_known": "result_refused",
        "source_eps_reported": "1.10",
        "source_eps_estimated": "1.00",
        "source_eps_basis": "same",
        "release_guidance": "maintained",
        "outlook": "new_period",
        "next_quarter_change_percent": "",
        "next_quarter_not_compared": NOT_COMPARED,
        "reaction_percent": "1.5",
        "reaction_vs_peers_percent": "0.5",
        "signal_guidance_cut": "True",
        "signal_guidance_cut_new": "True",
        "signal_cautious_tone": "False",
        "signal_cautious_tone_new": "False",
        "signal_customer_delay": "False",
        "signal_customer_delay_new": "False",
        "signal_milestone_delay": "False",
        "signal_milestone_delay_new": "False",
        "signal_funding_pressure": "False",
        "signal_funding_pressure_new": "False",
        "caution_score": "3",
        "avoided_by_baseline": "False",
        "avoided_by_baseline_plus_signals": "True",
        "avoided_by_signals_only": "True",
        "avoided_by_old_definition": "True",
        "avoided_with_new_period_outlook": "True",
        "avoided_with_analysts_estimate": "True",
        "read_at": "2026-12-20T09:30:00+00:00",
        "in_time": "False",
        "opening_gap_percent": "-2.5",
        "cost_percent": "0.31",
        "peers": "AMD AVGO",
        "peers_announced": "AVGO",
    }
    assert (amd["later_exit_day"], amd["opening_gap_percent"], amd["cost_percent"]) == ("", "", "")
    # Not known is an empty field, not False.
    assert (amd["avoided_by_old_definition"], amd["avoided_with_new_period_outlook"]) == ("", "")
    assert (amd["source_eps_reported"], amd["source_eps_basis"]) == ("", "")
    assert (amd["own_eps_reported"], amd["own_eps_not_known"]) == ("1.08", "")


def test_the_csv_can_be_downloaded_only_when_there_are_calls(api):
    api.serve("/signals/validation", report(measured=[measured()]))
    assert len(open_page(VALIDATION).get("download_button")) == 1

    api.serve("/signals/validation", report())
    page = open_page(VALIDATION)
    assert not page.get("download_button")
    assert "No call has been measured yet." in words(page)


def test_the_horizons_are_the_reports_own_and_the_shortest_leads(api):
    results = [
        result("baseline", 2.0, 1.0, 3.0, days=10),
        result("baseline", 0.9, 0.2, 2.7, days=3),
        result("baseline", 0.4, 0.1, 0.7, weeks="quiet", days=3),
    ]
    improvements = [improvement(1.1, -2, 4, days=10), improvement(0.6, -0.4, 1.5, days=3)]
    api.serve("/signals/validation", report(*results, improvements=improvements))

    page = open_page(VALIDATION)

    shown = words(page)
    assert [metric.label for metric in page.metric] == [
        "Change in spread after 3 trading days",
        "Published numbers: spread",
    ]
    assert page.metric[0].value == "+0.60 pts"
    assert "The main measure is 3 trading days" in shown
    assert "**All weeks, 10 trading days**" in shown
    assert "**Quiet weeks, 3 trading days**" in shown
    costs, others, *_ = (table.value for table in page.dataframe)
    assert list(others["Calls"]) == ["All weeks, 10 trading days"]
    assert list(costs["Days"]) == [3, 10]
    assert "5 trading days" not in shown
    assert ", 20 trading days" not in shown


def test_kept_calls_that_did_worse_are_reported_as_such(api):
    results = [
        result("baseline", -1.0, -2.0, -0.1),
        result("baseline_plus_signals", -1.2, -2.2, -0.2),
    ]
    api.serve("/signals/validation", report(*results))

    assert "Published numbers: the kept calls did worse" in words(open_page(VALIDATION))


@pytest.mark.parametrize(
    "results",
    [
        [],
        [
            result("baseline", 0.9, None, None),
            result("baseline_plus_signals", None, None, None),
        ],
    ],
)
def test_a_missing_result_is_too_few_calls_to_tell(api, results):
    changes = {"announced_to": None, "excluded": {}, "improvements": []}
    api.serve("/signals/validation", report(*results, **changes))

    assert "Too few calls to tell" in words(open_page(VALIDATION))
