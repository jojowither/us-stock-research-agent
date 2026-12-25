import csv
import importlib
import io
import json
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from streamlit.testing.v1 import AppTest

APP = Path(__file__).parents[1] / "ui" / "app.py"
SIGNALS, VALIDATION = "signals_page.py", "validation_page.py"
TRICKY = "Costs of $5 to $6, *maybe* [more](http://x.test) :smile: <b>later</b>."


def signal(
    kind="customer_delay", new=True, quote="Made up words.", source="call", **changes
) -> dict:
    return {
        "kind": kind,
        "new_in_call": new,
        "explanation": f"Made up: {kind}.",
        "evidence": [{"source": source, "quote": quote}],
        "lowered": None,
        "earlier_outlook": None,
        **changes,
    }


def published(**changes) -> dict:
    return {
        "eps": {"reported": "1.10", "estimated": "1.00"},
        "reaction_from": "2026-11-17",
        "entry_day": "2026-11-18",
        "reaction": -10.0,
        "reaction_vs_peers": -12.0,
        **changes,
    }


def call(ticker="NVDA", quarter="2027Q3", score=2, signals=None, **changes) -> dict:
    return {
        "ticker": ticker,
        "name": f"{ticker} (made up)",
        "industry": "semiconductors",
        "group": "validation",
        "fiscal_quarter": quarter,
        # Already the next day in UTC, still the 17th where the shares trade.
        "announced_at": "2026-11-18T01:20:00Z",
        "caution_score": score,
        "flagged": score >= 2,
        "signals": [signal()] if signals is None else signals,
        "had_previous_call": True,
        "had_release": True,
        "release_guidance": "maintained",
        "earlier_outlook_asked": True,
        "newer_unread": None,
        "previous_score": None,
        "published": published(),
        **changes,
    }


def listing(*calls: dict, unreadable: int = 0, newest_unreadable: tuple[str, ...] = ()) -> dict:
    return {
        "group": "validation",
        "industries": [
            {"industry": "semiconductors", "companies": 25, "unread": 24},
            {"industry": "software", "companies": 25, "unread": 25},
        ],
        "flag_score": 2,
        "weights": {"guidance_cut": 3, "customer_delay": 2},
        "unreadable": unreadable,
        "newest_unreadable": list(newest_unreadable),
        "calls": list(calls),
    }


def result(rule: str, spread, low, high, weeks="all", days=5) -> dict:
    return {
        "rule": rule,
        "weeks": weeks,
        "trading_days": days,
        "avoided": 12,
        "kept": 34,
        "avoided_mean": None if spread is None else -spread,
        "kept_mean": 0.25,
        "spread": spread,
        "spread_low": low,
        "spread_high": high,
        "avoided_lagging_share": None if spread is None else 0.55,
        "kept_mean_after_costs": 0.05,
        "kept_mean_after_hedged_costs": -0.15,
    }


def improvement(change, low, high, newly_avoided=14, weeks="all", days=5) -> dict:
    return {
        "weeks": weeks,
        "trading_days": days,
        "spread_change": change,
        "low": low,
        "high": high,
        "newly_avoided": newly_avoided,
    }


def measured(ticker="NVDA", **changes) -> dict:
    return {
        "ticker": ticker,
        "fiscal_quarter": "2027Q3",
        "announced_at": "2026-11-18T01:20:00Z",
        "entry_day": "2026-11-18",
        "main": {
            "trading_days": 5,
            "exit_day": "2026-11-25",
            "own": -4.125,
            "peers_mean": 1.5,
            "relative": -5.625,
        },
        "secondary": None,
        "peers": [
            {"ticker": "AMD", "percent": -1.0, "announced": False},
            {"ticker": "AVGO", "percent": 4.0, "announced": True},
        ],
        "relative_without_announcing": -3.125,
        "beta": 1.25,
        "relative_beta_adjusted": -6.0,
        "signals": [{"kind": "guidance_cut", "new_in_call": True}],
        "eps": {"reported": "1.10", "estimated": "1.00"},
        "release_guidance": "maintained",
        "reaction": 1.5,
        "reaction_vs_peers": 0.5,
        "caution_score": 3,
        "avoided_by": ["baseline_plus_signals", "signals_only"],
        "read_at": "2026-12-20T09:30:00Z",
        "in_time": False,
        "opening_gap": -2.5,
        "cost_percent": 0.31,
        **changes,
    }


