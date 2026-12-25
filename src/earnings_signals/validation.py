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
from earnings_signals.calls import (
    EPS_MATCH_DAYS,
    Announcement,
    EpsResult,
    FiscalQuarter,
    eastern_date,
    matching_result,
    reported_earlier,
)
from earnings_signals.checks import check_results, improvement_between
from earnings_signals.groups import VALIDATION_GROUP
from earnings_signals.readings import instructions_hash, require_tables
from earnings_signals.release_instructions import release_instructions_hash
from earnings_signals.release_numbers import (
    EpsBasis,
    OutlookState,
    next_quarter_change,
    outlook_state,
    release_eps,
)
from earnings_signals.release_reading import FigureName, ReleaseReading, current_reading
from earnings_signals.returns import (
    MIN_CALLS_PER_SIDE,
    MIN_NEWLY_AVOIDED,
    MIN_NEWLY_AVOIDED_WEEKS,
    MIN_PEERS,
    MIN_WEEKS,
    Closes,
    Outcome,
    PeerComparison,
    Unmeasurable,
    beta,
    compare_with_peers,
    day_after_announcement,
    is_in_time,
    last_day_before,
    mean,
    opening_gap,
    reaction_start,
    spread,
    spread_interval,
)
from earnings_signals.signals import (
    VALIDATED_FROM,
    VALIDATED_MODEL,
    CallReading,
    Guidance,
    caution_score,
    is_flagged,
)
from earnings_signals.trading_cost import POSITION_USD, trading_cost
from earnings_signals.validation_report import (
    CallResult,
    Check,
    CheckResult,
    HorizonReturn,
    Improvement,
    PeerReturn,
    Rule,
    RuleResult,
    SignalSeen,
    StoredEps,
    ValidationReport,
    Weeks,
)
from stock_agent import db
from stock_agent.db import DailyPrice
from stock_agent.error_text import first_line
from stock_agent.passing import Failure
from stock_agent.settings import DatabaseSettings, explain

# None of these is an option of the command: trying values until one looks good would fit the
# test to the past (ADR 0008). All were set on 2026-12-24, before any result existed, except
# PRICES_FROM and HEDGED_COST_FACTOR: they came with the Trading Cost, after a first result on
# 8 calls had been seen and before any cost was computed. The Checks came last, on 2026-12-25.

# Long enough before the first announcement to hold the 121 closes its Beta needs, even when it
# was reported a few days earlier than the SEC accepted it. The Trading Cost needs only 21.
PRICES_FROM = VALIDATED_FROM - timedelta(days=200)
# A week is the main measure: soon enough after the call to be about it. A month is secondary.
MAIN_HORIZON = 5
SECONDARY_HORIZON = 20
# A macro week is one with an event in the main horizon's window, a label that says nothing about
# the rest of the secondary one; and nearly every window of 20 days contains an event.
REPORTED = [(MAIN_HORIZON, weeks) for weeks in Weeks] + [(SECONDARY_HORIZON, Weeks.ALL)]
# Hedging with the Peers trades a second position of the same size.
HEDGED_COST_FACTOR = 2
# Two of EPS, guidance and reaction: one alone is common, all three together rare.
BASELINE_NEGATIVES = 2


@dataclass(frozen=True)
class NoReturn:
    """There is no return at a horizon; the reason, in plain words."""

    reason: str


@dataclass(frozen=True)
class MeasuredCall:
    """One call as the report shows it, with what the results and the notes need besides."""

    result: CallResult
    announced_on: date
    # Why the result has no secondary return; the call still counts at the main horizon.
    no_secondary: NoReturn | None
    in_macro_week: bool
    eps_missing: bool
    guidance_missing: bool
    peer_announced: bool
    # The reaction starts a day earlier than the SEC's time says: the release came pre-market.
    pre_market_start: bool
    # The SEC accepted the release on a later day than the EPS source says it was reported, so
    # the reaction may start after the news.
    accepted_later: bool
    model: str

    def return_at(self, horizon: int) -> float | None:
        found = self.result.main if horizon == MAIN_HORIZON else self.result.secondary
        return None if found is None else found.relative


