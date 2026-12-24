"""The calls behind the validation's averages: a table, a CSV file and one call in detail."""

import csv
import io
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import streamlit as st

# Each rule as the report names it, and in a few words for a table.
AVOIDED_BY = {
    "baseline": "Published numbers",
    "baseline_plus_signals": "Numbers + signals",
    "signals_only": "Signals only",
}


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
class MeasuredCall:
    ticker: str
    fiscal_quarter: str
    announced_at: datetime
    entry_day: str
    main: Horizon
    # None while its days are not over, or without a price it needs.
    secondary: Horizon | None
    peers: list[Peer]
    caution_score: int
    avoided_by: list[str]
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
        caution_score=int(body["caution_score"]),
        avoided_by=[str(rule) for rule in body["avoided_by"]],
        read_at=datetime.fromisoformat(body["read_at"]),
        in_time=bool(body["in_time"]),
        opening_gap=number(body["opening_gap"]),
        cost_percent=number(body["cost_percent"]),
    )


def csv_row(call: MeasuredCall) -> dict[str, object]:
    later = call.secondary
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
        "later_trading_days": later and later.trading_days,
        "later_exit_day": later and later.exit_day,
        "later_return_percent": later and later.own,
        "later_peers_mean_percent": later and later.peers_mean,
        "later_relative_percent": later and later.relative,
        "caution_score": call.caution_score,
        **{f"avoided_by_{rule}": rule in call.avoided_by for rule in AVOIDED_BY},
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
        "opening gap is the move from the last close before the announcement to the next open, "
        "which nobody trading after the news could get. “None”: the days are "
        "not over yet, or a price or volume is not stored."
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
    avoided = ", ".join(name for rule, name in AVOIDED_BY.items() if rule in call.avoided_by)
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
