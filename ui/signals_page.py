"""Which warnings management gave on the latest earnings calls, with the words behind each."""

import textwrap
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import streamlit as st
from api_client import ApiFailed, NothingYet, fetch, plain, sentence
from listed_calls import (
    READ,
    TAIWAN,
    Hold,
    ListedCall,
    Published,
    Record,
    day_of,
    in_new_york,
    parse_doubt,
    parse_hold,
    parse_listed_call,
    parse_published,
    parse_record,
    readable,
    show_list,
)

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
# What an unread call waits for, and what to run.
NEXT_STEPS = {
    "ready_to_read": "Its transcript is stored. `uv run signals-update` reads it.",
    "waiting_for_previous_transcript": "It waits for the transcript or the announcement of the "
    "previous fiscal quarter, which shows what is new in this one. `uv run signals-update` looks "
    "for it.",
    "not_asked_yet": "Its transcript has not been asked for yet: the source answers only 25 "
    "requests a day. `uv run signals-update` asks for it when its turn comes.",
    "waiting_for_transcript": "It waits for its transcript. `uv run signals-update` asks for it "
    "and reads the call once it is there.",
    "no_transcript_expected": "No transcript is expected any more: the source is not asked again "
    "after at least two empty answers, the last of them 30 days or more after the announcement.",
    "held_transcript": "{held} `uv run signals-update` asks the source for the right one.",
    "held_for_good": "{held} The source kept sending such a one and is not asked again, so this "
    "call cannot be read.",
    "transcript_not_checked": "Its transcript is stored but not checked yet, so it is not used. "
    "`uv run signals-update` checks it.",
    "held_previous_transcript": "This call was read with a held transcript as the previous call, "
    "so its score is not shown. {held} `uv run signals-update` reads the call again.",
    "left_out": "It is left out of the usual reading, because it is too old for the validation or "
    "its previous call is no longer fetched. `uv run signals-read {ticker} --quarter {quarter}` "
    "reads it if its transcript is stored.",
    "older_format": "It was read, but the reading is stored in an older format. "
    "`uv run signals-read --redo` reads it again.",
}
SAME_BASIS = "same"
# As in web/src/lead/releaseWords.ts.
NOT_ONE_BASIS = {
    "different": "The two are on different bases, so they are not compared",
    "not_shown": "Whether the two are on one basis is not shown, so they are not compared",
}
# Why the basis is not shown, to stand after a colon. As in web/src/lead/releaseWords.ts.
WHY_NOT_SHOWN = {
    "release_not_read": "the release of this quarter has no current reading",
    "before_not_read": "the release of the quarter before has no current reading",
    "no_non_gaap_eps": "no non-GAAP figure is known from the release",
    "no_outlook": "no non-GAAP outlook is known from the release of the quarter before",
    "reported_not_settled": "the release does not tell which of its figures the reported one is",
    "may_be_split": "the shares were split since the quarter before, or the prices do not tell",
    "estimate_away": "the estimate is too far from the company's own outlook to tell",
    "neither": "neither is on the company's non-GAAP basis",
}
# A quote is one or two sentences; anything longer is cut, so no transcript is ever shown.
MAX_QUOTE_LENGTH = 320
ALL = "All industries"
MIN_POSITION, DEFAULT_POSITION, MAX_POSITION = 10_000, 1_000_000, 10_000_000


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
class Call:
    """A read call, with the words behind its signals."""

    ticker: str
    name: str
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
    record: Record
    # What speaks against its transcript, which is used all the same.
    doubt: str | None
    published: Published
    eps_pair_basis: str | None
    eps_pair_not_shown: str | None


@dataclass(frozen=True)
class Industry:
    name: str
    companies: int
    unread: int
    unannounced: list[str]


@dataclass(frozen=True)
class Listing:
    calls: list[ListedCall]
    industries: list[Industry]
    flag_score: int
    weights: dict[str, int]
    unreadable: int
    # Of any quarter, by ticker.
    held: list[tuple[str, Hold]]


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


def parse_call(body: dict[str, Any]) -> Call:
    return Call(
        ticker=str(body["ticker"]),
        name=str(body["name"]),
        fiscal_quarter=str(body["fiscal_quarter"]),
        announced=day_of(in_new_york(body["announced_at"])),
        score=int(body["caution_score"]),
        flagged=bool(body["flagged"]),
        signals=[parse_signal(signal) for signal in body["signals"]],
        had_previous_call=bool(body["had_previous_call"]),
        had_release=bool(body["had_release"]),
        release_guidance=str(body["release_guidance"]),
        earlier_outlook_asked=bool(body["earlier_outlook_asked"]),
        record=parse_record(body["record"]),
        doubt=parse_doubt(body["doubt"]),
        published=parse_published(body["published"]),
        eps_pair_basis=body.get("eps_pair_basis"),
        eps_pair_not_shown=body.get("eps_pair_not_shown"),
    )


