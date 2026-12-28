"""The list of the signals page: calls that are not read yet, the filters, the Trading Cost and
the CSV file."""

import csv
import importlib
import io
from datetime import date

import pytest
from test_signals_ui import call, listing, published, signal
from ui_fixtures import APP, SIGNALS, open_page, words


def unread(ticker="AMD", quarter="2026Q3", state="waiting_for_transcript", **changes) -> dict:
    nothing = dict.fromkeys(
        ("caution_score", "flagged", "signals", "read_at", "in_time", "model", "instructions_hash")
        + ("had_previous_call", "had_release", "record")
    )
    return call(ticker, quarter) | nothing | {"state": state, "previous_score": 2} | changes


HOLD = {
    "fiscal_quarter": "2026Q2",
    "reason": "follow_up_call",
    "what": "the source sent another call's transcript",
    "why": "it calls itself a follow-up",
}


def test_a_held_call_is_named_in_the_list_and_on_its_companys_page(api):
    body = listing(
        unread(state="held_transcript", quarter="2026Q2", hold=HOLD),
        unread("NVDA", state="held_previous_transcript", hold=HOLD),
    )
    earlier = HOLD | {"fiscal_quarter": "2026Q1"}
    body["held"] = [
        {"ticker": "AMD", "announced_at": "2026-08-04T21:00:00Z", "hold": HOLD},
        {"ticker": "AMD", "announced_at": "2026-05-04T21:00:00Z", "hold": earlier},
    ]
    api.serve("/signals/calls", body)
    api.serve("/signals/calls/AMD", [])

    page = open_page(SIGNALS)

    table = page.dataframe[0].value
    assert list(table["State"]) == [
        "Held: the source sent another call's transcript",
        "Score not shown: the previous call's transcript is held",
    ]
    assert [None if score != score else score for score in table["Score"]] == [None, None]
    shown = words(page)
    why = "the source sent another call's transcript, as it calls itself a follow-up"
    assert (
        f"Held transcripts, which are never used: AMD 2026Q2 ({why}); AMD 2026Q1 ({why})." in shown
    )
    assert f"2026Q1 · No score. The transcript of 2026Q1 is held: {why}." in shown
    assert "2026Q2 · No score. The" not in shown


def test_a_doubtful_transcript_is_named_with_its_reason_whether_the_call_is_read_or_not(api):
    doubt = {
        "reason": "no_closing_words",
        "what": "the transcript may be cut off",
        "why": "it ends",
    }
    api.serve("/signals/calls", listing(call(doubt=doubt), unread(doubt=doubt)))
    api.serve("/signals/calls/NVDA", [call(doubt=doubt), call(quarter="2027Q2")])
    api.serve("/signals/calls/AMD", [])
    said = "Look at the transcript. It is used, but the transcript may be cut off, as it ends."

    page = open_page(SIGNALS)
    assert [warning.value for warning in page.warning] == [said]
    page.session_state["company"] = "AMD"
    page.run()
    assert [warning.value for warning in page.warning] == [said]


def test_an_unread_call_is_listed_with_its_state_and_no_score(api):
    api.serve("/signals/calls", listing(unread(), call(score=0, signals=[])))
    api.serve("/signals/calls/AMD", [])

    table = open_page(SIGNALS).dataframe[0].value

    assert list(table["Company"]) == ["AMD · AMD (made up)", "NVDA · NVDA (made up)"]
    assert list(table["State"]) == ["Waits for its transcript", "Read"]
    # No number at all, which the page shows as an empty cell.
    assert [None if score != score else score for score in table["Score"]] == [None, 0]
    assert list(table["Previous score"]) == ["2", "–"]
    assert list(table["Flagged"]) == ["–", "No"]
    assert list(table["New signals"]) == ["–", "None"]
    assert list(table["Entry day"]) == ["2026-11-18", "2026-11-18"]
    assert list(table["Reaction"]) == [-10.0, -10.0]


