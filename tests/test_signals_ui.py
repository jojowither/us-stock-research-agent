import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from streamlit.testing.v1 import AppTest

APP = Path(__file__).parents[1] / "ui" / "app.py"
SIGNALS, VALIDATION = "signals_page.py", "validation_page.py"
TRICKY = "Costs of $5 to $6, *maybe* [more](http://x.test) :smile: <b>later</b>."


def signal(kind="customer_delay", new=True, quote="Made up words.", source="call") -> dict:
    return {
        "kind": kind,
        "new_in_call": new,
        "explanation": f"Made up: {kind}.",
        "evidence": [{"source": source, "quote": quote}],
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
        "newer_unread": None,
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
        "kept_mean": 0.0,
        "spread": spread,
        "spread_low": low,
        "spread_high": high,
        "avoided_lagging_share": None if spread is None else 0.55,
        "kept_mean_after_costs": -0.2,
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


def report(*results: dict, **changes) -> dict:
    return {
        "created_at": "2026-12-24T10:00:00Z",
        "announced_from": "2026-04-01",
        "announced_to": "2026-11-20",
        "calls": 46,
        "excluded": {"no price": 3, "no estimate": 4},
        "round_trip_cost_percent": 0.2,
        "models": ["made-up-model"],
        "results": list(results),
        "improvements": [improvement(0.6, -0.4, 1.5)],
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
    _, all_rules, macro, later, costs, excluded = (table.value for table in page.dataframe)
    assert list(all_rules["Rule"]) == ["Published numbers", "Numbers + signals"]
    assert list(all_rules["95% interval"]) == ["-0.80 to +2.70", "+0.10 to +3.00"]
    assert list(later["Spread"]) == ["+2.10"]
    assert list(macro["95% interval"]) == ["Too few calls"]
    assert list(costs["After costs"]) == ["-0.20", "-0.20", "-0.20"]
    assert dict(zip(excluded["Reason"], excluded["Calls"], strict=True)) == {
        "no price": 3,
        "no estimate": 4,
    }


def test_the_caveats_are_shown_as_written_right_under_the_main_result(api):
    notes = ["Costs of $5 to $6 are *made up*.", "Made up: 3 calls share a day."]
    api.serve("/signals/validation", report(result("baseline", 0.9, 0.2, 2.7), notes=notes))

    page = open_page(VALIDATION)

    assert not page.exception
    assert [text.value for text in page.text] == notes
    assert not [text for expander in page.expander for text in expander.text]


def test_the_other_improvements_are_in_the_secondary_section(api):
    improvements = [
        improvement(0.6, -0.4, 1.5),
        improvement(1.1, -2.0, 4.0, newly_avoided=13, days=20),
        improvement(None, None, None, newly_avoided=2, weeks="macro"),
        improvement(0.5, -0.6, 1.4, newly_avoided=0, weeks="quiet"),
    ]
    api.serve("/signals/validation", report(improvements=improvements))

    table = open_page(VALIDATION).dataframe[0].value

    assert list(table["Calls"]) == [
        "Fed or inflation weeks, 5 trading days",
        "Quiet weeks, 5 trading days",
        "All weeks, 20 trading days",
    ]
    assert list(table["Change in spread"]) == ["–", "+0.50", "+1.10"]
    assert list(table["95% interval"]) == ["Too few calls", "-0.60 to +1.40", "-2.00 to +4.00"]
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
    others, *_, costs, _ = (table.value for table in page.dataframe)
    assert list(others["Calls"]) == ["All weeks, 10 trading days"]
    assert list(costs["Trading days"]) == [3, 10]
    assert "5 trading days" not in shown
    assert "20 trading days" not in shown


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
