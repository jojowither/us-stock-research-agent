"""The calls behind the validation's averages: a table, a CSV file and one call in detail."""

import csv
import io
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import streamlit as st
from listed_calls import not_compared

# Each rule as the report names it, and as `signals-validate` prints it.
RULES = {
    "baseline": "Published numbers",
    "baseline_plus_signals": "Numbers + signals",
    "signals_only": "Signals only",
}
# Two of the checks, and the calls' returns as each of them counts them.
WITHOUT_ANNOUNCING = "Without announcing peers"
BETA_ADJUSTED = "Adjusted for beta"
# Every kind of signal the API knows: each has its CSV columns, found or not.
SIGNAL_KINDS = (
    "guidance_cut",
    "cautious_tone",
    "customer_delay",
    "milestone_delay",
    "funding_pressure",
)


@dataclass(frozen=True)
class Horizon:
    trading_days: int
    exit_day: str
    own: float
    peers_mean: float
    relative: float


@dataclass(frozen=True)
class Peer:
    ticker: str
    percent: float
    announced: bool


@dataclass(frozen=True)
class Eps:
    """The outside source's pair."""

    reported: Decimal
    estimated: Decimal


@dataclass(frozen=True)
class EpsCondition:
    """The company's own figure against the outlook it gave one quarter before."""

    basis: str | None
    low: Decimal | None
    high: Decimal | None
    reported: Decimal | None
    not_known: str | None


@dataclass(frozen=True)
class MeasuredCall:
    ticker: str
    fiscal_quarter: str
    announced_at: datetime
    entry_day: str
    main: Horizon
    # None while its days are not over, or without a price it needs.
    secondary: Horizon | None
    peers: list[Peer]
    # The main horizon's relative return computed in two other ways; None with too few peers or
    # prices for it.
    relative_without_announcing: float | None
    beta: float | None
    relative_beta_adjusted: float | None
    # Each kind found, and whether it was new in the call.
    signals: dict[str, bool]
    eps_condition: EpsCondition
    # None when no result is stored.
    eps: Eps | None
    eps_pair_basis: str | None
    release_guidance: str
    # From the release alone; None when not known.
    outlook: str
    next_quarter_change: float | None
    next_quarter_not_compared: str | None
    reaction: float
    reaction_vs_peers: float
    caution_score: int
    avoided_by: list[str]
    # What the published numbers did by their definition up to 2026-12-28; None for a later call.
    avoided_by_old_definition: bool | None
    # What they do in the two checks that change one of them; None when a figure is not known.
    avoided_with_new_period_outlook: bool | None
    avoided_with_analysts_estimate: bool
    read_at: datetime
    in_time: bool
    # Both None where the stored prices lack the open or the volume.
    opening_gap: float | None
    cost_percent: float | None

    @property
    def announced(self) -> str:
        """The announcement's date where the shares trade."""
        return f"{self.announced_at.astimezone(ZoneInfo('America/New_York')):%F}"

    @property
    def avoided_because_of(self) -> str:
        """Which source of a warning avoided it. The combined rule adds nothing to these two."""
        numbers, signals = "baseline" in self.avoided_by, "signals_only" in self.avoided_by
        if numbers and signals:
            return "Both"
        return "Numbers" if numbers else "Signals" if signals else "–"


def number(value: Any) -> float | None:
    return None if value is None else float(value)


def parse_horizon(body: dict[str, Any]) -> Horizon:
    return Horizon(
        trading_days=int(body["trading_days"]),
        exit_day=str(body["exit_day"]),
        own=float(body["own"]),
        peers_mean=float(body["peers_mean"]),
        relative=float(body["relative"]),
    )


def parse_signals(body: list[dict[str, Any]]) -> dict[str, bool]:
    """A kind found more than once is new when one of them is, as the caution score counts it."""
    found: dict[str, bool] = {}
    for signal in body:
        kind = str(signal["kind"])
        if kind not in SIGNAL_KINDS:
            raise ValueError(f"unknown kind of signal: {kind}")
        found[kind] = found.get(kind, False) or bool(signal["new_in_call"])
    return found


def parse_eps(body: dict[str, Any] | None) -> Eps | None:
    if body is None:
        return None
    return Eps(Decimal(str(body["reported"])), Decimal(str(body["estimated"])))