def test_a_score_from_a_doubted_transcript_is_marked_in_the_list(api):
    doubt = {
        "reason": "no_closing_words",
        "what": "the transcript may be cut off",
        "why": "it has no closing words at its end",
    }
    api.serve("/signals/calls", listing(call(doubt=doubt), unread(doubt=doubt)))
    api.serve("/signals/calls/NVDA", [])
    api.serve("/signals/calls/AMD", [])

    table = open_page(SIGNALS).dataframe[0].value

    assert list(table["State"]) == ["Read, transcript in doubt", "Waits for its transcript"]


@pytest.mark.parametrize(
    ("state", "said", "command"),
    [
        ("ready_to_read", "Its transcript is stored", "`uv run signals-update`"),
        (
            "waiting_for_previous_transcript",
            "the transcript or the announcement of the previous fiscal quarter",
            "`uv run signals-update`",
        ),
        ("not_asked_yet", "has not been asked for yet", "`uv run signals-update`"),
        ("waiting_for_transcript", "It waits for its transcript", "`uv run signals-update`"),
        (
            "no_transcript_expected",
            "after at least two empty answers, the last of them 30 days",
            "",
        ),
        (
            "held_transcript",
            "is held: the source sent another call's transcript, as it calls itself a follow-up",
            "`uv run signals-update` asks",
        ),
        ("held_for_good", "The source kept sending", ""),
        ("transcript_not_checked", "not checked yet", "`uv run signals-update` checks"),
        (
            "held_previous_transcript",
            "so its score is not shown. The transcript of 2026Q2 is held",
            "`uv run signals-update` reads the call again",
        ),
        ("left_out", "left out", "`uv run signals-read AMD --quarter 2026Q3`"),
        ("older_format", "older format", "`uv run signals-read --redo`"),
    ],
)
def test_a_chosen_unread_call_shows_what_is_known_and_what_it_waits_for(api, state, said, command):
    hold = HOLD if state.startswith("held") else None
    api.serve("/signals/calls", listing(unread(state=state, hold=hold)))
    api.serve("/signals/calls/AMD", [call("AMD", "2026Q2", score=2)])

    page = open_page(SIGNALS)

    shown = words(page)
    assert said in page.info[0].value
    assert command in page.info[0].value
    assert "2026Q3 · Announced 2026-11-17" in shown
    assert "**Previous caution score:** 2" in shown
    assert "**Earnings per share:** 1.10, above the estimate of 1.00" in shown
    assert "-10.00%, -12.00% against its peers" in shown
    # Its release has not been read, so nothing can be said about the outlook.
    assert "Outlook in the release" not in shown.split("Earlier fiscal quarters")[0]
    assert "No warning was found" not in shown
    assert "2026Q2 · Announced 2026-11-17 · Caution score 2 · Flagged" in [
        e.label for e in page.expander
    ]


@pytest.mark.parametrize("listed", [call(), unread("NVDA")])
def test_the_deadline_is_shown_in_new_york_and_in_taiwan(api, listed):
    api.serve("/signals/calls", listing(listed))
    api.serve("/signals/calls/NVDA", [call()] if listed["state"] == "read" else [])

    assert (
        "**Deadline to be read in time:** 2026-11-18 16:00 US Eastern, 2026-11-19 05:00 Taiwan"
    ) in words(open_page(SIGNALS))


def test_the_date_filter_covers_unread_calls(api):
    old = unread("INTC", announced_at="2026-11-16T21:00:00Z")
    # 2026-11-17 in US Eastern time.
    calls = [unread(), call(), old, call("TXN", announced_at=None)]
    api.serve("/signals/calls", listing(*calls))
    api.serve("/signals/calls/AMD", [])

    page = open_page(SIGNALS)
    assert len(page.dataframe[0].value) == 4
    page.date_input[0].set_value(date(2026, 11, 17)).run()

    assert list(page.dataframe[0].value["State"]) == ["Waits for its transcript", "Read"]
    page.date_input[0].set_value(date(2026, 12, 1)).run()
    assert not page.dataframe
    assert "No call here matches the filters" in page.info[0].value


