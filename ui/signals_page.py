"""Which warnings management gave on the latest earnings calls, with the words behind each."""

import textwrap
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import streamlit as st
from api_client import ApiFailed, NothingYet, fetch, plain, sentence

GROUPS = {"validation": "Validation group", "watch": "Watch group"}
SOURCES = {
    "call": "This call",
    "previous_call": "Previous call",
    "release": "Earnings release",
}
INDUSTRIES = {"evtol": "eVTOL"}
# A quote is one or two sentences; anything longer is cut, so no transcript is ever shown.
MAX_QUOTE_LENGTH = 320
ALL = "All industries"


@dataclass(frozen=True)
class Signal:
    kind: str
    new_in_call: bool
    explanation: str
    evidence: list[tuple[str, str]]


@dataclass(frozen=True)
class Call:
    ticker: str
    name: str
    industry: str
    fiscal_quarter: str
    announced: str
    score: int
    flagged: bool
    signals: list[Signal]
    had_previous_call: bool
    had_release: bool
    # The newest announced fiscal quarter and its date, when that one is not read yet.
    newer_unread: tuple[str, str] | None

    @property
    def new_signals(self) -> str:
        return ", ".join(readable(s.kind) for s in self.signals if s.new_in_call) or "None"


@dataclass(frozen=True)
class Industry:
    name: str
    companies: int
    unread: int


@dataclass(frozen=True)
class Listing:
    calls: list[Call]
    industries: list[Industry]
    flag_score: int
    weights: dict[str, int]
    unreadable: int
    newest_unreadable: list[str]


def readable(name: str) -> str:
    return INDUSTRIES.get(name) or name.replace("_", " ").capitalize()


def announced_on(announced_at: str | None) -> str:
    """The announcement's date where the shares trade; a UTC date can be a day later."""
    if announced_at is None:
        return "Unknown"
    return f"{datetime.fromisoformat(announced_at).astimezone(ZoneInfo('America/New_York')):%F}"


def parse_call(body: dict[str, Any]) -> Call:
    # Only the list has it: a Company's own calls leave it out.
    newer = body.get("newer_unread")
    return Call(
        ticker=str(body["ticker"]),
        name=str(body["name"]),
        industry=str(body["industry"]),
        fiscal_quarter=str(body["fiscal_quarter"]),
        announced=announced_on(body["announced_at"]),
        score=int(body["caution_score"]),
        flagged=bool(body["flagged"]),
        signals=[
            Signal(
                kind=str(signal["kind"]),
                new_in_call=bool(signal["new_in_call"]),
                explanation=str(signal["explanation"]),
                evidence=[(str(e["source"]), str(e["quote"])) for e in signal["evidence"]],
            )
            for signal in body["signals"]
        ],
        had_previous_call=bool(body["had_previous_call"]),
        had_release=bool(body["had_release"]),
        newer_unread=newer and (str(newer["fiscal_quarter"]), announced_on(newer["announced_at"])),
    )


def parse_listing(body: dict[str, Any]) -> Listing:
    return Listing(
        calls=[parse_call(call) for call in body["calls"]],
        industries=[
            Industry(str(i["industry"]), int(i["companies"]), int(i["unread"]))
            for i in body["industries"]
        ],
        flag_score=int(body["flag_score"]),
        weights={str(kind): int(weight) for kind, weight in body["weights"].items()},
        unreadable=int(body["unreadable"]),
        newest_unreadable=[str(ticker) for ticker in body["newest_unreadable"]],
    )


def explain_score(listing: Listing) -> None:
    st.markdown(
        "The caution score adds up the warnings management gave in the call that were in "
        "neither the earnings release nor the previous call. Kinds of warning weigh "
        "differently: a guidance cut counts most. It is not a price forecast and not "
        "investment advice."
    )
    with st.expander("How the score is made"):
        weights = ", ".join(f"{readable(k).lower()} {w}" for k, w in listing.weights.items())
        st.markdown(
            "A model reads each call and quotes the words behind every signal. It never sees a "
            "price and never gives a score. A fixed formula adds one weight for each kind of "
            f"signal that is new in the call: {weights}. A company is flagged at "
            f"{listing.flag_score} or more."
        )


def show_signal(signal: Signal) -> None:
    status = "New in the call" if signal.new_in_call else "Already known, not counted"
    with st.container(border=True):
        st.markdown(f"**{readable(signal.kind)}** · {status}")
        # st.text, not Markdown: a model's words and a quote are shown exactly as written.
        st.text(signal.explanation)
        for source, quote in signal.evidence:
            short = textwrap.shorten(quote, MAX_QUOTE_LENGTH, placeholder=" … (shortened)")
            st.caption(f"{SOURCES.get(source, readable(source))}, word for word:")
            st.text(f"“{short}”")


