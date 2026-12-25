"""Whether the signals helped avoid shares that then lagged their peers."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import streamlit as st
from api_client import ApiFailed, NothingYet, fetch, plain, sentence
from measured_calls import (
    BETA_ADJUSTED,
    RULES,
    WITHOUT_ANNOUNCING,
    MeasuredCall,
    number,
    parse_measured_call,
    show_measured_calls,
)

WEEKS = {
    "all": "All weeks",
    "macro": "Fed or inflation weeks",
    "quiet": "Quiet weeks",
}
# Each check as the report names it: its title and what it changes.
CHECKS = {
    "reaction_only": (
        "Reaction-only baseline",
        "The published numbers warn whenever the share did worse than its peers right after the "
        "announcement, whatever the earnings and the outlook say",
    ),
    "without_announcing_peers": (
        WITHOUT_ANNOUNCING,
        "Peers that announced their own results in the same days are left out of the comparison",
    ),
    "beta_adjusted": (
        BETA_ADJUSTED,
        "The peers' mean is multiplied by beta, how much the share usually moves when its peers "
        "move by 1%",
    ),
    "new_period_outlook": (
        "New-period outlook",
        "When the release compares no outlook, the published numbers count it as a warning if the "
        "middle of the outlook for the next quarter's revenue is below the revenue just reported",
    ),
    "release_eps": (
        "Earnings per share from the release",
        "The company's own non-GAAP figure, or its GAAP one when there is no other, is compared "
        "with the same estimate",
    ),
}


@dataclass(frozen=True)
class Result:
    rule: str
    weeks: str
    days: int
    avoided: int
    kept: int
    kept_mean: float | None
    spread: float | None
    low: float | None
    high: float | None
    lagging_share: float | None
    after_costs: float | None
    after_hedged_costs: float | None

    @property
    def enough_calls(self) -> bool:
        """Whether an average may be shown: the API gives no interval for too small a sample."""
        return self.low is not None and self.high is not None

    @property
    def break_even_cost(self) -> float | None:
        """The cost at which the kept calls' average return would be used up."""
        return self.kept_mean if self.kept_mean is not None and self.kept_mean > 0 else None


@dataclass(frozen=True)
class Improvement:
    """What adding the signals to the published numbers changed."""

    weeks: str
    days: int
    change: float | None
    low: float | None
    high: float | None
    newly_avoided: int

    @property
    def nothing_new(self) -> bool:
        # Without a call measured there is no change either, and nothing to say.
        return self.newly_avoided == 0 and self.change is not None

    @property
    def enough_calls(self) -> bool:
        return self.low is not None and self.high is not None


@dataclass(frozen=True)
class Check:
    """The main question asked again with one thing changed."""

    title: str
    changes: str
    calls: int
    # Those in which it used what it changes; in the others it is the main result again.
    used: int
    improvement: Improvement


@dataclass(frozen=True)
class Report:
    computed: str
    announced_from: str
    announced_to: str | None
    calls: int
    excluded: dict[str, int]
    position_usd: int
    models: list[str]
    results: list[Result]
    improvements: list[Improvement]
    in_time_results: list[Result]
    in_time_improvement: Improvement
    checks: list[Check]
    measured: list[MeasuredCall]
    notes: list[str]

    @property
    def horizons(self) -> list[int]:
        """The trading days after entry that were measured; the first is the main measure."""
        return sorted({r.days for r in self.results} | {i.days for i in self.improvements})

    @property
    def main_days(self) -> int | None:
        return next(iter(self.horizons), None)

    @property
    def parts(self) -> list[tuple[str, str, int]]:
        """Each part of the calls that may have a result: its title, weeks and horizon."""
        return [
            (f"{title}, {days} trading days", weeks, days)
            for days in self.horizons
            for weeks, title in WEEKS.items()
        ]

    def improvement(self, weeks: str, days: int | None) -> Improvement | None:
        return next((i for i in self.improvements if (i.weeks, i.days) == (weeks, days)), None)

    def find(self, rule: str, weeks: str, days: int | None) -> Result | None:
        wanted = (rule, weeks, days)
        return next((r for r in self.results if (r.rule, r.weeks, r.days) == wanted), None)


