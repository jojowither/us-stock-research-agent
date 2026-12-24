"""Which warnings management gave on the latest earnings calls, with the words behind each."""

import textwrap
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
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
GUIDANCE = {
    "raised": "raised",
    "maintained": "maintained",
    "lowered": "lowered",
    "none": "none. The release gives no outlook, or only a first one for a new period",
}
INDUSTRIES = {"evtol": "eVTOL"}
# A quote is one or two sentences; anything longer is cut, so no transcript is ever shown.
MAX_QUOTE_LENGTH = 320
ALL = "All industries"
UNKNOWN = "Unknown"


@dataclass(frozen=True)
class Quote:
    source: str
    words: str


@dataclass(frozen=True)
class Signal:
    kind: str
    new_in_call: bool
    explanation: str
    evidence: list[Quote]
    # What a guidance cut lowered, when the reading says so.
    lowered: str | None
    earlier_outlook: Quote | None


@dataclass(frozen=True)
class Published:
    """The numbers around a call; None where the API has none."""

    eps: tuple[Decimal, Decimal] | None
    reaction_from: str | None
    entry_day: str | None
    reaction: float | None
    against_peers: float | None
    reported_earlier: bool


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
    release_guidance: str
    # False for a reading from before this was asked.
    earlier_outlook_asked: bool
    # Only a Company's own calls have it, not the list.
    published: Published | None
    # Only the list has it; None there when that fiscal quarter is not read.
    previous_score: int | None
    # The newest announced fiscal quarter and its date, when that one is not read yet.
    newer_unread: tuple[str, str] | None

    @property
    def new_signals(self) -> str:
        return kinds(s for s in self.signals if s.new_in_call)

    @property
    def known_signals(self) -> str:
        return kinds(s for s in self.signals if not s.new_in_call)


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


def kinds(signals: Iterable[Signal]) -> str:
    return ", ".join(dict.fromkeys(readable(signal.kind) for signal in signals)) or "None"


def announced_on(announced_at: str | None) -> str:
    """The announcement's date where the shares trade; a UTC date can be a day later."""
    if announced_at is None:
        return UNKNOWN
    return f"{datetime.fromisoformat(announced_at).astimezone(ZoneInfo('America/New_York')):%F}"


def parse_quote(body: dict[str, Any]) -> Quote:
    return Quote(str(body["source"]), str(body["quote"]))


def parse_signal(body: dict[str, Any]) -> Signal:
    lowered, earlier = body["lowered"], body["earlier_outlook"]
    return Signal(
        kind=str(body["kind"]),
        new_in_call=bool(body["new_in_call"]),
        explanation=str(body["explanation"]),
        evidence=[parse_quote(quote) for quote in body["evidence"]],
        lowered=None if lowered is None else str(lowered),
        earlier_outlook=None if earlier is None else parse_quote(earlier),
    )


def parse_published(body: dict[str, Any]) -> Published:
    eps = body["eps"]
    return Published(
        eps=None if eps is None else (Decimal(eps["reported"]), Decimal(eps["estimated"])),
        reaction_from=body["reaction_from"],
        entry_day=body["entry_day"],
        reaction=body["reaction"],
        against_peers=body["reaction_vs_peers"],
        reported_earlier=bool(body.get("reported_earlier")),
    )


