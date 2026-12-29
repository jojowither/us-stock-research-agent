"""The signals page: the chosen Company and the words behind its signals."""

import importlib
from datetime import date

import pytest
from streamlit.testing.v1 import AppTest
from ui_fixtures import (
    APP,
    SIGNALS,
    open_page,
    words,
)

from earnings_signals.eps_basis import NotShown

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
        "deadline": "2026-11-18T16:00:00-05:00",
        "reaction": -10.0,
        "reaction_vs_peers": -12.0,
        "reaction_vs_watch_group": None,
        "reaction_days": 1,
        "opening_gap": -7.5,
        "reported_earlier": False,
        "trading_cost": {"percent": 0.2551957, "share_of_volume": 1.0},
        **changes,
    }


def record(**changes) -> dict:
    return {
        "standing": "counts",
        "readings_made": 1,
        "migrated": False,
        "overwrote_an_earlier_one": False,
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
        "state": "read",
        "hold": None,
        "doubt": None,
        "previous_score": None,
        "read_at": "2026-11-24T10:00:00Z",
        "in_time": False,
        "model": "made-up-model",
        "instructions_hash": "made-up",
        "record": record(),
        "published": published(),
        "release": {
            "outlook": "new_period",
            "next_quarter_change": -4.25,
            "eps_basis": "neither",
        },
        "eps_pair_basis": "same",
        "eps_pair_not_shown": None,
        **changes,
    }


def listing(*calls: dict, unreadable: int = 0) -> dict:
    return {
        "group": "validation",
        "industries": [
            {"industry": "semiconductors", "companies": 25, "unread": 24, "unannounced": []},
            {"industry": "software", "companies": 25, "unread": 25, "unannounced": []},
        ],
        "flag_score": 2,
        "weights": {"guidance_cut": 3, "customer_delay": 2},
        "unreadable": unreadable,
        "held": [],
        "calls": list(calls),
    }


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
    assert "1 of 50 companies have their newest call read" in shown
    assert not page.warning
    assert "2027Q2 · Announced 2026-11-17 · Caution score 0" in [e.label for e in page.expander]


def show_own(api, **changes) -> AppTest:
    own = call(**changes)
    api.serve("/signals/calls", listing(own))
    api.serve("/signals/calls/NVDA", [own])
    return open_page(SIGNALS)


def test_a_call_is_shown_with_its_published_numbers(api):
    shown = words(show_own(api))

    assert (
        "**Earnings per share:** 1.10, above the estimate of 1.00, both on the company's" in shown
    )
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


@pytest.mark.parametrize(
    ("basis", "why"),
    [
        ("different", "The two are on different bases, so they are not compared"),
        ("not_shown", "Whether the two are on one basis is not shown, so they are not compared"),
        (None, "Whether the two are on one basis is not shown, so they are not compared"),
    ],
)
@pytest.mark.parametrize("reported", ["1.10", "1.00", "0.90"])
def test_two_figures_that_are_not_on_one_basis_are_never_compared(api, reported, basis, why):
    eps = {"reported": reported, "estimated": "1.00"}

    shown = words(show_own(api, published=published(eps=eps), eps_pair_basis=basis))

    assert f"**Earnings per share:** {reported}; the estimate is 1.00. {why}" in shown
    for word in ("above the est", "below the est", "as estimated"):
        assert word not in shown


def test_every_reason_a_basis_is_not_shown_has_words(monkeypatch):
    monkeypatch.syspath_prepend(APP.parent)
    assert {*importlib.import_module("signals_page").WHY_NOT_SHOWN} == {*NotShown}


def test_a_basis_that_is_not_shown_has_its_reason_beside_it(api):
    changes = {"eps_pair_basis": "not_shown", "eps_pair_not_shown": "before_not_read"}

    shown = words(show_own(api, **changes))

    assert (
        "so they are not compared: the release of the quarter before has no current reading"
    ) in shown


def test_published_numbers_that_are_missing_are_not_known(api):
    nothing = dict.fromkeys(published()) | {"reported_earlier": False}
    page = show_own(api, had_release=False, release_guidance="none", published=nothing)

    shown = words(page)
    for name in (
        "Earnings per share",
        "Outlook in the release",
        "Share's reaction",
        "Entry day",
        "Trading cost",
    ):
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
    assert "No call is stored here yet" in page.info[0].value
    assert "0 of 25 companies" in words(page)
    assert "signals-update" in words(page)


def test_readings_in_an_older_format_are_counted_with_the_command_to_run(api):
    api.serve("/signals/calls", listing(call(), unreadable=3))
    api.serve("/signals/calls/NVDA", [call()])

    shown = words(open_page(SIGNALS))

    assert "3 readings were made in an older format; run `signals-read --redo`" in shown


def test_older_readings_behind_a_newer_one_name_no_company(api):
    api.serve("/signals/calls", listing(call(), unreadable=1))
    api.serve("/signals/calls/NVDA", [call()])

    page = open_page(SIGNALS)

    assert page.warning[0].value == (
        "1 reading was made in an older format; run `signals-read --redo`."
    )


def test_the_watch_group_is_marked_as_not_validated(api):
    api.serve("/signals/calls", listing(call()))
    api.serve("/signals/calls/NVDA", [call()])

    page = open_page(SIGNALS)
    page.button_group[0].set_value("watch").run()

    assert not page.exception
    assert "not validated" in page.warning[0].value
    # A share's reaction is shown below it, so it must not say that no price was looked at.
    assert "have not been tested against later share prices" in page.warning[0].value
    assert "/signals/calls?group=watch&position_usd=1000000" in api.requests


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


@pytest.mark.parametrize(
    ("changes", "said"),
    [
        ({"overwrote_an_earlier_one": True}, "the time it was made is lost"),
        ({"standing": "other_instructions"}, "This reading is outdated"),
    ],
)
def test_a_reading_with_a_history_says_so(api, changes, said):
    assert said in words(show_own(api, record=record(**changes)))


def test_the_only_reading_of_a_call_has_no_history(api):
    shown = words(show_own(api))

    assert "outdated" not in shown
    assert "overwritten" not in shown


def test_a_comparison_says_how_many_peers_lack_a_price(api):
    lacking = words(show_own(api, published=published(peers_with_prices=48, peers=55)))
    assert "-12.00% against 48 of its 55 peers, the others lack a price" in lacking

    complete = words(show_own(api, published=published(peers_with_prices=55, peers=55)))
    assert "-12.00% against its peers" in complete