def parse_result(body: dict[str, Any]) -> Result:
    return Result(
        rule=str(body["rule"]),
        weeks=str(body["weeks"]),
        days=int(body["trading_days"]),
        avoided=int(body["avoided"]),
        kept=int(body["kept"]),
        kept_mean=number(body["kept_mean"]),
        spread=number(body["spread"]),
        low=number(body["spread_low"]),
        high=number(body["spread_high"]),
        lagging_share=number(body["avoided_lagging_share"]),
        after_costs=number(body["kept_mean_after_costs"]),
        after_hedged_costs=number(body["kept_mean_after_hedged_costs"]),
    )


def parse_improvement(body: dict[str, Any]) -> Improvement:
    return Improvement(
        weeks=str(body["weeks"]),
        days=int(body["trading_days"]),
        change=number(body["spread_change"]),
        low=number(body["low"]),
        high=number(body["high"]),
        newly_avoided=int(body["newly_avoided"]),
    )


def parse_check(body: dict[str, Any]) -> Check:
    title, changes = CHECKS[body["check"]]
    return Check(
        title,
        changes,
        int(body["calls"]),
        int(body["used"]),
        parse_improvement(body["improvement"]),
    )


def parse_report(body: dict[str, Any]) -> Report:
    announced_to = body["announced_to"]
    return Report(
        computed=f"{datetime.fromisoformat(body['created_at']):%F}",
        announced_from=str(body["announced_from"]),
        announced_to=None if announced_to is None else str(announced_to),
        calls=int(body["calls"]),
        excluded={str(reason): int(count) for reason, count in body["excluded"].items()},
        position_usd=int(body["position_usd"]),
        models=[str(model) for model in body["models"]],
        results=[parse_result(result) for result in body["results"]],
        improvements=[parse_improvement(improvement) for improvement in body["improvements"]],
        in_time_results=[parse_result(result) for result in body["in_time_results"]],
        in_time_improvement=parse_improvement(body["in_time_improvement"]),
        checks=[parse_check(check) for check in body["checks"]],
        measured=[parse_measured_call(call) for call in body["measured"]],
        notes=[str(note) for note in body["notes"]],
    )


def points(value: float | None, unit: str = "") -> str:
    return "–" if value is None else f"{value:+.2f}{unit}"


TOO_FEW = "Too few calls"
NOTHING_NEW = "No call newly avoided"


def interval(low: float | None, high: float | None) -> str:
    return TOO_FEW if low is None or high is None else f"{low:+.2f} to {high:+.2f}"


NO_DIFFERENCE = "no difference shown: the 95% interval includes zero."


def reading_of(result: Result) -> str:
    """What the interval allows to be said about one rule."""
    name = RULES[result.rule]
    if result.spread is None or result.low is None or result.high is None:
        return f"{name}: too few calls to tell."
    if result.low <= 0 <= result.high:
        return f"{name}: {NO_DIFFERENCE}"
    did = "better" if result.spread > 0 else "worse"
    return (
        f"{name}: the kept calls did {did} than the avoided ones, and the 95% interval does "
        "not include zero."
    )


def answer(improvement: Improvement | None) -> str:
    """What the interval allows to be said about adding the signals."""
    # Checked first: with no call measured, none is newly avoided either.
    if improvement is None or improvement.change is None:
        return "Too few calls to tell."
    if improvement.nothing_new:
        return (
            "The signals changed nothing: they avoided no call that the published numbers had "
            "not already avoided."
        )
    change, low, high = improvement.change, improvement.low, improvement.high
    if low is None or high is None:
        return "Too few calls to tell."
    if low <= 0 <= high:
        return NO_DIFFERENCE.capitalize()
    did = "widened" if change > 0 else "narrowed"
    return f"Adding the signals {did} the spread, and the 95% interval does not include zero."


def show_table(results: list[Result]) -> None:
    st.dataframe(
        [
            {
                "Rule": RULES[r.rule],
                "Spread": points(r.spread if r.enough_calls else None),
                "95% interval": interval(r.low, r.high),
                "Avoided": r.avoided,
                "Kept": r.kept,
                "Avoided that lagged": (
                    f"{r.lagging_share:.0%}"
                    if r.enough_calls and r.lagging_share is not None
                    else "–"
                ),
            }
            for r in results
        ],
        hide_index=True,
        width="stretch",
    )