@dataclass(frozen=True)
class Stored:
    """The Validation Group's rows, by ticker."""

    # Only those from VALIDATED_FROM on.
    announcements: dict[str, list[Announcement]]
    readings: dict[str, list[CallReading]]
    reading_times: dict[str, dict[FiscalQuarter, datetime]]
    # None for one in an older format.
    release_readings: dict[str, dict[FiscalQuarter, ReleaseReading | None]]
    eps_results: dict[str, list[EpsResult]]
    prices: dict[str, dict[date, DailyPrice]]
    # The Adjusted Closes among them.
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
            summary = _validate(conn, instructions_hash(), release_instructions_hash())
    except db.DatabaseUnreachable as error:
        print(f"signals-validate: {error}", file=sys.stderr)
        return 2
    except Failure as error:
        print(f"signals-validate: {error}", file=sys.stderr)
        return 2 if error.setup else 1
    except psycopg.Error as error:
        print(f"signals-validate: the database failed ({first_line(error)})", file=sys.stderr)
        return 1
    print(summary)
    return 0


def _validate(conn: psycopg.Connection, instructions: str, release_instructions: str) -> str:
    """Store a new Validation Report. Returns its summary; raises Failure."""
    require_tables(conn)
    try:
        stored = _load(conn)
    except ValidationError as error:
        # Its text quotes the row, and a row can hold a call's words.
        raise Failure(
            f"a stored {error.title} does not have the expected form; store it again"
        ) from None
    if not any(stored.announcements.values()):
        raise Failure(
            f"no Validation Group announcement from {VALIDATED_FROM} on is stored; run "
            "`uv run signals-ingest-announcements` first"
        )
    if not stored.trading_days:
        raise Failure(
            "no Validation Group prices are stored; run `uv run stock-ingest-prices` first"
        )
    calls, excluded = measure(
        stored, instructions=instructions, release_instructions=release_instructions
    )
    report = build_report(calls, excluded, datetime.now(UTC))
    store.save_report(conn, report)
    return summarize(report, stored.trading_days[-1])


def _load(conn: psycopg.Connection) -> Stored:
    tickers = [ticker for industry in VALIDATION_GROUP.values() for ticker in industry]
    prices = {
        ticker: {
            price.trading_day: price for price in store.daily_prices(conn, ticker, PRICES_FROM)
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
                if eastern_date(announcement.announced_at) >= VALIDATED_FROM
            ]
            for ticker in tickers
        },
        readings=readings,
        # Loaded after the readings: a call read again in between then looks late, never early.
        reading_times={ticker: store.reading_times(conn, ticker) for ticker in tickers},
        release_readings={ticker: store.find_release_readings(conn, ticker) for ticker in tickers},
        eps_results={ticker: store.find_eps_results(conn, ticker) for ticker in tickers},
        prices=prices,
        closes={
            ticker: {day: price.adjusted_close for day, price in days.items()}
            for ticker, days in prices.items()
        },
        trading_days=sorted({day for days in prices.values() for day in days}),
        undated_readings=sum(
            (reading.ticker, reading.fiscal_quarter) not in dated
            for found in readings.values()
            for reading in found
        ),
    )


def measure(
    stored: Stored, *, instructions: str, release_instructions: str
) -> tuple[list[MeasuredCall], dict[str, int]]:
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
                    reading = _usable_reading(stored.readings[ticker], announcement, instructions)
                    release = _usable_release_reading(stored, announcement, release_instructions)
                    calls.append(_measure_call(stored, announcement, industry, reading, release))
                except Unmeasurable as reason:
                    excluded[str(reason)] += 1
    return calls, dict(excluded)