def parse_listing(body: dict[str, Any]) -> Listing:
    return Listing(
        calls=[parse_listed_call(call) for call in body["calls"]],
        industries=[
            Industry(
                name=str(i["industry"]),
                companies=int(i["companies"]),
                unread=int(i["unread"]),
                unannounced=[str(ticker) for ticker in i["unannounced"]],
            )
            for i in body["industries"]
        ],
        flag_score=int(body["flag_score"]),
        weights={str(kind): int(weight) for kind, weight in body["weights"].items()},
        unreadable=int(body["unreadable"]),
        held=[
            (str(call["ticker"]), hold)
            for call in body["held"]
            if (hold := parse_hold(call["hold"])) is not None
        ],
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


def eps_in_words(
    eps: tuple[Decimal, Decimal] | None, pair_basis: str | None, not_shown: str | None
) -> str:
    """Above or below only when both figures are shown to be on one basis."""
    if eps is None:
        return "not known"
    reported, estimated = eps
    if pair_basis != SAME_BASIS:
        # An API from before the basis was told gives none.
        why = NOT_ONE_BASIS[pair_basis or "not_shown"]
        if not_shown is not None:
            why += f": {WHY_NOT_SHOWN[not_shown]}"
        return f"{reported}; the estimate is {estimated}. {why}"
    if reported == estimated:
        return f"{reported}, as estimated, both on the company's non-GAAP basis"
    side = "above" if reported > estimated else "below"
    return f"{reported}, {side} the estimate of {estimated}, both on the company's non-GAAP basis"


def reaction_in_words(numbers: Published) -> str:
    if numbers.doubtful_price_on:
        return f"not known: the stored price of {numbers.doubtful_price_on} looks wrong"
    if numbers.reaction is None:
        # Without an entry day there is no close to wait for.
        return (
            "not known until the entry day's close is stored" if numbers.entry_day else "not known"
        )
    peers = (
        "not known against its peers, fewer than 5 peers with prices"
        if numbers.against_peers is None
        else f"{numbers.against_peers:+.2f}% against {numbers.peers_in_words}"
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


def deadline_in_words(numbers: Published) -> str:
    if numbers.deadline is None:
        return "not known"
    taiwan = numbers.deadline.astimezone(TAIWAN)
    passed = " (passed)" if numbers.deadline <= datetime.now(UTC) else ""
    return f"{numbers.deadline:%F %H:%M} US Eastern, {taiwan:%F %H:%M} Taiwan{passed}"


def cost_in_words(numbers: Published, position_usd: int) -> str:
    cost = numbers.trading_cost
    if cost is None:
        return "not known"
    return (
        f"{cost.percent:.2f}% for USD {position_usd:,}, which is {cost.share_of_volume:.1f}% of "
        "the median daily volume"
    )


def show_published(
    numbers: Published,
    position_usd: int,
    outlook: str | None,
    pair_basis: str | None,
    not_shown: str | None,
) -> None:
    """The numbers around a call; `outlook` is None when its release has not been read, and
    `pair_basis` and `not_shown` as the API's `eps_pair_basis` and `eps_pair_not_shown`."""
    lines = [
        f"- **Earnings per share:** {eps_in_words(numbers.eps, pair_basis, not_shown)}",
        *([] if outlook is None else [f"- **Outlook in the release:** {outlook}"]),
        f"- **Share's reaction:** {reaction_in_words(numbers)}",
        "- **Entry day:** "
        + (f"{numbers.entry_day}, at the close" if numbers.entry_day else "not known"),
        f"- **Deadline to be read in time:** {deadline_in_words(numbers)}",
        f"- **Trading cost:** {cost_in_words(numbers, position_usd)}",
    ]
    st.markdown("\n".join(lines))


def show_doubt(doubt: str | None) -> None:
    if doubt is not None:
        st.warning(f"Look at the transcript. It is used, but {doubt}.")


def show_call(call: Call, position_usd: int) -> None:
    show_doubt(call.doubt)
    guidance = GUIDANCE.get(call.release_guidance, call.release_guidance)
    outlook = guidance if call.had_release else "not known"
    show_published(
        call.published, position_usd, outlook, call.eps_pair_basis, call.eps_pair_not_shown
    )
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
    if call.record.standing != "counts":
        st.caption(
            "This reading is outdated: it is shown until the call is read again, and is not "
            "measured."
        )
    if call.record.overwrote_an_earlier_one:
        st.caption(
            "An earlier reading of this call was overwritten before 25 December 2026, and the "
            "time it was made is lost."
        )
    if not call.signals:
        st.markdown("No warning was found in this call.")
    for signal in call.signals:
        show_signal(signal, earlier_outlook_asked=call.earlier_outlook_asked)


def summary(call: Call) -> str:
    flag = " · Flagged" if call.flagged else ""
    return f"{call.fiscal_quarter} · Announced {call.announced} · Caution score {call.score}{flag}"


def held_sentence(hold: Hold) -> str:
    return f"The transcript of {hold.fiscal_quarter} is held: {hold.in_words}."


def show_unread(listed: ListedCall, position_usd: int) -> None:
    st.caption(f"{listed.fiscal_quarter} · Announced {day_of(listed.announced_at)} · No score yet")
    show_doubt(listed.doubt)
    st.info(
        NEXT_STEPS.get(listed.state, readable(listed.state)).format(
            ticker=listed.ticker,
            quarter=listed.fiscal_quarter,
            held="" if listed.hold is None else held_sentence(listed.hold),
        )
    )
    previous = "not known" if listed.previous_score is None else listed.previous_score
    st.markdown(f"- **Previous caution score:** {previous}")
    show_published(
        listed.published, position_usd, None, listed.eps_pair_basis, listed.eps_pair_not_shown
    )


def show_company(listed: ListedCall, held: list[Hold], position_usd: int) -> None:
    st.subheader(plain(f"{listed.name} ({listed.ticker})"), anchor=False)
    if listed.state != READ:
        show_unread(listed, position_usd)
    calls = fetch(
        f"/signals/calls/{listed.ticker}",
        lambda body: [parse_call(call) for call in body],
        position_usd=str(position_usd),
    )
    if listed.state == READ and calls:
        latest, *calls = calls
        st.caption(summary(latest))
        show_call(latest, position_usd)
    st.markdown("#### Earlier fiscal quarters")
    if not calls:
        st.caption("No earlier call has been read.")
    for call in calls:
        with st.expander(summary(call)):
            show_call(call, position_usd)
    for hold in held:
        if hold.fiscal_quarter != listed.fiscal_quarter:
            st.markdown(f"{hold.fiscal_quarter} · No score. {held_sentence(hold)}")


def show_progress(industries: list[Industry]) -> None:
    companies = sum(industry.companies for industry in industries)
    if unread := sum(industry.unread for industry in industries):
        st.caption(
            f"{companies - unread} of {companies} companies have their newest call read. "
            "`uv run signals-update` fetches what the others wait for and reads those that are "
            "ready."
        )
    else:
        st.caption(f"All {companies} companies have their newest call read.")


def filtered(calls: list[ListedCall]) -> list[ListedCall]:
    since = st.date_input("Announced on or after", value=None, format="YYYY-MM-DD")
    if since is not None:
        calls = [c for c in calls if c.announced_at is not None and c.announced_at.date() >= since]
    if st.toggle("Only calls that are not read yet"):
        calls = [call for call in calls if call.is_unread]
    return calls


def choose_company(calls: list[ListedCall]) -> ListedCall:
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
    return listed[ticker]


def show_page() -> None:
    group = st.segmented_control(
        "Group", list(GROUPS), format_func=GROUPS.__getitem__, default="validation", required=True
    )
    if group == "watch":
        st.warning(
            "Signals for the watch group are not validated. These signals have not been tested "
            "against later share prices, and the validation page does not cover these companies."
        )
    position_usd = st.number_input(
        "Position in USD, for the trading cost",
        min_value=MIN_POSITION,
        max_value=MAX_POSITION,
        value=DEFAULT_POSITION,
        step=10_000,
    )
    listing = fetch("/signals/calls", parse_listing, group=group, position_usd=str(position_usd))
    explain_score(listing)

    names = [industry.name for industry in listing.industries]
    # Keyed by group: each group has its own industries.
    chosen = st.selectbox("Industry", [ALL, *names], format_func=readable, key=f"industry-{group}")
    industries = [i for i in listing.industries if chosen in (ALL, i.name)]
    show_progress(industries)
    if listing.unreadable:
        count = listing.unreadable
        readings = "1 reading was" if count == 1 else f"{count} readings were"
        st.warning(f"{readings} made in an older format; run `signals-read --redo`.")
    calls = [call for call in listing.calls if chosen in (ALL, call.industry)]
    if not calls:
        st.info("No call is stored here yet.")
    elif calls := filtered(calls):
        show_list(calls, group, position_usd)
    else:
        st.info("No call here matches the filters.")
    if unannounced := [ticker for industry in industries for ticker in industry.unannounced]:
        st.caption(
            f"No announcement is stored for {', '.join(unannounced)}. "
            "`uv run signals-update` looks for new ones."
        )
    if listing.held:
        named = "; ".join(
            f"{t} {hold.fiscal_quarter} ({hold.in_words})" for t, hold in listing.held
        )
        st.caption(f"Held transcripts, which are never used: {named}.")
    if calls:
        listed = choose_company(calls)
        held = [hold for ticker, hold in listing.held if ticker == listed.ticker]
        show_company(listed, held, position_usd)
    elif "company" in st.session_state:
        # Set again, or Streamlit forgets the choice while its list is not shown.
        st.session_state["company"] = st.session_state["company"]


st.title("Earnings signals")
st.caption("Warnings from management on the latest earnings calls, with the words behind them.")
try:
    show_page()
except NothingYet as nothing:
    st.info(sentence(str(nothing)))
except ApiFailed as failure:
    st.error(sentence(str(failure)))