def report(*results: dict, **changes) -> dict:
    return {
        "created_at": "2026-12-24T10:00:00Z",
        "announced_from": "2026-04-01",
        "announced_to": "2026-11-20",
        "calls": 46,
        "excluded": {"no price": 3, "no estimate": 4},
        "position_usd": 1_000_000,
        "models": ["made-up-model"],
        "results": list(results),
        "improvements": [improvement(0.6, -0.4, 1.5)],
        "in_time_results": [],
        "in_time_improvement": improvement(None, None, None, newly_avoided=0),
        "checks": [],
        "measured": [],
        "notes": [],
        **changes,
    }


@pytest.fixture
def api(monkeypatch):
    """A stand-in API serving `replies` by path; records each path with its query."""

    class Api(BaseHTTPRequestHandler):
        replies: dict[str, tuple[int, bytes]] = {}
        requests: list[str] = []

        def do_GET(self):
            Api.requests.append(self.path)
            status, content = Api.replies[urlsplit(self.path).path]
            self.send_response(status)
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format, *args):
            pass

        @classmethod
        def serve(cls, path: str, body: object, status: int = 200) -> None:
            cls.replies[path] = (status, json.dumps(body).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("STOCK_API_URL", f"http://127.0.0.1:{server.server_port}")
    yield Api
    server.shutdown()
    server.server_close()


def open_page(name: str) -> AppTest:
    page = AppTest.from_file(str(APP), default_timeout=20).run()
    return page.switch_page(name).run()


def words(page: AppTest) -> str:
    assert not page.exception
    elements = [*page.markdown, *page.caption, *page.text, *page.info, *page.warning, *page.error]
    return "\n".join(element.value for element in elements)


def test_the_calls_are_listed_and_the_first_company_is_shown_with_its_quotes(api):
    nvda = call(signals=[signal(quote=TRICKY), signal("cautious_tone", False, source="release")])
    api.serve("/signals/calls", listing(nvda, call("AMD", "2026Q3", 0, [])))
    api.serve("/signals/calls/NVDA", [nvda, call(quarter="2027Q2", score=0, signals=[])])

    page = open_page(SIGNALS)

    table = page.dataframe[0].value
    assert list(table["Company"]) == ["NVDA · NVDA (made up)", "AMD · AMD (made up)"]
    assert list(table["Score"]) == [2, 0]
    assert list(table["New signals"]) == ["Customer delay", "None"]
    assert list(table["Fiscal quarter"]) == ["2027Q3", "2026Q3"]
    assert list(table["Announced"]) == ["2026-11-17", "2026-11-17"]
    # Plain text elements: Streamlit reads no Markdown in them.
    assert f"“{TRICKY}”" in [text.value for text in page.text]
    shown = words(page)
    assert "**Customer delay** · New in the call" in shown
    assert "**Cautious tone** · Already known, not counted" in shown
    assert "This call, word for word:" in shown
    assert "Earnings release, word for word:" in shown
    assert "not a price forecast" in shown
    assert "a guidance cut counts most" in shown
    assert "guidance cut 3, customer delay 2" in shown
    assert "1 of 50 companies have a read call" in shown
    assert not page.warning
    assert "2027Q2 · Announced 2026-11-17 · Caution score 0" in [e.label for e in page.expander]


def show_own(api, **changes) -> AppTest:
    own = call(**changes)
    api.serve("/signals/calls", listing(own))
    api.serve("/signals/calls/NVDA", [own])
    return open_page(SIGNALS)


def test_a_call_is_shown_with_its_published_numbers(api):
    shown = words(show_own(api))

    assert "**Earnings per share:** 1.10, above the estimate of 1.00" in shown
    assert "**Outlook in the release:** maintained" in shown
    assert (
        "**Share's reaction:** -10.00%, -12.00% against its peers (close of 2026-11-17 to close "
        "of 2026-11-18)"
    ) in shown
    assert "**Entry day:** 2026-11-18" in shown
    assert "not known" not in shown


@pytest.mark.parametrize(
    ("reported", "expected"),
    [("0.90", "0.90, below the estimate of 1.00"), ("1.00", "1.00, as estimated")],
)
def test_earnings_per_share_are_compared_with_the_estimate(api, reported, expected):
    eps = {"reported": reported, "estimated": "1.00"}

    assert expected in words(show_own(api, published=published(eps=eps)))


def test_published_numbers_that_are_missing_are_not_known(api):
    nothing = dict.fromkeys(published())
    page = show_own(api, had_release=False, release_guidance="none", published=nothing)

    shown = words(page)
    for name in ("Earnings per share", "Outlook in the release", "Share's reaction", "Entry day"):
        assert f"**{name}:** not known" in shown


def test_too_few_peers_leave_the_shares_own_reaction(api):
    shown = words(show_own(api, published=published(reaction_vs_peers=None)))

    assert "-10.00%, not known against its peers, fewer than 5 peers with prices" in shown


def test_a_reaction_that_may_start_after_the_news_says_so(api):
    late = "The results were reported on an earlier day than the SEC accepted the release"

    assert late in words(show_own(api, published=published(reported_earlier=True)))
    assert late not in words(show_own(api))


def test_a_release_without_an_outlook_is_explained(api):
    shown = words(show_own(api, release_guidance="none"))

    assert "none. The release gives no outlook, or only a first one for a new period" in shown


def test_a_guidance_cut_shows_what_was_lowered_next_to_the_earlier_outlook(api):
    cut = signal(
        "guidance_cut",
        quote="We now expect 90.",
        lowered="cash_flow",
        earlier_outlook={"source": "previous_call", "quote": "We expect $100 to $110."},
    )

    page = show_own(api, signals=[cut])

    shown = words(page)
    assert "**Guidance cut** · Lowered: cash flow · New in the call" in shown
    earlier, now = page.columns
    assert earlier.caption[0].value == "Earlier outlook. Previous call, word for word:"
    assert earlier.text[0].value == "“We expect $100 to $110.”"
    assert now.caption[0].value == "New outlook. This call, word for word:"
    assert now.text[0].value == "“We now expect 90.”"
    assert "not found" not in shown


@pytest.mark.parametrize(
    ("kind", "new", "lowered", "asked", "said"),
    [
        ("guidance_cut", True, "revenue", True, True),
        ("guidance_cut", True, None, True, True),
        ("guidance_cut", False, "revenue", True, False),
        ("guidance_cut", True, None, False, False),
        ("customer_delay", True, None, True, False),
    ],
)
def test_a_new_cut_without_an_earlier_outlook_says_so(api, kind, new, lowered, asked, said):
    found = signal(kind, new, lowered=lowered)

    shown = words(show_own(api, signals=[found], earlier_outlook_asked=asked))

    assert ("Earlier outlook not found." in shown) == said
    assert ("Lowered: revenue" in shown) == (lowered is not None)


def test_the_list_shows_the_previous_score_and_the_signals_not_counted(api):
    known = [signal(), signal("cautious_tone", False), signal("cautious_tone", False)]
    calls = [call(signals=known, previous_score=3), call("AMD", "2026Q3", 0, [])]
    api.serve("/signals/calls", listing(*calls))
    api.serve("/signals/calls/NVDA", calls[:1])

    table = open_page(SIGNALS).dataframe[0].value

    assert list(table["Previous score"]) == ["3", "–"]
    assert list(table["New signals"]) == ["Customer delay", "None"]
    assert list(table["Known, not counted"]) == ["Cautious tone", "None"]


def test_the_list_can_be_limited_to_recent_announcements(api):
    newer = {"fiscal_quarter": "2026Q3", "announced_at": "2026-11-18T22:00:00Z"}
    waiting = call("INTC", "2026Q2", announced_at="2026-08-04T21:00:00Z", newer_unread=newer)
    # 2026-11-17 in US Eastern time.
    calls = [call("AMD", "2026Q3"), waiting, call("TXN", announced_at=None), call()]
    calls[3]["announced_at"] = "2026-11-16T21:00:00Z"
    api.serve("/signals/calls", listing(*calls))
    api.serve("/signals/calls/AMD", calls[:1])

    page = open_page(SIGNALS)
    assert len(page.dataframe[0].value) == 4
    page.date_input[0].set_value(date(2026, 11, 17)).run()

    assert list(page.dataframe[0].value["Company"]) == ["AMD · AMD (made up)"]
    assert page.subheader[0].value == "AMD (made up) (AMD)"
    assert "Announced since 2026-11-17 but not read yet: INTC." in words(page)

    page.date_input[0].set_value(date(2026, 12, 1)).run()
    assert not page.dataframe
    assert "No call listed here was announced on or after 2026-12-01" in page.info[0].value


def test_a_company_without_a_date_is_named_when_its_newer_call_is_not_read(api):
    newer = {"fiscal_quarter": "2026Q3", "announced_at": "2026-12-01T22:00:00Z"}
    undated = call("INTC", "2026Q2", announced_at=None, newer_unread=newer)
    api.serve("/signals/calls", listing(call(), undated))
    api.serve("/signals/calls/NVDA", [call()])

    page = open_page(SIGNALS)
    page.date_input[0].set_value(date(2026, 11, 1)).run()

    assert "Announced since 2026-11-01 but not read yet: INTC." in words(page)


def test_the_chosen_company_stays_while_it_is_listed(api):
    recent = "2026-12-02T01:20:00Z"
    calls = [call("AMD", announced_at=recent), call("TXN", announced_at=recent), call()]
    api.serve("/signals/calls", listing(*calls))
    for own in calls:
        api.serve(f"/signals/calls/{own['ticker']}", [own])

    page = open_page(SIGNALS)
    page.selectbox[1].set_value("TXN").run()
    page.date_input[0].set_value(date(2026, 12, 1)).run()
    assert page.selectbox[1].value == "TXN"
    assert page.subheader[0].value == "TXN (made up) (TXN)"

    page.date_input[0].set_value(None).run()
    assert page.selectbox[1].value == "TXN"

    page.selectbox[1].set_value("NVDA").run()
    page.date_input[0].set_value(date(2026, 12, 1)).run()
    assert page.selectbox[1].value == "AMD"
    assert page.subheader[0].value == "AMD (made up) (AMD)"


def test_another_company_can_be_chosen(api):
    api.serve("/signals/calls", listing(call(), call("AMD", "2026Q3")))
    api.serve("/signals/calls/NVDA", [call()])
    api.serve("/signals/calls/AMD", [call("AMD", "2026Q3")])

    page = open_page(SIGNALS)
    page.selectbox[1].set_value("AMD").run()

    assert not page.exception
    assert page.subheader[0].value == "AMD (made up) (AMD)"


def test_an_industry_filters_the_list_and_an_empty_one_says_so(api):
    api.serve("/signals/calls", listing(call()))
    api.serve("/signals/calls/NVDA", [call()])

    page = open_page(SIGNALS)
    page.selectbox[0].set_value("software").run()

    assert not page.dataframe
    assert "No call has been read here yet" in page.info[0].value
    assert "0 of 25 companies" in words(page)
    assert "signals-read" in words(page)


def test_readings_in_an_older_format_are_counted_with_the_command_to_run(api):
    api.serve("/signals/calls", listing(call(), unreadable=3, newest_unreadable=("AMD", "NVDA")))
    api.serve("/signals/calls/NVDA", [call()])

    shown = words(open_page(SIGNALS))

    assert "3 readings were made in an older format; run `signals-read --redo`" in shown
    assert (
        "newest reading is one of them, so the latest fiscal quarter is missing here: AMD, NVDA"
        in shown
    )


def test_older_readings_behind_a_newer_one_name_no_company(api):
    api.serve("/signals/calls", listing(call(), unreadable=1))
    api.serve("/signals/calls/NVDA", [call()])

    page = open_page(SIGNALS)

    assert page.warning[0].value == (
        "1 reading was made in an older format; run `signals-read --redo`."
    )


def test_a_reading_of_an_older_quarter_says_which_newer_one_is_not_read(api):
    newer = {"fiscal_quarter": "2026Q3", "announced_at": "2026-11-04T01:20:00Z"}
    old = call("AMD", "2026Q2", newer_unread=newer)
    api.serve("/signals/calls", listing(old, call()))
    # The Company's own calls do not repeat it.
    api.serve("/signals/calls/AMD", [{k: v for k, v in old.items() if k != "newer_unread"}])
    api.serve("/signals/calls/NVDA", [call()])

    page = open_page(SIGNALS)

    assert not page.exception
    assert list(page.dataframe[0].value["Not read yet"]) == ["2026Q3", ""]
    assert "1 of the companies below has a newer announced fiscal quarter" in words(page)
    notice = "2026Q3 was announced on 2026-11-03 and is not read yet"
    assert notice in page.warning[0].value
    assert not page.selectbox[1].set_value("NVDA").run().warning


def test_the_watch_group_is_marked_as_not_validated(api):
    api.serve("/signals/calls", listing(call()))
    api.serve("/signals/calls/NVDA", [call()])

    page = open_page(SIGNALS)
    page.button_group[0].set_value("watch").run()

    assert not page.exception
    assert "not validated" in page.warning[0].value
    # A share's reaction is shown below it, so it must not say that no price was looked at.
    assert "have not been tested against later share prices" in page.warning[0].value
    assert "/signals/calls?group=watch" in api.requests


def test_a_long_quote_is_cut(api):
    long = call(signals=[signal(quote="word " * 2000)])
    api.serve("/signals/calls", listing(long))
    api.serve("/signals/calls/NVDA", [long])

    quote = open_page(SIGNALS).text[1].value

    assert quote.endswith("(shortened)”")
    assert len(quote) < 330


def test_a_reading_that_rests_on_less_says_so(api):
    partial = call(had_previous_call=False, had_release=False)
    api.serve("/signals/calls", listing(partial))
    api.serve("/signals/calls/NVDA", [partial])

    assert "without the previous call or the earnings release" in words(open_page(SIGNALS))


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


def test_the_csv_has_every_column_with_plain_values(monkeypatch):
    monkeypatch.syspath_prepend(APP.parent)
    measured_calls = importlib.import_module("measured_calls")
    calls = [measured(secondary=LATER), measured("AMD", opening_gap=None, cost_percent=None)]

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
        "eps_reported": "1.10",
        "eps_estimated": "1.00",
        "release_guidance": "maintained",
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
        "read_at": "2026-12-20T09:30:00+00:00",
        "in_time": "False",
        "opening_gap_percent": "-2.5",
        "cost_percent": "0.31",
        "peers": "AMD AVGO",
        "peers_announced": "AVGO",
    }
    assert (amd["later_exit_day"], amd["opening_gap_percent"], amd["cost_percent"]) == ("", "", "")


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