def _measure_call(
    stored: Stored,
    announcement: Announcement,
    industry: Sequence[str],
    reading: CallReading,
    release: ReleaseReading | None,
) -> MeasuredCall:
    """Measure one call; raises Unmeasurable with the reason it is left out. `release` counts in
    the Checks alone, never in the main result."""
    ticker = announcement.ticker
    announced_on = eastern_date(announcement.announced_at)

    days = stored.trading_days
    entry = day_after_announcement(days, announcement.announced_at)
    main_exit = day_after_announcement(days, announcement.announced_at, later=MAIN_HORIZON)
    if entry is None or main_exit is None:
        raise Unmeasurable(_not_over(MAIN_HORIZON))
    if main_exit > macro_events.LISTED_UNTIL:
        raise Failure(
            f"the FOMC and CPI dates in macro_events.py end on {macro_events.LISTED_UNTIL}; "
            "add the later ones first"
        )
    main = compare_with_peers(stored.closes, ticker, industry, entry, main_exit)

    eps_result = matching_result(stored.eps_results[ticker], announced_on)
    before, pre_market_start = reaction_start(days, announcement.announced_at, eps_result)
    if before is None:
        raise Unmeasurable("no price on a needed Trading Day")
    reaction = compare_with_peers(stored.closes, ticker, industry, before, entry)
    eps = None if eps_result is None else eps_result.numbers
    baseline = baseline_avoids(eps, reading.release_guidance, reaction.relative)

    outlook = outlook_state(reading.release_guidance, release)
    outlook_warns = new_period_outlook_warns(outlook, release)
    own_eps = release_eps(release)
    estimate = _stored_estimate(stored.eps_results[ticker], announced_on, eps_result)

    announced_peers = {
        peer
        for peer in industry
        if peer != ticker
        for other in stored.announcements[peer]
        if announced_on <= eastern_date(other.announced_at) <= main_exit
    }
    secondary = _secondary_return(stored, announcement, industry, entry)
    avoided_by = rules_avoiding(baseline=baseline, flagged=is_flagged(reading))
    read_at = stored.reading_times[ticker][reading.fiscal_quarter]
    # The last close before the news: neither the Trading Cost nor Beta may see a later one.
    quiet_until: date | None = before
    accepted_later = reported_earlier(eps_result, announced_on)
    if eps_result is not None and accepted_later:
        # The close the reaction starts from may already hold the news.
        quiet_until = last_day_before(days, eps_result.reported_on)
    own_beta = (
        None if quiet_until is None else beta(days, stored.closes, ticker, industry, quiet_until)
    )
    result = CallResult(
        ticker=ticker,
        fiscal_quarter=announcement.fiscal_quarter,
        announced_at=announcement.announced_at,
        entry_day=entry,
        main=_horizon_return(main, MAIN_HORIZON, main_exit),
        secondary=None if isinstance(secondary, NoReturn) else secondary,
        peers=[
            PeerReturn(ticker=peer, percent=percent, announced=peer in announced_peers)
            for peer, percent in main.peers.items()
        ],
        relative_without_announcing=_relative_without(main, announced_peers),
        beta=own_beta,
        relative_beta_adjusted=None if own_beta is None else main.own - own_beta * main.peers_mean,
        signals=[
            SignalSeen(kind=signal.kind, new_in_call=signal.new_in_call)
            for signal in reading.signals
        ],
        eps=None
        if estimate is None
        else StoredEps(reported=None if eps is None else eps[0], estimated=estimate),
        release_guidance=reading.release_guidance,
        outlook=outlook,
        next_quarter_change=next_quarter_change(release),
        release_eps=own_eps,
        release_eps_basis=_release_eps_basis(release),
        reaction=reaction.own,
        reaction_vs_peers=reaction.relative,
        caution_score=caution_score(reading),
        avoided_by=[rule for rule in Rule if rule in avoided_by],
        avoided_with_new_period_outlook=None
        if outlook_warns is None
        else _two_warn(_eps_warns(eps), outlook_warns, reaction.relative < 0),
        avoided_with_release_eps=None
        if own_eps is None
        else baseline_avoids(
            None if estimate is None else (own_eps, estimate),
            reading.release_guidance,
            reaction.relative,
        ),
        read_at=read_at,
        in_time=is_in_time(read_at, announcement.announced_at, entry),
        opening_gap=opening_gap(stored.prices[ticker], days, announcement.announced_at, eps_result),
        cost_percent=None
        if quiet_until is None
        else trading_cost(days, stored.prices[ticker], quiet_until),
    )
    return MeasuredCall(
        result=result,
        announced_on=announced_on,
        no_secondary=secondary if isinstance(secondary, NoReturn) else None,
        in_macro_week=macro_events.has_macro_event(announced_on, main_exit),
        eps_missing=eps is None,
        guidance_missing=reading.release_guidance is Guidance.NONE,
        peer_announced=bool(announced_peers),
        pre_market_start=pre_market_start,
        accepted_later=accepted_later,
        model=reading.model,
    )


