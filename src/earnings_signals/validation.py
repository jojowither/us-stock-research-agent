"""signals-validate: measure whether avoiding the calls a rule warns about would have avoided
shares that then lagged their Peers (ADR 0008). It reads Postgres only."""

import argparse
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import psycopg
from pydantic import ValidationError

from earnings_signals import macro_events, store
from earnings_signals.calls import Announcement, EpsResult
from earnings_signals.groups import VALIDATION_GROUP
from earnings_signals.readings import instructions_hash
from earnings_signals.returns import (
    MIN_CALLS_PER_SIDE,
    MIN_NEWLY_AVOIDED,
    MIN_NEWLY_AVOIDED_WEEKS,
    MIN_WEEKS,
    Closes,
    Outcome,
    Unmeasurable,
    announcement_date,
    close_before,
    day_after_announcement,
    day_before_announcement,
    mean,
    newly_avoided,
    peer_relative_return,
    spread,
    spread_change,
    spread_change_interval,
    spread_interval,
)
from earnings_signals.signals import (
    VALIDATED_FROM,
    VALIDATED_MODEL,
    CallReading,
    Guidance,
    is_flagged,
)
from earnings_signals.validation_report import (
    Improvement,
    Rule,
    RuleResult,
    ValidationReport,
    Weeks,
)
from stock_agent import db
from stock_agent.error_text import first_line
from stock_agent.settings import DatabaseSettings, explain

# Every constant here was set on 2026-12-24, before any result existed. None is an option of
# the command: trying values until one looks good would fit the test to the past (ADR 0008).

# Long enough before the first announcement to hold the close its reaction starts from.
PRICES_FROM = VALIDATED_FROM - timedelta(days=14)
# A week is the main measure: soon enough after the call to be about it. A month is secondary.
MAIN_HORIZON = 5
SECONDARY_HORIZON = 20
# A macro week is one with an event in the main horizon's window, a label that says nothing about
# the rest of the secondary one; and nearly every window of 20 days contains an event.
REPORTED = [(MAIN_HORIZON, weeks) for weeks in Weeks] + [(SECONDARY_HORIZON, Weeks.ALL)]
# An assumption, not a measurement: commission, bid-ask spread and slippage of buying and later
# selling one large US share.
ROUND_TRIP_COST_PERCENT = 0.20
# A source dates a report by its own clock, so it can be a day or two off the SEC's.
EPS_MATCH_DAYS = 3
# Two of EPS, guidance and reaction: one alone is common, all three together rare.
BASELINE_NEGATIVES = 2


class ValidationFailure(Exception):
    """The validation could not run; the message says why in one line."""

    def __init__(self, message: str, *, setup: bool = False) -> None:
        super().__init__(message)
        self.setup = setup


@dataclass(frozen=True)
class MeasuredCall:
    """One call with everything the results need: its returns and what each rule did."""

    announced_on: date
    main_return: float
    # A return, or the reason there is none: the call still counts at the main horizon.
    secondary_return: float | str
    avoided_by: frozenset[Rule]
    in_macro_week: bool
    eps_missing: bool
    peer_announced: bool
    # The reaction starts a day earlier than the SEC's time says: the release came pre-market.
    pre_market_start: bool
    # The SEC accepted the release on a later day than the EPS source says it was reported, so
    # the reaction may start after the news.
    accepted_later: bool
    model: str

    def return_at(self, horizon: int) -> float | None:
        value = self.main_return if horizon == MAIN_HORIZON else self.secondary_return
        return None if isinstance(value, str) else value


@dataclass(frozen=True)
class Stored:
    """The Validation Group's rows, by ticker."""

    # Only those from VALIDATED_FROM on.
    announcements: dict[str, list[Announcement]]
    readings: dict[str, list[CallReading]]
    eps_results: dict[str, list[EpsResult]]
    closes: Closes
    # Days on which any of the Companies has a price; oldest first.
    trading_days: list[date]
    # Readings without an announcement of any date, so nobody knows when the call was.
    undated_readings: int


