"""The list of the signals page: each company's newest call, read or not, as a table and as a
CSV file."""

import csv
import io
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import streamlit as st

EASTERN = ZoneInfo("America/New_York")
TAIWAN = ZoneInfo("Asia/Taipei")
INDUSTRIES = {"evtol": "eVTOL"}
UNKNOWN = "Unknown"
NOT_THERE = "–"
NOT_KNOWN = "not_known"

READ, OLDER_FORMAT = "read", "older_format"
STATES = {
    READ: "Read",
    "ready_to_read": "Ready to read",
    "waiting_for_previous_transcript": "Waits for the previous transcript",
    "not_asked_yet": "Transcript not asked for yet",
    "waiting_for_transcript": "Waits for its transcript",
    "no_transcript_expected": "No transcript expected",
    "held_transcript": "Held transcript",
    "held_for_good": "Held transcript",
    "transcript_not_checked": "Transcript not checked yet",
    "held_previous_transcript": "Score not shown: the previous call's transcript is held",
    "left_out": "Left out",
    OLDER_FORMAT: "Older format",
}


@dataclass(frozen=True)
class TradingCost:
    percent: float
    share_of_volume: float


@dataclass(frozen=True)
class Published:
    """The numbers around a call; None where the API has none."""

    eps: tuple[Decimal, Decimal] | None
    reaction_from: str | None
    entry_day: str | None
    deadline: datetime | None
    reaction: float | None
    against_peers: float | None
    # How many peers that is against, and how many there are.
    peers_with_prices: int | None
    peers: int | None
    reported_earlier: bool
    trading_cost: TradingCost | None
    # Only for a Watch Group call without a comparison with its Peers, and never one with Peers.
    against_watch_group: float | None
    reaction_days: int | None
    opening_gap: float | None
    # Why there is no reaction, when a stored price looks wrong.
    doubtful_price_on: str | None = None

    @property
    def peers_in_words(self) -> str:
        used, peers = self.peers_with_prices, self.peers
        if used is None or peers is None or used == peers:
            return "its peers"
        return f"{used} of its {peers} peers, the others lack a price"


NOT_COMPARED = {
    "scope_changed": "not compared: it differs by more than 40%, so the scope has probably "
    "changed, for example by a merger",
}


@dataclass(frozen=True)
class Record:
    """How the reading shown stands among all that were made of its call."""

    standing: str
    readings_made: int
    migrated: bool
    overwrote_an_earlier_one: bool


@dataclass(frozen=True)
class Reading:
    """What the list shows of a read call."""

    score: int
    flagged: bool
    new_kinds: list[str]
    known_kinds: list[str]
    read_at: datetime
    # False for a backtest; None when the deadline is not known.
    in_time: bool | None
    model: str
    instructions_hash: str
    # What it was read with; False for a text that was missing then.
    had_previous_call: bool
    had_release: bool
    record: Record


@dataclass(frozen=True)
class Release:
    """What the Release Reading says; None for what is not known."""

    outlook: str | None
    next_quarter_change: float | None
    # Why there is none although both figures are known.
    next_quarter_not_compared: str | None
    eps_basis: str | None


@dataclass(frozen=True)
class Hold:
    """Why a transcript is held, so that a call has no score."""

    fiscal_quarter: str
    what: str
    why: str

    @property
    def in_words(self) -> str:
        return f"{self.what}, as {self.why}"


@dataclass(frozen=True)
class ListedCall:
    ticker: str
    name: str
    industry: str
    fiscal_quarter: str
    # Where the shares trade; None for a read call without a stored announcement.
    announced_at: datetime | None
    state: str
    # The transcript that keeps the call from having a score, if one does.
    hold: Hold | None
    # What speaks against its transcript, which is used all the same.
    doubt: str | None
    # None unless the state is READ.
    reading: Reading | None
    # None when the previous fiscal quarter is not read.
    previous_score: int | None
    published: Published
    release: Release
    # Whether the two figures of `published.eps` are on one basis; None without them.
    eps_pair_basis: str | None
    # Why that is not shown; None otherwise.
    eps_pair_not_shown: str | None

    @property
    def is_unread(self) -> bool:
        return self.state not in (READ, OLDER_FORMAT)

    @property
    def state_in_words(self) -> str:
        if self.hold is not None and self.state in ("held_transcript", "held_for_good"):
            return f"Held: {self.hold.what}"
        return STATES.get(self.state, readable(self.state))


def readable(name: str) -> str:
    return INDUSTRIES.get(name) or name.replace("_", " ").capitalize()


def in_new_york(moment: str | None) -> datetime | None:
    return None if moment is None else datetime.fromisoformat(moment).astimezone(EASTERN)


def day_of(announced_at: datetime | None) -> str:
    """The announcement's date where the shares trade; a UTC date can be a day later."""
    return UNKNOWN if announced_at is None else f"{announced_at:%F}"