def test_the_list_can_be_limited_to_unread_calls(api):
    # One in an older format was read, so reading new calls would not help it.
    calls = [
        call(),
        unread(),
        unread("INTC", state="older_format"),
        unread("TXN", state="left_out"),
    ]
    api.serve("/signals/calls", listing(*calls))
    api.serve("/signals/calls/NVDA", [call()])
    api.serve("/signals/calls/AMD", [])

    page = open_page(SIGNALS)
    page.toggle[0].set_value(True).run()

    assert [c[:3] for c in page.dataframe[0].value["Company"]] == ["AMD", "TXN"]


def test_companies_without_an_announcement_are_named_by_industry(api):
    body = listing(call())
    body["industries"][0]["unannounced"] = ["AMD", "INTC"]
    body["industries"][1]["unannounced"] = ["ORCL"]
    api.serve("/signals/calls", body)
    api.serve("/signals/calls/NVDA", [call()])

    page = open_page(SIGNALS)
    assert "No announcement is stored for AMD, INTC, ORCL." in words(page)
    page.selectbox[0].set_value("software").run()

    # Also when nothing is listed.
    assert not page.dataframe
    assert "No announcement is stored for ORCL." in words(page)


def test_the_trading_cost_is_shown_for_the_chosen_position(api):
    api.serve("/signals/calls", listing(call()))
    api.serve("/signals/calls/NVDA", [call()])

    page = open_page(SIGNALS)
    assert list(page.dataframe[0].value["Cost"]) == [0.2551957]
    assert (
        "**Trading cost:** 0.26% for USD 1,000,000, which is 1.0% of the median daily volume"
    ) in words(page)
    assert "/signals/calls?group=validation&position_usd=1000000" in api.requests

    page.number_input[0].set_value(10_000_000).run()
    assert "for USD 10,000,000" in words(page)
    assert "/signals/calls?group=validation&position_usd=10000000" in api.requests
    assert "/signals/calls/NVDA?position_usd=10000000" in api.requests
    assert (page.number_input[0].min, page.number_input[0].max) == (10_000, 10_000_000)


def test_the_csv_has_plain_values_and_empty_cells(monkeypatch):
    monkeypatch.syspath_prepend(APP.parent)
    listed_calls = importlib.import_module("listed_calls")
    nothing = dict.fromkeys(published()) | {"reported_earlier": False}
    unknown = {"outlook": "not_known", "next_quarter_change": None, "eps_basis": "not_known"}
    calls = [
        call(signals=[signal(), signal("cautious_tone", False)], name="Chipco, Inc."),
        call("TXN", score=0, signals=[], previous_score=1),
        unread(
            announced_at=None,
            previous_score=None,
            published=nothing,
            release=unknown,
            eps_pair_basis=None,
        ),
    ]

    text = listed_calls.as_csv([listed_calls.parse_listed_call(c) for c in calls], 1_000_000)

    nvda, txn, amd = csv.DictReader(io.StringIO(text))
    assert nvda == {
        "ticker": "NVDA",
        "name": "Chipco, Inc.",
        "industry": "semiconductors",
        "fiscal_quarter": "2027Q3",
        "announced_at": "2026-11-17T20:20:00-05:00",
        "state": "read",
        "caution_score": "2",
        "flagged": "True",
        "previous_score": "",
        "new_signals": "customer_delay",
        "known_signals": "cautious_tone",
        "reported_eps": "1.10",
        "estimated_eps": "1.00",
        "reaction_from": "2026-11-17",
        "entry_day": "2026-11-18",
        "deadline": "2026-11-18T16:00:00-05:00",
        "reaction_percent": "-10.0",
        "reaction_vs_peers_percent": "-12.0",
        "reported_earlier": "False",
        "position_usd": "1000000",
        "cost_percent": "0.2551957",
        "position_percent_of_volume": "1.0",
        "read_at": "2026-11-24T05:00:00-05:00",
        "in_time": "False",
        "model": "made-up-model",
        "instructions_hash": "made-up",
        "reaction_days": "1",
        "opening_gap_percent": "-7.5",
        "reaction_vs_watch_group_percent": "",
        "outlook": "new_period",
        "next_quarter_change_percent": "-4.25",
        "next_quarter_not_compared": "",
        "eps_basis": "neither",
        "eps_pair_basis": "same",
        "read_with_previous_call": "True",
        "read_with_release": "True",
        "reading_standing": "counts",
        "readings_made": "1",
        "made_by_a_version_keeping_one_reading": "False",
        "overwrote_an_earlier_reading": "False",
        "held_transcript": "",
    }
    # A read call without a signal is not one whose signals are not known.
    assert (txn["caution_score"], txn["new_signals"], txn["previous_score"]) == ("0", "none", "1")
    known = {"ticker", "name", "industry", "fiscal_quarter", "state", "position_usd"}
    assert {name for name, value in amd.items() if value} == known