def main(argv: list[str] | None = None) -> int:
    """Validate the stored calls. Only readings made under the current instructions count:
    under others the same words may be read differently."""
    parser = argparse.ArgumentParser(
        prog="signals-validate",
        description="Measure the Call Signals against the published numbers, from the stored "
        "calls and prices, and store the Validation Report.",
    )
    parser.parse_args(argv)

    try:
        settings = DatabaseSettings()
    except ValidationError as error:
        for problem in error.errors():
            print(f"signals-validate: {explain(problem)}", file=sys.stderr)
        return 2
    try:
        with db.connect(settings.database_url) as conn:
            summary = _validate(conn, instructions_hash())
    except db.DatabaseUnreachable as error:
        print(f"signals-validate: {error}", file=sys.stderr)
        return 2
    except ValidationFailure as error:
        print(f"signals-validate: {error}", file=sys.stderr)
        return 2 if error.setup else 1
    except psycopg.Error as error:
        print(f"signals-validate: the database failed ({first_line(error)})", file=sys.stderr)
        return 1
    print(summary)
    return 0


def _validate(conn: psycopg.Connection, instructions: str) -> str:
    """Store a new Validation Report. Returns its summary; raises ValidationFailure."""
    if not store.is_ready(conn):
        raise ValidationFailure(
            "the earnings tables do not exist yet; run `uv run signals-ingest-announcements` first",
            setup=True,
        )
    try:
        stored = _load(conn)
    except ValidationError as error:
        # Its text quotes the row, and a row can hold a call's words.
        raise ValidationFailure(
            f"a stored {error.title} does not have the expected form; store it again"
        ) from None
    if not any(stored.announcements.values()):
        raise ValidationFailure(
            f"no Validation Group announcement from {VALIDATED_FROM} on is stored; run "
            "`uv run signals-ingest-announcements` first"
        )
    if not stored.trading_days:
        raise ValidationFailure(
            "no Validation Group prices are stored; run `uv run stock-ingest-prices` first"
        )
    calls, excluded = measure(stored, instructions=instructions)
    report = build_report(calls, excluded, datetime.now(UTC))
    store.save_report(conn, report)
    return summarize(report, stored.trading_days[-1])


def _load(conn: psycopg.Connection) -> Stored:
    tickers = [ticker for industry in VALIDATION_GROUP.values() for ticker in industry]
    closes = {
        ticker: {
            price.trading_day: price.adjusted_close
            for price in store.daily_prices(conn, ticker, PRICES_FROM)
        }
        for ticker in tickers
    }
    announcements = {ticker: store.find_announcements(conn, ticker) for ticker in tickers}
    readings = {ticker: store.find_readings(conn, ticker) for ticker in tickers}
    dated = {(a.ticker, a.fiscal_quarter) for found in announcements.values() for a in found}
    return Stored(
        announcements={
            ticker: [
                announcement
                for announcement in announcements[ticker]
                if announcement_date(announcement.announced_at) >= VALIDATED_FROM
            ]
            for ticker in tickers
        },
        readings=readings,
        eps_results={ticker: store.find_eps_results(conn, ticker) for ticker in tickers},
        closes=closes,
        trading_days=sorted({day for days in closes.values() for day in days}),
        undated_readings=sum(
            (reading.ticker, reading.fiscal_quarter) not in dated
            for found in readings.values()
            for reading in found
        ),
    )


def measure(stored: Stored, *, instructions: str) -> tuple[list[MeasuredCall], dict[str, int]]:
    """Every call that can be measured at the main horizon, and the others counted by the
    first reason that rules each one out."""
    calls: list[MeasuredCall] = []
    excluded: Counter[str] = Counter()
    if stored.undated_readings:
        excluded["no announcement for the reading"] = stored.undated_readings
    for industry in VALIDATION_GROUP.values():
        for ticker in industry:
            for announcement in stored.announcements[ticker]:
                try:
                    calls.append(_measure_call(stored, announcement, industry, instructions))
                except Unmeasurable as reason:
                    excluded[str(reason)] += 1
    return calls, dict(excluded)