def parse_published(body: dict[str, Any]) -> Published:
    eps, cost = body["eps"], body["trading_cost"]
    return Published(
        eps=None if eps is None else (Decimal(eps["reported"]), Decimal(eps["estimated"])),
        reaction_from=body["reaction_from"],
        entry_day=body["entry_day"],
        deadline=in_new_york(body["deadline"]),
        reaction=body["reaction"],
        doubtful_price_on=body.get("doubtful_price_on"),
        against_peers=body["reaction_vs_peers"],
        peers_with_prices=body.get("peers_with_prices"),
        peers=body.get("peers"),
        reported_earlier=bool(body["reported_earlier"]),
        trading_cost=None
        if cost is None
        else TradingCost(float(cost["percent"]), float(cost["share_of_volume"])),
        against_watch_group=body["reaction_vs_watch_group"],
        reaction_days=body["reaction_days"],
        opening_gap=body["opening_gap"],
    )


def parse_hold(body: dict[str, Any] | None) -> Hold | None:
    if body is None:
        return None
    return Hold(str(body["fiscal_quarter"]), str(body["what"]), str(body["why"]))


def parse_doubt(body: dict[str, Any] | None) -> str | None:
    return None if body is None else f"{body['what']}, as {body['why']}"


def parse_record(body: dict[str, Any]) -> Record:
    return Record(
        standing=str(body["standing"]),
        readings_made=int(body["readings_made"]),
        migrated=bool(body["migrated"]),
        overwrote_an_earlier_one=bool(body["overwrote_an_earlier_one"]),
    )


def parse_reading(body: dict[str, Any]) -> Reading:
    def kinds(*, new: bool) -> list[str]:
        found = (str(s["kind"]) for s in body["signals"] if s["new_in_call"] is new)
        return list(dict.fromkeys(found))

    return Reading(
        score=int(body["caution_score"]),
        flagged=bool(body["flagged"]),
        new_kinds=kinds(new=True),
        known_kinds=kinds(new=False),
        read_at=datetime.fromisoformat(body["read_at"]).astimezone(EASTERN),
        in_time=body["in_time"],
        model=str(body["model"]),
        instructions_hash=str(body["instructions_hash"]),
        had_previous_call=bool(body["had_previous_call"]),
        had_release=bool(body["had_release"]),
        record=parse_record(body["record"]),
    )


def parse_release(body: dict[str, Any]) -> Release:
    def known(name: str) -> str | None:
        return None if body[name] == NOT_KNOWN else str(body[name])

    return Release(
        known("outlook"),
        body["next_quarter_change"],
        not_compared(body.get("next_quarter_not_compared")),
        known("eps_basis"),
    )


def not_compared(reason: str | None) -> str | None:
    """The reason in words, as in web/src/lead/releaseWords.ts."""
    return None if reason is None else NOT_COMPARED[reason]


def parse_listed_call(body: dict[str, Any]) -> ListedCall:
    return ListedCall(
        ticker=str(body["ticker"]),
        name=str(body["name"]),
        industry=str(body["industry"]),
        fiscal_quarter=str(body["fiscal_quarter"]),
        announced_at=in_new_york(body["announced_at"]),
        state=str(body["state"]),
        hold=parse_hold(body["hold"]),
        doubt=parse_doubt(body["doubt"]),
        reading=parse_reading(body) if body["state"] == READ else None,
        previous_score=body["previous_score"],
        published=parse_published(body["published"]),
        release=parse_release(body["release"]),
        eps_pair_basis=body.get("eps_pair_basis"),
        eps_pair_not_shown=body.get("eps_pair_not_shown"),
    )