def show_intervals(results: list[Result]) -> None:
    """Each rule's spread as a dot on its interval, around a line at zero."""
    rows = [
        {"Rule": RULES[r.rule], "Spread": r.spread, "Low": r.low, "High": r.high}
        for r in results
        if None not in (r.spread, r.low, r.high)
    ]
    if not rows:
        return
    y = {
        "field": "Rule",
        "type": "nominal",
        "sort": None,
        "title": None,
        "axis": {"labelLimit": 200, "ticks": False, "domain": False},
    }
    title = "Spread in percentage points"
    # One grey for both rules: neither is marked as the winner.
    grey = "#808080"
    tooltip = [
        {"field": "Rule"},
        *({"field": name, "format": "+.2f"} for name in ("Spread", "Low", "High")),
    ]
    st.vega_lite_chart(
        rows,
        {
            "height": 130,
            "encoding": {"tooltip": tooltip},
            "layer": [
                {
                    "mark": {"type": "rule", "strokeWidth": 2, "color": grey},
                    "encoding": {
                        "y": y,
                        "x": {"field": "Low", "type": "quantitative", "title": title},
                        "x2": {"field": "High"},
                    },
                },
                {
                    "mark": {"type": "point", "filled": True, "size": 110, "color": grey},
                    "encoding": {"y": y, "x": {"field": "Spread", "type": "quantitative"}},
                },
                {
                    "mark": {"type": "rule", "strokeDash": [4, 4], "color": grey},
                    "encoding": {"x": {"datum": 0}, "tooltip": {"value": None}},
                },
            ],
        },
        width="stretch",
    )
    st.caption("Dot: spread. Line: 95% interval. Dashed line: no difference.")


def show_improvement(improvement: Improvement) -> None:
    title = f"Change in spread after {improvement.days} trading days"
    with st.container(border=True):
        if improvement.nothing_new:
            st.markdown(f"{title}: {NOTHING_NEW.lower()}")
            return
        if improvement.enough_calls:
            st.metric(title, points(improvement.change, " pts"))
            st.markdown(f"95% interval: {interval(improvement.low, improvement.high)}")
        else:
            st.markdown(f"{title}: too few calls for an average")
        st.markdown(f"Calls only the signals avoided: {improvement.newly_avoided}")


def show_reservations(report: Report) -> None:
    """The line right under the answer: how much of it is a backtest, and where the rest is."""
    calls = len(report.measured)
    backtest = sum(not call.in_time for call in report.measured)
    lines = []
    if backtest:
        lines.append(
            f"**{backtest} of {calls} calls are a backtest**: read after the entry, so nobody "
            "could have acted on their signals."
        )
    elif calls:
        lines.append("Every call was read before the entry, in time to act on its signals.")
    if report.notes:
        lines.append("Points to keep in mind follow below, after the costs.")
    if lines:
        st.markdown(" ".join(lines))


def change_cells(improvement: Improvement) -> dict[str, str]:
    """The change and its interval, for a table; no change without an interval."""
    if improvement.nothing_new:
        return {"Change in spread": NOTHING_NEW, "95% interval": "–"}
    return {
        "Change in spread": points(improvement.change if improvement.enough_calls else None),
        "95% interval": interval(improvement.low, improvement.high),
    }


def direction(improvement: Improvement | None) -> int | None:
    """The side of zero the change is on; None at zero, or without an interval to go with it."""
    if improvement is None or not improvement.change or not improvement.enough_calls:
        return None
    return 1 if improvement.change > 0 else -1


def compare_checks(main: Improvement | None, checks: list[Check]) -> str:
    """Whether the checks point the same way as the main result."""
    main_direction = direction(main)
    if main_direction is None:
        if main is not None and main.nothing_new:
            return (
                "The signals changed nothing in the main result, so there is nothing to compare "
                "the checks with."
            )
        if main is not None and main.enough_calls:
            return (
                "The change in the main result is exactly zero, so it has no direction to "
                "compare the checks with."
            )
        return "The main result has too few calls, so the checks cannot be compared with it yet."
    directions = [
        d for check in checks if check.used and (d := direction(check.improvement)) is not None
    ]
    if not directions:
        return (
            "None of the checks can be compared with the main result: each has tested nothing yet, "
            "or has too few calls, no call that only the signals avoided, or a change of exactly "
            "zero."
        )
    missing = len(checks) - len(directions)
    return (
        f"Checks that point the same way as the main result: {directions.count(main_direction)} "
        f"of the {len(directions)} that can be compared"
        + (f"; {missing} cannot. " if missing else ". ")
        + "The same way means only that the change in spread is on the same side of zero. The "
        "checks use mostly the same calls, so they do not confirm the result independently."
    )