def _measure_call(
    stored: Stored,
    announcement: Announcement,
    industry: Sequence[str],
    instructions: str,
) -> MeasuredCall:
    """Measure one call; raises Unmeasurable with the reason it is left out."""
    ticker = announcement.ticker
    announced_on = announcement_date(announcement.announced_at)
    reading = _usable_reading(stored.readings[ticker], announcement, instructions)

    days = stored.trading_days
    entry = day_after_announcement(days, announcement.announced_at)
    main_exit = day_after_announcement(days, announcement.announced_at, later=MAIN_HORIZON)
    if entry is None or main_exit is None:
        raise Unmeasurable(_not_over(MAIN_HORIZON))
    if main_exit > macro_events.LISTED_UNTIL:
        raise ValidationFailure(
            f"the FOMC and CPI dates in macro_events.py end on {macro_events.LISTED_UNTIL}; "
            "add the later ones first"
        )
    main_return = peer_relative_return(stored.closes, ticker, industry, entry, main_exit)

    # The SEC can accept a release hours after it was published. When the EPS result says it came
    # before the open that day, the day's own close already holds the news.
    eps_result = matching_result(stored.eps_results[ticker], announced_on)
    before = close_before(days, announcement.announced_at)
    pre_market_start = False
    if (
        eps_result is not None
        and eps_result.report_time == "pre-market"
        and eps_result.reported_on == announced_on
    ):
        earlier = day_before_announcement(days, announcement.announced_at)
        pre_market_start = earlier != before
        before = earlier
    if before is None:
        raise Unmeasurable("no price on a needed Trading Day")
    reaction = peer_relative_return(stored.closes, ticker, industry, before, entry)
    eps = None if eps_result is None else eps_numbers(eps_result)
    baseline = baseline_avoids(eps, reading.release_guidance, reaction)

    return MeasuredCall(
        announced_on=announced_on,
        main_return=main_return,
        secondary_return=_secondary_return(stored, announcement, industry, entry),
        avoided_by=rules_avoiding(baseline=baseline, flagged=is_flagged(reading)),
        in_macro_week=macro_events.has_macro_event(announced_on, main_exit),
        eps_missing=eps is None,
        peer_announced=any(
            announced_on <= announcement_date(other.announced_at) <= main_exit
            for peer in industry
            if peer != ticker
            for other in stored.announcements[peer]
        ),
        pre_market_start=pre_market_start,
        accepted_later=eps_result is not None and eps_result.reported_on < announced_on,
        model=reading.model,
    )


def _usable_reading(
    readings: list[CallReading], announcement: Announcement, instructions: str
) -> CallReading:
    """The call's reading; raises Unmeasurable when there is none the validation may use."""
    quarter = announcement.fiscal_quarter
    reading = next((r for r in readings if r.fiscal_quarter == quarter), None)
    if reading is None:
        raise Unmeasurable("no reading")
    if reading.model != VALIDATED_MODEL:
        raise Unmeasurable("read by another model")
    if reading.instructions_hash != instructions:
        raise Unmeasurable("read under other instructions")
    # Without either text, "new in the call" was judged against less than for other calls.
    if not reading.had_release:
        raise Unmeasurable("no earnings release to compare with")
    if reading.release_accession != announcement.accession_number:
        raise Unmeasurable("read with a release replaced since")
    if not reading.had_previous_call:
        raise Unmeasurable("no previous call to compare with")
    return reading


def _secondary_return(
    stored: Stored, announcement: Announcement, industry: Sequence[str], entry: date
) -> float | str:
    """The return at the secondary horizon, or the reason there is none."""
    end = day_after_announcement(
        stored.trading_days, announcement.announced_at, later=SECONDARY_HORIZON
    )
    if end is None:
        return _not_over(SECONDARY_HORIZON)
    try:
        return peer_relative_return(stored.closes, announcement.ticker, industry, entry, end)
    except Unmeasurable as reason:
        return str(reason)


def _not_over(horizon: int) -> str:
    return f"{horizon} days not over yet"