def dollars(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def parse_eps_condition(body: dict[str, Any]) -> EpsCondition:
    return EpsCondition(
        basis=body["basis"],
        low=dollars(body["low"]),
        high=dollars(body["high"]),
        reported=dollars(body["reported"]),
        not_known=body["not_known"],
    )


def parse_measured_call(body: dict[str, Any]) -> MeasuredCall:
    secondary = body["secondary"]
    return MeasuredCall(
        ticker=str(body["ticker"]),
        fiscal_quarter=str(body["fiscal_quarter"]),
        announced_at=datetime.fromisoformat(body["announced_at"]),
        entry_day=str(body["entry_day"]),
        main=parse_horizon(body["main"]),
        secondary=None if secondary is None else parse_horizon(secondary),
        peers=[
            Peer(str(p["ticker"]), float(p["percent"]), bool(p["announced"])) for p in body["peers"]
        ],
        relative_without_announcing=number(body["relative_without_announcing"]),
        beta=number(body["beta"]),
        relative_beta_adjusted=number(body["relative_beta_adjusted"]),
        signals=parse_signals(body["signals"]),
        eps_condition=parse_eps_condition(body["eps_condition"]),
        eps=parse_eps(body["eps"]),
        eps_pair_basis=body["eps_pair_basis"],
        release_guidance=str(body["release_guidance"]),
        outlook=str(body["outlook"]),
        next_quarter_change=number(body["next_quarter_change"]),
        next_quarter_not_compared=not_compared(body.get("next_quarter_not_compared")),
        reaction=float(body["reaction"]),
        reaction_vs_peers=float(body["reaction_vs_peers"]),
        caution_score=int(body["caution_score"]),
        avoided_by=[str(rule) for rule in body["avoided_by"]],
        avoided_by_old_definition=body["avoided_by_old_definition"],
        avoided_with_new_period_outlook=body["avoided_with_new_period_outlook"],
        avoided_with_analysts_estimate=bool(body["avoided_with_analysts_estimate"]),
        read_at=datetime.fromisoformat(body["read_at"]),
        in_time=bool(body["in_time"]),
        opening_gap=number(body["opening_gap"]),
        cost_percent=number(body["cost_percent"]),
    )


def signal_columns(call: MeasuredCall) -> dict[str, bool]:
    """Two columns of each kind, so that a model can use them as they are."""
    columns = {}
    for kind in SIGNAL_KINDS:
        columns[f"signal_{kind}"] = kind in call.signals
        columns[f"signal_{kind}_new"] = call.signals.get(kind, False)
    return columns


def plain_number(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:f}"


def csv_row(call: MeasuredCall) -> dict[str, object]:
    later, own = call.secondary, call.eps_condition
    return {
        "ticker": call.ticker,
        "fiscal_quarter": call.fiscal_quarter,
        "announced_at": call.announced_at.isoformat(),
        "entry_day": call.entry_day,
        "trading_days": call.main.trading_days,
        "exit_day": call.main.exit_day,
        "return_percent": call.main.own,
        "peers_mean_percent": call.main.peers_mean,
        "relative_percent": call.main.relative,
        "relative_without_announcing_percent": call.relative_without_announcing,
        "beta": call.beta,
        "relative_beta_adjusted_percent": call.relative_beta_adjusted,
        "later_trading_days": later and later.trading_days,
        "later_exit_day": later and later.exit_day,
        "later_return_percent": later and later.own,
        "later_peers_mean_percent": later and later.peers_mean,
        "later_relative_percent": later and later.relative,
        "own_eps_basis": own.basis,
        "own_eps_reported": plain_number(own.reported),
        "own_eps_outlook_low": plain_number(own.low),
        "own_eps_outlook_high": plain_number(own.high),
        "own_eps_not_known": own.not_known,
        "source_eps_reported": call.eps and plain_number(call.eps.reported),
        "source_eps_estimated": call.eps and plain_number(call.eps.estimated),
        "source_eps_basis": call.eps_pair_basis,
        "release_guidance": call.release_guidance,
        "outlook": call.outlook,
        "next_quarter_change_percent": call.next_quarter_change,
        "next_quarter_not_compared": call.next_quarter_not_compared,
        "reaction_percent": call.reaction,
        "reaction_vs_peers_percent": call.reaction_vs_peers,
        **signal_columns(call),
        "caution_score": call.caution_score,
        **{f"avoided_by_{rule}": rule in call.avoided_by for rule in RULES},
        "avoided_by_old_definition": call.avoided_by_old_definition,
        "avoided_with_new_period_outlook": call.avoided_with_new_period_outlook,
        "avoided_with_analysts_estimate": call.avoided_with_analysts_estimate,
        "read_at": call.read_at.isoformat(),
        "in_time": call.in_time,
        "opening_gap_percent": call.opening_gap,
        "cost_percent": call.cost_percent,
        "peers": " ".join(peer.ticker for peer in call.peers),
        "peers_announced": " ".join(peer.ticker for peer in call.peers if peer.announced),
    }


def as_csv(calls: list[MeasuredCall]) -> str:
    """Every column of every call: ISO dates, and numbers without a unit or rounding."""
    rows = [csv_row(call) for call in calls]
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=list(rows[0]) if rows else [], lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return text.getvalue()


def show_measured_calls(calls: list[MeasuredCall]) -> None:
    st.subheader("The calls behind the result", anchor=False)
    if not calls:
        st.caption("No call has been measured yet.")
        return
    st.caption(
        "Returns run from the entry day's close and are in percent, relative to the peers. The "
        "two columns after the main return compare the same days in another way: without the peers "
        "that announced their own results meanwhile, and with the peers' mean multiplied by beta, "
        "how much the share usually moves when its peers move by 1%. The "
        "opening gap is the move from the last close before the announcement to the next open, "
        "which nobody trading after the news could get. “None”: the days are "
        "not over yet, a price or volume is not stored, there are too few peers or prices to "
        "compare with, or, for the opening gap, the release came while the market was open. "
        "The CSV file also holds the numbers each rule decided on."
    )
    after = f"After {calls[0].main.trading_days} days"
    later_days = next((c.secondary.trading_days for c in calls if c.secondary), None)
    percent = st.column_config.NumberColumn(format="%+.2f")
    later = f"After {later_days} days"
    st.dataframe(
        [
            {
                "Call": f"{call.ticker} {call.fiscal_quarter}",
                "Announced": call.announced,
                after: call.main.relative,
                WITHOUT_ANNOUNCING: call.relative_without_announcing,
                BETA_ADJUSTED: call.relative_beta_adjusted,
                "Avoided by": call.avoided_because_of,
                "Score": call.caution_score,
                "In time": "Yes" if call.in_time else "No",
                **({later: call.secondary and call.secondary.relative} if later_days else {}),
                "Opening gap": call.opening_gap,
                "Cost": call.cost_percent,
            }
            for call in calls
        ],
        hide_index=True,
        width="stretch",
        column_config={
            "Call": st.column_config.Column(pinned=True),
            after: percent,
            WITHOUT_ANNOUNCING: percent,
            BETA_ADJUSTED: percent,
            later: percent,
            "Opening gap": percent,
            "Cost": st.column_config.NumberColumn(format="%.2f"),
        },
    )
    st.download_button(
        "Download all columns as CSV",
        as_csv(calls),
        file_name="measured-calls.csv",
        mime="text/csv",
        icon=":material/download:",
        on_click="ignore",
    )
    chosen = st.selectbox(
        "Call to look at",
        range(len(calls)),
        index=None,
        format_func=lambda i: f"{calls[i].ticker} {calls[i].fiscal_quarter}",
        placeholder="Choose a call to see each peer",
    )
    if chosen is not None:
        show_one(calls[chosen])


def horizon_in_words(horizon: Horizon) -> str:
    return (
        f"- **After {horizon.trading_days} trading days** (close of {horizon.exit_day}): share "
        f"{horizon.own:+.2f}%, peers' mean {horizon.peers_mean:+.2f}%, difference "
        f"{horizon.relative:+.2f}"
    )


def show_one(call: MeasuredCall) -> None:
    timing = "in time" if call.in_time else "a backtest, read after the entry"
    avoided = ", ".join(name for rule, name in RULES.items() if rule in call.avoided_by)
    lines = [
        f"- **Entry:** close of {call.entry_day}",
        horizon_in_words(call.main),
        *([] if call.secondary is None else [horizon_in_words(call.secondary)]),
        f"- **Avoided by these rules:** {avoided or 'none'}",
        f"- **Read:** {call.read_at:%F %H:%M} UTC, {timing}",
    ]
    st.markdown("\n".join(lines))
    announced = sum(peer.announced for peer in call.peers)
    st.markdown(f"**Peers over the same {call.main.trading_days} trading days**")
    st.caption(
        f"{announced} of {len(call.peers)} peers announced their own results between this "
        "announcement and the exit day, so their own news moved the mean."
        if announced
        else f"None of the {len(call.peers)} peers announced its own results between this "
        "announcement and the exit day."
    )
    st.dataframe(
        [
            {
                "Peer": peer.ticker,
                "Return": peer.percent,
                "Announced meanwhile": "Yes" if peer.announced else "No",
            }
            for peer in sorted(call.peers, key=lambda peer: peer.percent, reverse=True)
        ],
        hide_index=True,
        width="stretch",
        column_config={"Return": st.column_config.NumberColumn(format="%+.2f")},
    )