def show_checks(report: Report) -> None:
    if not report.checks:
        return
    st.markdown("**The same question, checked more strictly**")
    comparison = compare_checks(report.improvement("all", report.main_days), report.checks)
    if any(check.used and check.improvement.enough_calls for check in report.checks):
        comparison += " An interval that includes zero shows no difference."
    st.markdown(comparison)
    st.table(
        [
            {
                "Check": check.title,
                "What changes": check.changes,
                "Calls": check.calls,
                "Calls tested": check.used,
                "Avoided only by the signals": check.improvement.newly_avoided,
                **(
                    change_cells(check.improvement)
                    if check.used
                    else {"Change in spread": "Nothing tested yet", "95% interval": "–"}
                ),
            }
            for check in report.checks
        ],
        hide_index=True,
    )
    st.caption(
        "Each check changes one thing about the main question. “Calls tested” counts the calls "
        "in which that plays a part. In the others the check is the main result again, so without "
        "one it has tested nothing yet. "
        "A check that measures fewer calls than the main result differs from it in its calls too, "
        "not only in its rule. The checks were added on "
        "2026-12-25, after a first result had been seen, and do not replace the main result: "
        "only calls announced after that date are an honest test of them."
    )


def show_in_time(report: Report) -> None:
    """The result of the calls somebody could have acted on, when it differs from the main one."""
    if len({call.in_time for call in report.measured}) == 2:
        with st.expander("The result of the calls in time alone"):
            st.markdown(answer(report.in_time_improvement))
            show_improvement(report.in_time_improvement)
            show_table(report.in_time_results)


def show_main(report: Report) -> None:
    st.subheader("Do the signals improve on the published numbers?", anchor=False)
    improvement = report.improvement("all", report.main_days)
    st.markdown(f"**{answer(improvement)}**")
    show_reservations(report)
    if improvement is not None:
        show_improvement(improvement)
    show_in_time(report)
    st.caption(
        "Spread: the average return of the kept calls minus that of the avoided calls, each "
        "relative to its peers. Above zero, the rule avoided the weaker shares."
    )
    show_checks(report)

    st.markdown("**Each rule on its own**")
    results = [
        result
        for rule in ("baseline", "baseline_plus_signals")
        if (result := report.find(rule, "all", report.main_days)) is not None
    ]
    if not results:
        st.caption("The report has no result for this.")
        return
    for column, result in zip(st.columns(2), results, strict=False):
        with column.container(border=True):
            name = RULES[result.rule]
            if result.enough_calls:
                st.metric(f"{name}: spread", points(result.spread, " pts"))
                st.markdown(f"95% interval: {interval(result.low, result.high)}")
            else:
                st.markdown(f"{name}: too few calls for a spread")
            st.markdown(f"Calls avoided: {result.avoided}, kept: {result.kept}")
    if told := [reading_of(result) for result in results if result.enough_calls]:
        st.markdown("\n".join(f"- {line}" for line in told))
    show_intervals(results)


def cost_row(result: Result) -> dict[str, object]:
    enough = result.enough_calls
    break_even = result.break_even_cost
    return {
        "Rule": RULES[result.rule],
        "Days": result.days,
        "Kept calls": result.kept,
        "Before costs": points(result.kept_mean) if enough else TOO_FEW,
        "After buying": points(result.after_costs if enough else None),
        "With hedging": points(result.after_hedged_costs if enough else None),
        "Break-even": (
            "–" if not enough else "None" if break_even is None else f"{break_even:.2f}"
        ),
    }


def show_costs(report: Report) -> None:
    st.subheader("Kept calls after trading costs", anchor=False)
    st.caption(
        f"Average return relative to peers, in percent, for a position of USD "
        f"{report.position_usd:,}. Costs are estimated from each share's volatility and trading "
        "volume, an assumption and not a measurement. Hedging with the peers is taken to cost as "
        "much again. The fee for borrowing shares is not included. The break-even cost is what "
        "trading may cost before the average return is used up; none when that is not above "
        "zero. “–”: not known, or the sample is too small."
    )
    st.dataframe(
        [
            cost_row(result)
            for days in report.horizons
            for rule in RULES
            if (result := report.find(rule, "all", days)) is not None
        ],
        hide_index=True,
        width="stretch",
    )