def matching_result(results: list[EpsResult], announced_on: date) -> EpsResult | None:
    """The EPS result reported nearest the announcement, or None when none is near enough."""

    def distance(result: EpsResult) -> timedelta:
        return abs(result.reported_on - announced_on)

    nearest = min(results, key=distance, default=None)
    if nearest is None or distance(nearest) > timedelta(days=EPS_MATCH_DAYS):
        return None
    return nearest


def eps_numbers(result: EpsResult) -> tuple[Decimal, Decimal] | None:
    """The reported and the estimated EPS, or None when either is missing."""
    if result.reported_eps is None or result.estimated_eps is None:
        return None
    return result.reported_eps, result.estimated_eps


def baseline_avoids(
    eps: tuple[Decimal, Decimal] | None, guidance: Guidance, reaction: float
) -> bool:
    """Whether the published numbers alone warn. A missing EPS counts as not negative."""
    negatives = [
        eps is not None and eps[0] < eps[1],
        guidance is Guidance.LOWERED,
        reaction < 0,
    ]
    return sum(negatives) >= BASELINE_NEGATIVES


def rules_avoiding(*, baseline: bool, flagged: bool) -> frozenset[Rule]:
    avoids = {
        Rule.BASELINE: baseline,
        Rule.BASELINE_PLUS_SIGNALS: baseline or flagged,
        Rule.SIGNALS_ONLY: flagged,
    }
    return frozenset(rule for rule, avoided in avoids.items() if avoided)


def build_report(
    calls: list[MeasuredCall], excluded: dict[str, int], created_at: datetime
) -> ValidationReport:
    return ValidationReport(
        created_at=created_at,
        announced_from=VALIDATED_FROM,
        announced_to=max((call.announced_on for call in calls), default=None),
        calls=len(calls),
        excluded=excluded,
        round_trip_cost_percent=ROUND_TRIP_COST_PERCENT,
        models=sorted({call.model for call in calls}),
        results=[
            _rule_result(calls, rule, weeks, horizon)
            for horizon, weeks in REPORTED
            for rule in Rule
        ],
        improvements=[_improvement(calls, weeks, horizon) for horizon, weeks in REPORTED],
        notes=_notes(calls),
    )


def _outcomes(calls: list[MeasuredCall], rule: Rule, weeks: Weeks, horizon: int) -> list[Outcome]:
    return [
        Outcome(call.announced_on, rule in call.avoided_by, value)
        for call in calls
        if weeks is Weeks.ALL or call.in_macro_week == (weeks is Weeks.MACRO)
        if (value := call.return_at(horizon)) is not None
    ]


def _improvement(calls: list[MeasuredCall], weeks: Weeks, horizon: int) -> Improvement:
    baseline = _outcomes(calls, Rule.BASELINE, weeks, horizon)
    combined = _outcomes(calls, Rule.BASELINE_PLUS_SIGNALS, weeks, horizon)
    new = newly_avoided(baseline, combined)
    if new:
        change = spread_change(baseline, combined)
        low, high = spread_change_interval(baseline, combined) or (None, None)
    else:
        # The two rules are the same, even where neither has a spread; without a call there is
        # nothing to say.
        change, low, high = 0.0 if baseline else None, None, None
    return Improvement(
        weeks=weeks,
        trading_days=horizon,
        spread_change=change,
        low=low,
        high=high,
        newly_avoided=len(new),
    )


def _rule_result(calls: list[MeasuredCall], rule: Rule, weeks: Weeks, horizon: int) -> RuleResult:
    outcomes = _outcomes(calls, rule, weeks, horizon)
    avoided = [outcome.peer_relative for outcome in outcomes if outcome.avoided]
    kept = [outcome.peer_relative for outcome in outcomes if not outcome.avoided]
    kept_mean = mean(kept)
    low, high = spread_interval(outcomes) or (None, None)
    return RuleResult(
        rule=rule,
        weeks=weeks,
        trading_days=horizon,
        avoided=len(avoided),
        kept=len(kept),
        avoided_mean=mean(avoided),
        kept_mean=kept_mean,
        spread=spread(outcomes),
        spread_low=low,
        spread_high=high,
        avoided_lagging_share=mean([float(value < 0) for value in avoided]),
        kept_mean_after_costs=None if kept_mean is None else kept_mean - ROUND_TRIP_COST_PERCENT,
    )