@pytest.mark.parametrize("page", [SIGNALS, VALIDATION])
def test_an_api_that_is_not_running_is_explained(monkeypatch, page):
    monkeypatch.setenv("STOCK_API_URL", "http://127.0.0.1:1")

    opened = open_page(page)

    assert not opened.exception
    assert "cannot be reached" in opened.error[0].value


@pytest.mark.parametrize("page", [SIGNALS, VALIDATION])
def test_an_api_that_never_answers_is_given_up_on(monkeypatch, silent_server, page):
    monkeypatch.setenv("STOCK_API_URL", silent_server)
    monkeypatch.syspath_prepend(APP.parent)
    monkeypatch.setattr("api_client.READ_TIMEOUT", 0.3)

    opened = open_page(page)

    assert not opened.exception
    assert "no answer within 0.3 seconds" in opened.error[0].value


@pytest.mark.parametrize(
    ("status", "content", "expected"),
    [
        (503, b'{"detail": "no data; run `uv run signals-read`"}', "No data; run `uv run"),
        (404, b'{"detail": "Not Found"}', "older than this page"),
        (500, b"Internal Server Error", "HTTP 500"),
        (422, b'{"detail": [{"msg": "bad group"}]}', "HTTP 422"),
        (200, b"<html></html>", "cannot read"),
        (200, b"[]", "cannot read"),
        (200, b'{"calls": [{}], "results": [{}]}', "cannot read"),
    ],
)
@pytest.mark.parametrize(
    ("page", "path"), [(SIGNALS, "/signals/calls"), (VALIDATION, "/signals/validation")]
)
def test_a_failure_is_explained(api, page, path, status, content, expected):
    api.replies[path] = (status, content)

    opened = open_page(page)

    assert not opened.exception
    assert expected in opened.error[0].value


def test_no_validation_yet_says_what_to_run(api):
    api.serve("/signals/validation", {"detail": "none yet; run `uv run signals-validate`"}, 404)

    page = open_page(VALIDATION)

    assert not page.error
    assert "signals-validate" in page.info[0].value