def _relative_without(comparison: PeerComparison, left_out: set[str]) -> float | None:
    """The return against the other Peers, or None when too few of them are left."""
    others = {peer: change for peer, change in comparison.peers.items() if peer not in left_out}
    return PeerComparison(comparison.own, others).relative if len(others) >= MIN_PEERS else None


def _horizon_return(comparison: PeerComparison, horizon: int, exit_day: date) -> HorizonReturn:
    return HorizonReturn(
        trading_days=horizon,
        exit_day=exit_day,
        own=comparison.own,
        peers_mean=comparison.peers_mean,
        relative=comparison.relative,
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


def _usable_release_reading(
    stored: Stored, announcement: Announcement, instructions: str
) -> ReleaseReading | None:
    """The Release Reading of the release stored now, or None when there is none made with the
    validated model and the current instructions."""
    reading = current_reading(
        stored.release_readings[announcement.ticker].get(announcement.fiscal_quarter),
        announcement.accession_number,
    )
    if (
        reading is None
        or reading.model != VALIDATED_MODEL
        or reading.instructions_hash != instructions
    ):
        return None
    return reading


def _gives_next_quarter_revenue(release: ReleaseReading) -> bool:
    """Whether the model found an outlook for it, also one that was refused."""
    name = FigureName.NEXT_QUARTER_REVENUE
    return name in release.refused or release.figure(name) is not None


def _release_eps_basis(release: ReleaseReading | None) -> EpsBasis | None:
    """Which figure `release_eps` takes."""
    if release is None or release_eps(release) is None:
        return None
    return EpsBasis.GAAP if release.eps_non_gaap is None else EpsBasis.NON_GAAP


def _stored_estimate(
    results: Sequence[EpsResult], announced_on: date, matched: EpsResult | None
) -> Decimal | None:
    """The estimate the main baseline uses, or else the nearest one stored without a reported
    figure, which only the Check with the release's own EPS can use."""
    if matched is not None:
        return matched.estimated_eps
    near = [
        (abs(result.reported_on - announced_on), result.estimated_eps)
        for result in results
        if result.estimated_eps is not None
    ]
    distance, estimate = min(near, default=(None, None))
    if distance is None or distance > timedelta(days=EPS_MATCH_DAYS):
        return None
    return estimate


def _secondary_return(
    stored: Stored, announcement: Announcement, industry: Sequence[str], entry: date
) -> HorizonReturn | NoReturn:
    end = day_after_announcement(
        stored.trading_days, announcement.announced_at, later=SECONDARY_HORIZON
    )
    if end is None:
        return NoReturn(_not_over(SECONDARY_HORIZON))
    try:
        comparison = compare_with_peers(stored.closes, announcement.ticker, industry, entry, end)
    except Unmeasurable as reason:
        return NoReturn(str(reason))
    return _horizon_return(comparison, SECONDARY_HORIZON, end)


def _not_over(horizon: int) -> str:
    return f"{horizon} days not over yet"


def baseline_avoids(
    eps: tuple[Decimal, Decimal] | None, guidance: Guidance, reaction: float
) -> bool:
    """Whether the published numbers alone warn. A missing EPS counts as not negative."""
    return _two_warn(_eps_warns(eps), guidance is Guidance.LOWERED, reaction < 0)


def _eps_warns(eps: tuple[Decimal, Decimal] | None) -> bool:
    return eps is not None and eps[0] < eps[1]


def _two_warn(eps: bool, outlook: bool, reaction: bool) -> bool:
    return eps + outlook + reaction >= BASELINE_NEGATIVES


def new_period_outlook_warns(outlook: OutlookState, release: ReleaseReading | None) -> bool | None:
    """The outlook condition of the New-period outlook Check. None when a figure it needs is not
    known. A first outlook that gives no revenue for the next quarter is known to give none, so
    it does not warn."""
    match outlook:
        case OutlookState.LOWERED:
            return True
        case OutlookState.RAISED | OutlookState.MAINTAINED | OutlookState.NONE:
            return False
        case OutlookState.NEW_PERIOD:
            change = next_quarter_change(release)
            if change is not None:
                return change < 0
            return None if release is None or _gives_next_quarter_revenue(release) else False
        case OutlookState.NOT_KNOWN:
            return None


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
    in_time = [call for call in calls if call.result.in_time]
    checks = check_results([call.result for call in calls], MAIN_HORIZON)
    return ValidationReport(
        created_at=created_at,
        announced_from=VALIDATED_FROM,
        announced_to=max((call.announced_on for call in calls), default=None),
        calls=len(calls),
        excluded=excluded,
        position_usd=POSITION_USD,
        models=sorted({call.model for call in calls}),
        results=[
            _rule_result(calls, rule, weeks, horizon)
            for horizon, weeks in REPORTED
            for rule in Rule
        ],
        improvements=[_improvement(calls, weeks, horizon) for horizon, weeks in REPORTED],
        in_time_results=[_rule_result(in_time, rule, Weeks.ALL, MAIN_HORIZON) for rule in Rule],
        in_time_improvement=_improvement(in_time, Weeks.ALL, MAIN_HORIZON),
        checks=checks,
        measured=sorted(
            (call.result for call in calls), key=lambda call: call.announced_at, reverse=True
        ),
        notes=[*_notes(calls), *_check_notes(checks, len(calls)), *NOT_CORRECTED_FOR],
    )


def _judged(
    calls: list[MeasuredCall], rule: Rule, weeks: Weeks, horizon: int
) -> list[tuple[MeasuredCall, Outcome]]:
    """The calls with a return at the horizon, each with what the rule did."""
    return [
        (call, Outcome(call.announced_on, rule in call.result.avoided_by, value))
        for call in calls
        if weeks is Weeks.ALL or call.in_macro_week == (weeks is Weeks.MACRO)
        if (value := call.return_at(horizon)) is not None
    ]


def _outcomes(calls: list[MeasuredCall], rule: Rule, weeks: Weeks, horizon: int) -> list[Outcome]:
    return [outcome for _, outcome in _judged(calls, rule, weeks, horizon)]


def _mean_after_costs(kept: list[tuple[float, float | None]], factor: int) -> float | None:
    """The mean of each return minus `factor` times its cost, or None when a cost is unknown:
    without that call it would be the mean of other calls than the one before costs."""
    after = [value - factor * cost for value, cost in kept if cost is not None]
    return mean(after) if len(after) == len(kept) else None


def _improvement(calls: list[MeasuredCall], weeks: Weeks, horizon: int) -> Improvement:
    baseline = _outcomes(calls, Rule.BASELINE, weeks, horizon)
    combined = _outcomes(calls, Rule.BASELINE_PLUS_SIGNALS, weeks, horizon)
    return improvement_between(baseline, combined, weeks, horizon)


def _rule_result(calls: list[MeasuredCall], rule: Rule, weeks: Weeks, horizon: int) -> RuleResult:
    judged = _judged(calls, rule, weeks, horizon)
    outcomes = [outcome for _, outcome in judged]
    avoided = [outcome.peer_relative for outcome in outcomes if outcome.avoided]
    kept = [outcome.peer_relative for outcome in outcomes if not outcome.avoided]
    kept_with_costs = [
        (outcome.peer_relative, call.result.cost_percent)
        for call, outcome in judged
        if not outcome.avoided
    ]
    low, high = spread_interval(outcomes) or (None, None)
    return RuleResult(
        rule=rule,
        weeks=weeks,
        trading_days=horizon,
        avoided=len(avoided),
        kept=len(kept),
        avoided_mean=mean(avoided),
        kept_mean=mean(kept),
        spread=spread(outcomes),
        spread_low=low,
        spread_high=high,
        avoided_lagging_share=mean([float(value < 0) for value in avoided]),
        kept_mean_after_costs=_mean_after_costs(kept_with_costs, 1),
        kept_mean_after_hedged_costs=_mean_after_costs(kept_with_costs, HEDGED_COST_FACTOR),
    )


RULE_NAMES = {
    Rule.BASELINE: "published numbers",
    Rule.BASELINE_PLUS_SIGNALS: "numbers + signals",
    Rule.SIGNALS_ONLY: "signals only",
}
# The main baseline in a sentence.
PUBLISHED_NUMBERS = "the published numbers"
CHECK_NAMES = {
    Check.REACTION_ONLY: "Reaction-only baseline",
    Check.WITHOUT_ANNOUNCING_PEERS: "Without announcing Peers",
    Check.BETA_ADJUSTED: "Adjusted for Beta",
    Check.NEW_PERIOD_OUTLOOK: "New-period outlook",
    Check.RELEASE_EPS: "EPS from the release",
}
NOT_CORRECTED_FOR = [
    "Not corrected for: a Peer that announces in the same days moves the peer mean with its own "
    "news. Only the Check without announcing Peers leaves such Peers out.",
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
    "Not corrected for: Peers are weighted equally, whatever their size, and the share is taken "
    "to move as strongly as they do. Only the Check adjusted for Beta drops the second assumption.",
    "Not corrected for: the Companies were chosen in December 2026, after these calls, so ones "
    "that had shrunk or been delisted by then may be missing.",
]


def _notes(calls: list[MeasuredCall]) -> list[str]:
    not_at_secondary = Counter(
        call.no_secondary.reason for call in calls if call.no_secondary is not None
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
        "miss the first move and no Opening Gap is given: "
        f"{sum(call.accepted_later for call in calls)} of {len(calls)}.",
        "With no outlook compared in the release (`none`: it gives none, or only a first one for a "
        "new period), so the baseline is weaker there: "
        f"{sum(call.guidance_missing for call in calls)} of {len(calls)}. The Check with the "
        "reaction-only baseline does not use guidance.",
        "Not In Time, so a backtest (the reading was not stored between the announcement and the "
        "close the validation enters at, so nobody could have acted on it): "
        f"{sum(not call.result.in_time for call in calls)} of {len(calls)}.",
        "Without a known Trading Cost, so a mean after costs that would include one is not given: "
        f"{sum(call.result.cost_percent is None for call in calls)} of {len(calls)}.",
        f"The Trading Cost is a rule of thumb for a position of USD {POSITION_USD:,}, from the "
        "share's volatility and volume before the announcement. It is not measured.",
        "The Trading Cost does not include the fee for borrowing the shares that a hedge sells.",
        "The avoided mean, the spread and the improvement are before costs. Hedging is assumed to "
        "cost twice the share's own Trading Cost, whatever the Peers' would be.",
        "A Peer counts as announcing on the day the SEC accepted its release. One that reported by "
        "the exit day but was accepted after it stays in the Check without announcing Peers.",
        "A Check that measures fewer calls than the main result differs from it in its calls too, "
        "not only in its rule.",
    ]


def _check_notes(checks: Sequence[CheckResult], measured: int) -> list[str]:
    """How much the two Checks on the release tested, of the `measured` calls."""
    notes = []
    for found in checks:
        name, left_out = CHECK_NAMES[found.check], measured - found.calls
        if found.check is Check.NEW_PERIOD_OUTLOOK:
            notes.append(
                f"Check {name}: {found.used} of its {found.calls} calls used a first outlook for "
                "the next quarter; the others are as in the main result. Left out because a figure "
                f"is not known: {left_out}. An outlook below the quarter just reported can be the "
                "season alone, which the Check cannot tell."
            )
        elif found.check is Check.RELEASE_EPS:
            notes.append(
                f"Check {name}: {found.used} of its {found.calls} calls used the release's figure; "
                "the others have no estimate, which counts as not negative, as in the main result: "
                f"{found.calls - found.used}. Left out because the release's figure is not known: "
                f"{left_out}."
            )
    return notes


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
        f"  {_improvement_in_words(improvement, PUBLISHED_NUMBERS)}",
        *_answer(main_results[Rule.BASELINE]),
        *_answer(main_results[Rule.BASELINE_PLUS_SIGNALS]),
        "",
        "Checks: the same question with one thing changed. Added on 2026-12-25, after a first "
        "result had been seen: only calls announced after that date are an honest test of them, "
        "and none replaces the answer above.",
        *(line for check in report.checks for line in _check_answer(check)),
        "",
        "What adding the signals changes, in points:",
        f"{'days':>4} {'weeks':<6} {'newly avoided':>13} {'change':>7} {'95% interval':>16}",
        *(
            f"{i.trading_days:>4} {i.weeks:<6} {i.newly_avoided:>13} "
            f"{_number(i.spread_change):>7} {_interval(i.low, i.high):>16}"
            for i in report.improvements
        ),
        "",
        f"All results (return against Peers in percent; costs estimated for each "
        f"call, for a position of USD {report.position_usd:,}; hedged: with its Peers, at twice "
        "the cost):",
        f"{'days':>4} {'weeks':<6} {'rule':<18} {'avoided':>7} {'kept':>5} {'avoided%':>8} "
        f"{'kept%':>7} {'after costs':>11} {'hedged':>7} {'spread':>7} "
        f"{'95% interval':>16} {'lagging':>7}",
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


def _check_answer(result: CheckResult) -> list[str]:
    """Under the minimum sample a Check shows its counts and no change."""
    name = CHECK_NAMES[result.check]
    if not result.calls:
        return [f"- {name} (0 calls)", f"  {TESTED_NOTHING}: it can measure no call."]
    if not result.used:
        return [
            f"- {name} ({result.calls} calls, none used what the Check changes)",
            f"  {TESTED_NOTHING}: in each of its calls it is the same as the main result.",
        ]
    improvement = result.improvement
    line = (
        f"- {name} ({result.calls} calls, {improvement.newly_avoided} avoided by the signals alone)"
    )
    if improvement.low is not None:
        line += (
            f": the signals change the spread by {_number(improvement.spread_change)}, 95% "
            f"interval {_interval(improvement.low, improvement.high)}"
        )
    baseline = "the reaction" if result.check is Check.REACTION_ONLY else PUBLISHED_NUMBERS
    return [line, f"  {_improvement_in_words(improvement, baseline)}"]


TESTED_NOTHING = "This Check has tested nothing yet"
TOO_SMALL = (
    f"The sample is too small to tell: an interval needs {MIN_CALLS_PER_SIDE} calls on each side, "
    f"spread over enough weeks (at least {MIN_WEEKS})."
)


TOO_FEW_NEW = (
    "The sample is too small to tell: an interval for the change needs at least "
    f"{MIN_NEWLY_AVOIDED} calls avoided by the signals alone, in at least "
    f"{MIN_NEWLY_AVOIDED_WEEKS} weeks, and an interval for both rules."
)


def _improvement_in_words(improvement: Improvement, baseline: str) -> str:
    if improvement.spread_change is None:
        return TOO_SMALL
    if improvement.newly_avoided == 0:
        return (
            f"The signals changed nothing: they avoided no call that {baseline} alone had not "
            "already avoided."
        )
    if improvement.low is None or improvement.high is None:
        return TOO_FEW_NEW
    if improvement.low <= 0 <= improvement.high:
        return "The interval includes zero, so the change may be chance: no improvement is shown."
    if improvement.low > 0:
        return f"In this sample the signals improved on {baseline} alone; an early indication only."
    return f"In this sample the signals made the result worse than {baseline} alone."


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
        f"{_number(result.kept_mean_after_hedged_costs):>7} "
        f"{_number(result.spread):>7} {_interval(result.spread_low, result.spread_high):>16} "
        f"{'-' if share is None else f'{share:.0%}':>7}"
    )


def _number(value: float | None) -> str:
    return "-" if value is None else f"{value:+.2f}"


def _interval(low: float | None, high: float | None) -> str:
    return "none" if low is None or high is None else f"{low:+.2f} to {high:+.2f}"


def _counts(reasons: dict[str, int]) -> str:
    return ", ".join(f"{reason} ({count})" for reason, count in sorted(reasons.items())) or "none"