def show_notes(notes: list[str]) -> None:
    if notes:
        st.subheader("Keep in mind", anchor=False)
    for note in notes:
        st.text(note)


def show_more(report: Report) -> None:
    st.subheader("More detail", anchor=False)
    others = [
        (title, improvement)
        for title, weeks, days in report.parts
        if (weeks, days) != ("all", report.main_days)
        and (improvement := report.improvement(weeks, days)) is not None
    ]
    if others:
        st.markdown("**What adding the signals changed elsewhere**")
        st.dataframe(
            [
                {
                    "Calls": title,
                    **change_cells(improvement),
                    "Newly avoided": improvement.newly_avoided,
                }
                for title, improvement in others
            ],
            hide_index=True,
            width="stretch",
        )
    for title, weeks, days in report.parts:
        results = [r for rule in RULES if (r := report.find(rule, weeks, days)) is not None]
        if results:
            st.markdown(f"**{title}**")
            show_table(results)

    st.markdown("**Calls left out**")
    if report.excluded:
        st.dataframe(
            [{"Reason": reason, "Calls": n} for reason, n in report.excluded.items()],
            hide_index=True,
            width="stretch",
        )
    else:
        st.caption("No call was left out.")


def show_definitions(report: Report) -> None:
    main = f" The main measure is {report.main_days} trading days." if report.main_days else ""
    with st.expander("Fixed definitions"):
        st.markdown(
            f"""
- **Which calls count:** calls of the validation group announced from {report.announced_from}
  on, after the model's knowledge cutoff, so it cannot remember what the shares did.
- **Entry:** the close of the first trading day after the announcement's date in US Eastern
  time.
- **In time:** the call was read before 16:00 US Eastern time on the entry day. Reading it
  again later makes it a backtest.
- **Return:** the share's price change minus the average change of the other companies in its
  industry over the same trading days.{main}
- **Fed or inflation weeks:** calls with a Fed decision or a consumer price report between
  the announcement and the end of the main measure. The others are quiet.
- **Published numbers** (the baseline): avoids a call when at least two of these three warn:
  earnings per share below the estimate, an outlook lowered in the earnings release, and a share
  that did worse than its peers from the last close before the announcement to the entry. A
  missing estimate is no warning. That reaction is never counted as a result.
- **Signals only:** avoids a call with a score of 2 or more. The score adds up the signals that
  are new in the call: guidance cut 3, customer delay 2, milestone delay 2, funding pressure 2,
  cautious tone 1.
- **Numbers + signals:** avoids a call that either of the two avoids.
- **Checks:** the reaction-only baseline avoids a call when the share did worse than its peers
  from the last close before the announcement to the entry. Without announcing peers leaves out
  those that announced from the announcement to the exit day. Beta is measured on daily returns
  over the 120 trading days before the announcement. New-period outlook looks at a release that
  compares no outlook with an earlier one: it warns when the middle of the outlook for the next
  quarter's revenue is below the revenue just reported, which can be the season alone. A release
  without any outlook, or without one for the next quarter's revenue, is no warning. Earnings per
  share from the release takes the company's own non-GAAP figure, or its GAAP one when there is
  no other, against the same estimate; without an estimate it is no warning either. A call that a
  check cannot measure, or for which a figure it needs is not known, is left out of that check
  only.
- **Trading cost** of buying and selling one share position: 0.05% plus twice the daily
  volatility times the square root of the position divided by the daily dollar volume, both from
  the 20 trading days before the announcement.
- **Fixed in advance:** the score's weights and threshold were set before any result was seen.
  The checks were not: they came after a first result.
"""
        )


def show_page() -> None:
    report = fetch("/signals/validation", parse_report)
    until = f"to {report.announced_to}" if report.announced_to else "on"
    st.caption(
        f"{report.calls} calls measured, {sum(report.excluded.values())} left out. Announced "
        f"from {report.announced_from} {until}. Read by "
        f"{plain(', '.join(report.models) or 'no model')}. Computed on {report.computed}."
    )
    show_main(report)
    show_measured_calls(report.measured)
    show_costs(report)
    show_notes(report.notes)
    show_definitions(report)
    show_more(report)
    st.caption("An early indication from few calls in two industries, not investment advice.")


st.title("Validation")
try:
    show_page()
except NothingYet as nothing:
    st.info(sentence(str(nothing)))
except ApiFailed as failure:
    st.error(sentence(str(failure)))