RULE_NAMES = {
    Rule.BASELINE: "published numbers",
    Rule.BASELINE_PLUS_SIGNALS: "numbers + signals",
    Rule.SIGNALS_ONLY: "signals only",
}
NOT_CORRECTED_FOR = [
    "Not corrected for: a Peer that announces in the same days moves the peer mean with its own "
    "news.",
    "Not corrected for: calls announced in neighbouring weeks share Trading Days, most of all at "
    f"{SECONDARY_HORIZON} days. Only calls of the same week are treated as related, so the "
    "intervals may be too narrow.",
    "Not corrected for: with this few calls an interval leaves out zero by chance more often "
    "than the 5 times in 100 that 95% promises: about 9 to 17 times in 100 in our simulations of "
    "signals without any effect, most often with a single quarter of calls. Several intervals "
    "are shown, which adds to that.",
    "Not corrected for: the call's own time is unknown. Entry is at the close of the day after "
    "the announcement, so a call held later than that would let later information in.",
    "Not corrected for: the reaction ends at the close the entry is made at, so whoever follows "
    "the baseline decides at the same moment as they buy.",
    "Not corrected for: Peers are weighted equally, whatever their size or how strongly they move "
    "with the market.",
    "Not corrected for: the Companies were chosen in December 2026, after these calls, so ones "
    "that had shrunk or been delisted by then may be missing.",
]


def _notes(calls: list[MeasuredCall]) -> list[str]:
    not_at_secondary = Counter(
        call.secondary_return for call in calls if isinstance(call.secondary_return, str)
    )
    return [
        f"Measured at {MAIN_HORIZON} days but not at {SECONDARY_HORIZON}: "
        f"{_counts(not_at_secondary)}.",
        f"Without a matching EPS result, counted as not negative: "
        f"{sum(call.eps_missing for call in calls)} of {len(calls)}.",
        f"With a Peer announcing between the announcement and the {MAIN_HORIZON}-day exit: "
        f"{sum(call.peer_announced for call in calls)} of {len(calls)}.",
        f"Published before the open but accepted by the SEC later, so the reaction starts from "
        f"the previous Trading Day's close: {sum(call.pre_market_start for call in calls)} of "
        f"{len(calls)}.",
        "Accepted by the SEC on a later day than the results were reported, so the reaction may "
        f"miss the first move: {sum(call.accepted_later for call in calls)} of {len(calls)}.",
        *NOT_CORRECTED_FOR,
    ]


def summarize(report: ValidationReport, prices_until: date) -> str:
    """The report as text, the main question first."""
    main_results = {
        result.rule: result
        for result in report.results
        if result.trading_days == MAIN_HORIZON and result.weeks is Weeks.ALL
    }
    improvement = next(
        improvement
        for improvement in report.improvements
        if improvement.trading_days == MAIN_HORIZON and improvement.weeks is Weeks.ALL
    )
    lines = [
        "Do the Call Signals help avoid lagging shares better than the published numbers alone?",
        f"{MAIN_HORIZON} Trading Days after entry, all weeks, {report.calls} calls. Spread: kept "
        "minus avoided calls, in points against Peers.",
        f"- Adding the signals changes the spread by {_number(improvement.spread_change)}, 95% "
        f"interval {_interval(improvement.low, improvement.high)} "
        f"(avoided by the signals alone: {improvement.newly_avoided})",
        f"  {_improvement_in_words(improvement)}",
        *_answer(main_results[Rule.BASELINE]),
        *_answer(main_results[Rule.BASELINE_PLUS_SIGNALS]),
        "",
        "What adding the signals changes, in points:",
        f"{'days':>4} {'weeks':<6} {'newly avoided':>13} {'change':>7} {'95% interval':>16}",
        *(
            f"{i.trading_days:>4} {i.weeks:<6} {i.newly_avoided:>13} "
            f"{_number(i.spread_change):>7} {_interval(i.low, i.high):>16}"
            for i in report.improvements
        ),
        "",
        f"All results (return against Peers in percent; costs assumed "
        f"{report.round_trip_cost_percent:.2f}% per round trip):",
        f"{'days':>4} {'weeks':<6} {'rule':<18} {'avoided':>7} {'kept':>5} {'avoided%':>8} "
        f"{'kept%':>7} {'after costs':>11} {'spread':>7} {'95% interval':>16} {'lagging':>7}",
        *(_row(result) for result in report.results),
        "",
        f"Announcements: from {report.announced_from}, measured up to "
        f"{report.announced_to or 'none'}; prices stored up to {prices_until}.",
        f"Models: {', '.join(report.models) or 'none'}.",
        f"Left out: {_counts(report.excluded)}.",
        "",
        "Notes:",
        *(f"- {note}" for note in report.notes),
        "This describes past calls. It is not investment advice.",
    ]
    return "\n".join(lines)