def parse_call(body: dict[str, Any]) -> Call:
    # The list and a Company's own calls each leave out what only the other has.
    newer, published = body.get("newer_unread"), body.get("published")
    return Call(
        ticker=str(body["ticker"]),
        name=str(body["name"]),
        industry=str(body["industry"]),
        fiscal_quarter=str(body["fiscal_quarter"]),
        announced=announced_on(body["announced_at"]),
        score=int(body["caution_score"]),
        flagged=bool(body["flagged"]),
        signals=[parse_signal(signal) for signal in body["signals"]],
        had_previous_call=bool(body["had_previous_call"]),
        had_release=bool(body["had_release"]),
        release_guidance=str(body["release_guidance"]),
        earlier_outlook_asked=bool(body["earlier_outlook_asked"]),
        published=published and parse_published(published),
        previous_score=body.get("previous_score"),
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


def show_quote(quote: Quote, title: str = "") -> None:
    short = textwrap.shorten(quote.words, MAX_QUOTE_LENGTH, placeholder=" … (shortened)")
    st.caption(f"{title}{SOURCES.get(quote.source, readable(quote.source))}, word for word:")
    # st.text, not Markdown: a model's words and a quote are shown exactly as written.
    st.text(f"“{short}”")


def show_signal(signal: Signal, *, earlier_outlook_asked: bool) -> None:
    status = "New in the call" if signal.new_in_call else "Already known, not counted"
    lowered = f" · Lowered: {readable(signal.lowered).lower()}" if signal.lowered else ""
    with st.container(border=True):
        st.markdown(f"**{readable(signal.kind)}**{lowered} · {status}")
        st.text(signal.explanation)
        if signal.earlier_outlook is not None:
            earlier, now = st.columns(2)
            with earlier:
                show_quote(signal.earlier_outlook, "Earlier outlook. ")
            with now:
                for quote in signal.evidence:
                    show_quote(quote, "New outlook. ")
            return
        if signal.kind == "guidance_cut" and signal.new_in_call and earlier_outlook_asked:
            st.caption("Earlier outlook not found.")
        for quote in signal.evidence:
            show_quote(quote)


def eps_in_words(eps: tuple[Decimal, Decimal] | None) -> str:
    if eps is None:
        return "not known"
    reported, estimated = eps
    if reported == estimated:
        return f"{reported}, as estimated"
    side = "above" if reported > estimated else "below"
    return f"{reported}, {side} the estimate of {estimated}"


def reaction_in_words(numbers: Published) -> str:
    if numbers.reaction is None:
        return "not known"
    peers = (
        "not known against its peers, fewer than 5 peers with prices"
        if numbers.against_peers is None
        else f"{numbers.against_peers:+.2f}% against its peers"
    )
    late = (
        ". The results were reported on an earlier day than the SEC accepted the release, so this "
        "may miss the first move"
        if numbers.reported_earlier
        else ""
    )
    return (
        f"{numbers.reaction:+.2f}%, {peers} (close of {numbers.reaction_from} to close of "
        f"{numbers.entry_day}){late}"
    )


def show_published(call: Call, numbers: Published) -> None:
    guidance = GUIDANCE.get(call.release_guidance, call.release_guidance)
    st.markdown(
        f"""
- **Earnings per share:** {eps_in_words(numbers.eps)}
- **Outlook in the release:** {guidance if call.had_release else "not known"}
- **Share's reaction:** {reaction_in_words(numbers)}
- **Entry day:** {f"{numbers.entry_day}, at the close" if numbers.entry_day else "not known"}
"""
    )


def show_call(call: Call) -> None:
    if call.published is not None:
        show_published(call, call.published)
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
        show_signal(signal, earlier_outlook_asked=call.earlier_outlook_asked)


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
                "Announced": call.announced,
                "Score": call.score,
                "Previous score": "–" if call.previous_score is None else str(call.previous_score),
                "Flagged": "Yes" if call.flagged else "No",
                "New signals": call.new_signals,
                "Known, not counted": call.known_signals,
                "Fiscal quarter": call.fiscal_quarter,
                **(
                    {"Not read yet": call.newer_unread[0] if call.newer_unread else ""}
                    if late
                    else {}
                ),
            }
            for call in calls
        ],
        hide_index=True,
        width="stretch",
        column_config={"Company": st.column_config.Column(pinned=True)},
    )


def announced_since(calls: list[Call], since: date) -> list[Call]:
    """The calls announced from `since` on; names the Companies whose newer one is not read."""
    recent = [call for call in calls if call.announced != UNKNOWN and call.announced >= f"{since}"]
    waiting = [
        call.ticker
        for call in calls
        if call not in recent
        and call.newer_unread is not None
        and call.newer_unread[1] >= f"{since}"
    ]
    if waiting:
        st.caption(f"Announced since {since} but not read yet: {', '.join(waiting)}.")
    return recent


def show_page() -> None:
    group = st.segmented_control(
        "Group", list(GROUPS), format_func=GROUPS.__getitem__, default="validation", required=True
    )
    if group == "watch":
        st.warning(
            "Signals for the watch group are not validated. These signals have not been tested "
            "against later share prices, and the validation page does not cover these companies."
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
    since = st.date_input("Announced on or after", value=None, format="YYYY-MM-DD")
    if since is not None:
        calls = announced_since(calls, since)
    if not calls:
        st.info(f"No call listed here was announced on or after {since}.")
        return
    show_list(calls)

    listed = {call.ticker: call for call in calls}
    # Set each time: Streamlit forgets the choice when the list of options changes.
    if (kept := st.session_state.get("company")) not in listed:
        kept = calls[0].ticker
    st.session_state["company"] = kept
    ticker = st.selectbox(
        "Company to look at",
        list(listed),
        format_func=lambda t: f"{t} · {listed[t].name}",
        key="company",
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