def test_the_csv_can_be_downloaded(api):
    api.serve("/signals/calls", listing(call()))
    api.serve("/signals/calls/NVDA", [call()])

    assert len(open_page(SIGNALS).get("download_button")) == 1


def test_a_doubtful_price_is_why_there_is_no_reaction(api):
    doubtful = published(reaction=None, reaction_vs_peers=None, doubtful_price_on="2026-11-18")
    api.serve("/signals/calls", listing(unread(published=doubtful)))
    api.serve("/signals/calls/AMD", [])

    assert "not known: the stored price of 2026-11-18 looks wrong" in words(open_page(SIGNALS))


def test_empty_numbers_are_explained_by_their_usual_reasons(api):
    ahead = published(reaction=None, reaction_vs_peers=None, reaction_from=None)
    api.serve("/signals/calls", listing(unread(published=ahead)))
    api.serve("/signals/calls/AMD", [])

    shown = words(open_page(SIGNALS))

    assert "the entry day is not over" in shown
    assert "fewer than 5 peers with prices" in shown
    assert "**Share's reaction:** not known until the entry day's close is stored" in shown


@pytest.mark.parametrize(
    ("deadline", "passed"),
    [("2026-11-18T16:00:00-05:00", True), ("2100-01-04T16:00:00-05:00", False)],
)
def test_a_deadline_that_has_passed_is_marked(api, deadline, passed):
    api.serve("/signals/calls", listing(unread(published=published(deadline=deadline))))
    api.serve("/signals/calls/AMD", [])

    assert ("Taiwan (passed)" in words(open_page(SIGNALS))) == passed


def test_a_filter_without_results_keeps_the_chosen_company(api):
    api.serve("/signals/calls", listing(unread(), call()))
    api.serve("/signals/calls/AMD", [])
    api.serve("/signals/calls/NVDA", [call()])

    page = open_page(SIGNALS)
    page.selectbox[1].set_value("NVDA").run()
    page.date_input[0].set_value(date(2026, 12, 1)).run()
    # Another run without the list, since Streamlit forgets the choice after one.
    page.toggle[0].set_value(True).run()
    assert not page.dataframe
    page.toggle[0].set_value(False).run()
    page.date_input[0].set_value(None).run()

    assert page.selectbox[1].value == "NVDA"


def test_an_unread_calls_figures_on_different_bases_are_not_compared(api):
    api.serve("/signals/calls", listing(unread(eps_pair_basis="different")))
    api.serve("/signals/calls/AMD", [])

    shown = words(open_page(SIGNALS))

    assert "1.10; the estimate is 1.00. The two are on different bases" in shown
    assert "above the estimate" not in shown
