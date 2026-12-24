"""Whether the signals helped avoid shares that then lagged their peers."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import streamlit as st
from api_client import ApiFailed, NothingYet, fetch, plain, sentence

RULES = {
    "baseline": "Baseline",
    "baseline_plus_signals": "Baseline plus signals",
    "signals_only": "Signals only",
}
MAIN_DAYS = 5
LATER_DAYS = 20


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


@dataclass(frozen=True)
class Report:
    computed: str
    announced_from: str
    announced_to: str | None
    calls: int
    excluded: dict[str, int]
    cost: float
    models: list[str]
    results: list[Result]

    def find(self, rule: str, weeks: str, days: int) -> Result | None:
        wanted = (rule, weeks, days)
        return next((r for r in self.results if (r.rule, r.weeks, r.days) == wanted), None)


def number(value: Any) -> float | None:
    return None if value is None else float(value)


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
    )


def parse_report(body: dict[str, Any]) -> Report:
    announced_to = body["announced_to"]
    return Report(
        computed=f"{datetime.fromisoformat(body['created_at']):%F}",
        announced_from=str(body["announced_from"]),
        announced_to=None if announced_to is None else str(announced_to),
        calls=int(body["calls"]),
        excluded={str(reason): int(count) for reason, count in body["excluded"].items()},
        cost=float(body["round_trip_cost_percent"]),
        models=[str(model) for model in body["models"]],
        results=[parse_result(result) for result in body["results"]],
    )


def points(value: float | None, unit: str = "") -> str:
    return "–" if value is None else f"{value:+.2f}{unit}"


def interval(result: Result) -> str:
    if result.low is None or result.high is None:
        return "Too few calls"
    return f"{result.low:+.2f} to {result.high:+.2f}"


def reading_of(result: Result) -> str:
    """What the interval allows to be said about one rule."""
    name = RULES[result.rule]
    if result.spread is None or result.low is None or result.high is None:
        return f"{name}: too few calls to tell."
    if result.low <= 0 <= result.high:
        return f"{name}: too few calls to tell. The 95% interval includes zero."
    did = "better" if result.spread > 0 else "worse"
    return (
        f"{name}: the kept calls did {did} than the avoided ones, and the 95% interval does "
        "not include zero."
    )


def show_table(results: list[Result]) -> None:
    st.dataframe(
        [
            {
                "Rule": RULES[r.rule],
                "Spread": points(r.spread),
                "95% interval": interval(r),
                "Avoided": r.avoided,
                "Kept": r.kept,
                "Avoided that lagged": "–" if r.lagging_share is None else f"{r.lagging_share:.0%}",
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


def show_main(report: Report) -> None:
    st.subheader("Do the signals improve on the published numbers?", anchor=False)
    baseline = report.find("baseline", "all", MAIN_DAYS)
    combined = report.find("baseline_plus_signals", "all", MAIN_DAYS)
    if baseline is None or combined is None:
        st.info("Too few calls to tell: the report has no result at 5 trading days.")
        return
    if baseline.spread is None or combined.spread is None:
        st.markdown("**Too few calls to tell.** At least one rule has no spread to compare.")
    else:
        st.markdown(
            "Adding the signals changed the spread by "
            f"**{points(combined.spread - baseline.spread, ' percentage points')}** after "
            f"{MAIN_DAYS} trading days. The report has no interval for this change, so it "
            "does not show that the signals helped or hurt."
        )
    for column, result in zip(st.columns(2), (baseline, combined), strict=True):
        with column.container(border=True):
            st.metric(f"{RULES[result.rule]}: spread", points(result.spread, " pts"))
            st.markdown(f"95% interval: {interval(result)}")
            st.markdown(f"Calls avoided: {result.avoided}, kept: {result.kept}")
    st.markdown(f"- {reading_of(baseline)}\n- {reading_of(combined)}")
    show_intervals([baseline, combined])
    st.caption(
        "Spread: the average return of the kept calls minus that of the avoided calls, each "
        "relative to its peers. Above zero, the rule avoided the weaker shares."
    )


def show_more(report: Report) -> None:
    st.subheader("More detail", anchor=False)
    for title, weeks, days in (
        ("After 5 trading days, all rules", "all", MAIN_DAYS),
        ("After 20 trading days", "all", LATER_DAYS),
        ("Weeks with a Fed decision or an inflation report, 5 trading days", "macro", MAIN_DAYS),
        ("Quiet weeks, 5 trading days", "quiet", MAIN_DAYS),
    ):
        st.markdown(f"**{title}**")
        results = [r for rule in RULES if (r := report.find(rule, weeks, days)) is not None]
        if results:
            show_table(results)
        else:
            st.caption("The report has no result for this.")

    st.markdown("**Kept calls after trading costs**")
    st.caption(
        f"Average return relative to peers, in percent. Costs are {report.cost:g}% for "
        "buying and selling once."
    )
    st.dataframe(
        [
            {
                "Rule": RULES[r.rule],
                "Trading days": r.days,
                "Before costs": points(r.kept_mean),
                "After costs": points(r.after_costs),
            }
            for days in (MAIN_DAYS, LATER_DAYS)
            for rule in RULES
            if (r := report.find(rule, "all", days)) is not None
        ],
        hide_index=True,
        width="stretch",
    )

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
    with st.expander("Fixed definitions"):
        st.markdown(
            f"""
- **Which calls count:** calls of the validation group announced from {report.announced_from}
  on, after the model's knowledge cutoff, so it cannot remember what the shares did.
- **Entry:** the close of the first trading day after the announcement's date in US Eastern
  time.
- **Return:** the share's price change minus the average change of the other companies in its
  industry over the same trading days. The main measure is {MAIN_DAYS} trading days.
- **Baseline:** earnings per share against the estimate, the outlook in the earnings release,
  and the share's reaction around the announcement. That reaction is never counted as a result.
- **Baseline plus signals:** the same, with the caution score from the call added.
- **Fixed in advance:** the score's weights and threshold were set before any result was seen.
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