def show_call(call: Call) -> None:
    missing = [
        text
        for text, had in (
            ("previous call", call.had_previous_call),
            ("earnings release", call.had_release),
        )
        if not had
    ]
    if missing:
        st.caption(
            f"Read without the {' or the '.join(missing)}, so “new in the call” is less certain."
        )
    if not call.signals:
        st.markdown("No warning was found in this call.")
    for signal in call.signals:
        show_signal(signal)


def summary(call: Call) -> str:
    flag = " · Flagged" if call.flagged else ""
    return f"{call.fiscal_quarter} · Announced {call.announced} · Caution score {call.score}{flag}"


def show_company(listed: Call) -> None:
    calls = fetch(
        f"/signals/calls/{listed.ticker}", lambda body: [parse_call(call) for call in body]
    )
    if not calls:
        st.info("No call of this company has been read yet.")
        return
    latest, *earlier = calls
    st.subheader(plain(f"{latest.name} ({latest.ticker})"), anchor=False)
    if listed.newer_unread is not None:
        quarter, announced = listed.newer_unread
        st.warning(
            f"{quarter} was announced on {announced} and is not read yet. The reading below is of "
            f"an older fiscal quarter, {latest.fiscal_quarter}."
        )
    st.caption(summary(latest))
    show_call(latest)
    st.markdown("#### Earlier fiscal quarters")
    if not earlier:
        st.caption("No earlier call has been read.")
    for call in earlier:
        with st.expander(summary(call)):
            show_call(call)


def show_progress(industries: list[Industry]) -> None:
    companies = sum(industry.companies for industry in industries)
    if unread := sum(industry.unread for industry in industries):
        st.caption(
            f"{companies - unread} of {companies} companies have a read call. For the other "
            f"{unread}, run `signals-ingest-announcements`, `signals-ingest-calls`, then "
            "`signals-read`."
        )
    else:
        st.caption(f"All {companies} companies have a read call.")


def show_list(calls: list[Call]) -> None:
    if late := sum(call.newer_unread is not None for call in calls):
        have = "has" if late == 1 else "have"
        st.caption(
            f"{late} of the companies below {have} a newer announced fiscal quarter that is not "
            "read yet, so an older one is listed. See the column “Not read yet”."
        )
    st.dataframe(
        [
            {
                "Company": f"{call.ticker} · {call.name}",
                "Score": call.score,
                "Flagged": "Yes" if call.flagged else "No",
                "Fiscal quarter": call.fiscal_quarter,
                "Announced": call.announced,
                **(
                    {"Not read yet": call.newer_unread[0] if call.newer_unread else ""}
                    if late
                    else {}
                ),
                "New signals": call.new_signals,
            }
            for call in calls
        ],
        hide_index=True,
        width="stretch",
        column_config={"Company": st.column_config.Column(pinned=True)},
    )


def show_page() -> None:
    group = st.segmented_control(
        "Group", list(GROUPS), format_func=GROUPS.__getitem__, default="validation", required=True
    )
    if group == "watch":
        st.warning(
            "Signals for the watch group are not validated. Nothing here has been measured "
            "against share prices, and the validation page does not cover these companies."
        )
    listing = fetch("/signals/calls", parse_listing, group=group)
    explain_score(listing)

    names = [industry.name for industry in listing.industries]
    # Keyed by group: each group has its own industries.
    chosen = st.selectbox("Industry", [ALL, *names], format_func=readable, key=f"industry-{group}")
    show_progress([i for i in listing.industries if chosen in (ALL, i.name)])
    if listing.unreadable:
        count = listing.unreadable
        readings = "1 reading was" if count == 1 else f"{count} readings were"
        message = f"{readings} made in an older format; run `signals-read --redo`."
        if listing.newest_unreadable:
            message += (
                " For these companies the newest reading is one of them, so the latest "
                f"fiscal quarter is missing here: {', '.join(listing.newest_unreadable)}."
            )
        st.warning(message)
    calls = [call for call in listing.calls if chosen in (ALL, call.industry)]
    if not calls:
        st.info("No call has been read here yet.")
        return
    show_list(calls)

    listed = {call.ticker: call for call in calls}
    ticker = st.selectbox(
        "Company to look at", list(listed), format_func=lambda t: f"{t} · {listed[t].name}"
    )
    show_company(listed[ticker])


st.title("Earnings signals")
st.caption("Warnings from management on the latest earnings calls, with the words behind them.")
try:
    show_page()
except NothingYet as nothing:
    st.info(sentence(str(nothing)))
except ApiFailed as failure:
    st.error(sentence(str(failure)))