def csv_row(call: ListedCall, position_usd: int) -> dict[str, object]:
    reading, numbers, release = call.reading, call.published, call.release
    record = None if reading is None else reading.record
    reported, estimated = numbers.eps or (None, None)
    cost = numbers.trading_cost
    return {
        "ticker": call.ticker,
        "name": call.name,
        "industry": call.industry,
        "fiscal_quarter": call.fiscal_quarter,
        "announced_at": call.announced_at and call.announced_at.isoformat(),
        "state": call.state,
        "caution_score": None if reading is None else reading.score,
        "flagged": None if reading is None else reading.flagged,
        "previous_score": call.previous_score,
        "new_signals": None if reading is None else " ".join(reading.new_kinds) or "none",
        "known_signals": None if reading is None else " ".join(reading.known_kinds) or "none",
        "reported_eps": reported,
        "estimated_eps": estimated,
        "reaction_from": numbers.reaction_from,
        "entry_day": numbers.entry_day,
        "deadline": numbers.deadline and numbers.deadline.isoformat(),
        "reaction_percent": numbers.reaction,
        "reaction_vs_peers_percent": numbers.against_peers,
        # Only the EPS result says when the results were reported.
        "reported_earlier": None if numbers.eps is None else numbers.reported_earlier,
        "position_usd": position_usd,
        "cost_percent": None if cost is None else cost.percent,
        "position_percent_of_volume": None if cost is None else cost.share_of_volume,
        "read_at": reading and reading.read_at.isoformat(),
        "in_time": None if reading is None else reading.in_time,
        "model": None if reading is None else reading.model,
        "instructions_hash": None if reading is None else reading.instructions_hash,
        "reaction_days": numbers.reaction_days,
        "opening_gap_percent": numbers.opening_gap,
        "reaction_vs_watch_group_percent": numbers.against_watch_group,
        "outlook": release.outlook,
        "next_quarter_change_percent": release.next_quarter_change,
        "next_quarter_not_compared": release.next_quarter_not_compared,
        "eps_basis": release.eps_basis,
        "eps_pair_basis": call.eps_pair_basis,
        "read_with_previous_call": None if reading is None else reading.had_previous_call,
        "read_with_release": None if reading is None else reading.had_release,
        "reading_standing": None if record is None else record.standing,
        "readings_made": None if record is None else record.readings_made,
        "made_by_a_version_keeping_one_reading": None if record is None else record.migrated,
        "overwrote_an_earlier_reading": (
            None if record is None else record.overwrote_an_earlier_one
        ),
        "held_transcript": (
            None if call.hold is None else f"{call.hold.fiscal_quarter}: {call.hold.in_words}"
        ),
    }


# A spreadsheet runs a text that starts like this as a formula, unless a ' stands before it.
FORMULA = re.compile(r"[=+\-@\t\r]")
NUMBER = re.compile(r"[+-]?[0-9]+(\.[0-9]+)?(e[+-]?[0-9]+)?", re.IGNORECASE)


def guarded(cell: object) -> object:
    """A text cell as a spreadsheet can safely open it; a number, also one kept as text, as it is.
    The same rule as in web/src/csv.ts."""
    if isinstance(cell, str) and FORMULA.match(cell) and not NUMBER.fullmatch(cell):
        return f"'{cell}"
    return cell


def as_csv(calls: list[ListedCall], position_usd: int) -> str:
    """Every column of every call: ISO dates, numbers without a unit or rounding, and an empty
    cell for what is not known."""
    rows = [csv_row(call, position_usd) for call in calls]
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=list(rows[0]) if rows else [], lineterminator="\n")
    writer.writeheader()
    writer.writerows({name: guarded(cell) for name, cell in row.items()} for row in rows)
    return text.getvalue()


def in_words(kinds: Iterable[str]) -> str:
    return ", ".join(readable(kind) for kind in kinds) or "None"


def table_row(call: ListedCall) -> dict[str, object]:
    reading, numbers = call.reading, call.published
    return {
        "Company": f"{call.ticker} · {call.name}",
        "Announced": day_of(call.announced_at),
        "State": call.state_in_words
        + ("" if reading is None or call.doubt is None else ", transcript in doubt"),
        "Score": None if reading is None else reading.score,
        "Previous score": NOT_THERE if call.previous_score is None else str(call.previous_score),
        "Flagged": NOT_THERE if reading is None else "Yes" if reading.flagged else "No",
        "New signals": NOT_THERE if reading is None else in_words(reading.new_kinds),
        "Known, not counted": NOT_THERE if reading is None else in_words(reading.known_kinds),
        "Reaction": numbers.reaction,
        "Against peers": numbers.against_peers,
        "Entry day": numbers.entry_day or NOT_THERE,
        "Cost": None if numbers.trading_cost is None else numbers.trading_cost.percent,
        "Fiscal quarter": call.fiscal_quarter,
    }


def show_list(calls: list[ListedCall], group: str, position_usd: int) -> None:
    st.caption(
        "Score “None”: the call has no reading to show yet, which does not mean that it is without "
        "warnings. “None” in another column of numbers: the entry day is not over, the "
        "industry has fewer than 5 peers with prices, or a price or volume is not stored. "
        "A reading is in time until the close of the entry day. The reaction and the trading "
        f"cost are in percent, the cost for buying and later selling USD {position_usd:,}. It is "
        "an estimate from the share's volatility and volume, and means little when the position "
        "is a large part of a day's volume."
    )
    percent = st.column_config.NumberColumn(format="%+.2f")
    st.dataframe(
        [table_row(call) for call in calls],
        hide_index=True,
        width="stretch",
        column_config={
            "Company": st.column_config.Column(pinned=True),
            "Score": st.column_config.NumberColumn(format="%d"),
            "Reaction": percent,
            "Against peers": percent,
            "Cost": st.column_config.NumberColumn(format="%.2f"),
        },
    )
    st.download_button(
        "Download this list as CSV",
        as_csv(calls, position_usd),
        file_name=f"earnings-signals-{group}.csv",
        mime="text/csv",
        icon=":material/download:",
        on_click="ignore",
    )