def _answer(result: RuleResult) -> list[str]:
    return [
        f"- {RULE_NAMES[result.rule]}: spread {_number(result.spread)}, 95% interval "
        f"{_interval(result.spread_low, result.spread_high)} "
        f"({result.avoided} avoided, {result.kept} kept)",
        f"  {_in_words(result)}",
    ]


TOO_SMALL = (
    f"The sample is too small to tell: an interval needs {MIN_CALLS_PER_SIDE} calls on each side, "
    f"spread over enough weeks (at least {MIN_WEEKS})."
)


TOO_FEW_NEW = (
    "The sample is too small to tell: an interval for the change needs at least "
    f"{MIN_NEWLY_AVOIDED} calls avoided by the signals alone, in at least "
    f"{MIN_NEWLY_AVOIDED_WEEKS} weeks, and an interval for both rules."
)


def _improvement_in_words(improvement: Improvement) -> str:
    if improvement.spread_change is None:
        return TOO_SMALL
    if improvement.newly_avoided == 0:
        return (
            "The signals changed nothing: they avoided no call that the published numbers had "
            "not already avoided."
        )
    if improvement.low is None or improvement.high is None:
        return TOO_FEW_NEW
    if improvement.low <= 0 <= improvement.high:
        return "The interval includes zero, so the change may be chance: no improvement is shown."
    if improvement.low > 0:
        return "In this sample the signals improved on the numbers; an early indication only."
    return "In this sample the signals made the result worse than the numbers alone."


def _in_words(result: RuleResult) -> str:
    if result.spread_low is None or result.spread_high is None:
        return TOO_SMALL
    if result.spread_low <= 0 <= result.spread_high:
        return "The interval includes zero, so this may be chance: no effect is shown."
    if result.spread_low > 0:
        return "In this sample the avoided calls lagged the kept ones; an early indication only."
    return "In this sample the avoided calls did better than the kept ones, against the rule's aim."


def _row(result: RuleResult) -> str:
    share = result.avoided_lagging_share
    return (
        f"{result.trading_days:>4} {result.weeks:<6} {RULE_NAMES[result.rule]:<18} "
        f"{result.avoided:>7} {result.kept:>5} {_number(result.avoided_mean):>8} "
        f"{_number(result.kept_mean):>7} {_number(result.kept_mean_after_costs):>11} "
        f"{_number(result.spread):>7} {_interval(result.spread_low, result.spread_high):>16} "
        f"{'-' if share is None else f'{share:.0%}':>7}"
    )


def _number(value: float | None) -> str:
    return "-" if value is None else f"{value:+.2f}"


def _interval(low: float | None, high: float | None) -> str:
    return "none" if low is None or high is None else f"{low:+.2f} to {high:+.2f}"


def _counts(reasons: dict[str, int]) -> str:
    return ", ".join(f"{reason} ({count})" for reason, count in sorted(reasons.items())) or "none"
