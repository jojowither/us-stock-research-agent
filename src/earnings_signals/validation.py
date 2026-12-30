"""signals-validate: measure whether avoiding the calls a rule warns about would have avoided
shares that then lagged their Peers (ADR 0008). It reads Postgres only."""

import argparse
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta

import psycopg
from pydantic import AwareDatetime, BaseModel, TypeAdapter, ValidationError

from earnings_signals import macro_events, stopping_rule, store, trading_calendar
from earnings_signals.calls import (
    EPS_MATCH_DAYS,
    Announcement,
    EpsAgainstEstimate,
    EpsResult,
    eastern_date,
    matching_result,
    previous_quarter,
    reported_earlier,
)
from earnings_signals.checks import check_results, improvement_between, increment_of
from earnings_signals.eps_basis import RULE_SINCE as EPS_BASIS_RULE_SINCE
from earnings_signals.eps_basis import RULE_VERSION as EPS_BASIS_RULE_VERSION
from earnings_signals.eps_basis import PairBasis
from earnings_signals.groups import (
    DELISTED,
    LARGER_GROUP_FROM,
    VALIDATION_GROUP,
    counts_from,
    peer_group,
)
from earnings_signals.held_transcript import Doubt, HoldReason, in_words
from earnings_signals.listed_calls import StoredCompany
from earnings_signals.outlook_result import EpsCondition, NoResult, NoResults, eps_condition
from earnings_signals.price_reloads import (
    find_reloads,
    not_reloaded,
    reload_note,
    waiting_note,
)
from earnings_signals.reading_log import ChosenReading, Standing
from earnings_signals.readings import (
    chosen_call_readings,
    chosen_release_readings,
    require_tables,
    require_verdicts,
)
from earnings_signals.release_numbers import (
    COMPARED_WITHIN,
    EpsBasis,
    OutlookState,
    eps_basis_not_stated,
    next_quarter_change,
    next_quarter_not_compared,
    outlook_state,
)
from earnings_signals.release_reading import FigureName, ReleaseReading
from earnings_signals.returns import (
    MAIN_HORIZON,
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
    group_trading_days,
    last_day_before,
    mean,
    opening_gap,
    reaction_start,
    spread,
    spread_interval,
)
from earnings_signals.signals import (
    OUTLOOK_IN_RELEASE_SINCE,
    VALIDATED_FROM,
    CallReading,
    Guidance,
    caution_score,
    is_flagged,
)
from earnings_signals.source_changes import SourceChange, find_changes
from earnings_signals.stopping_rule import (
    DecisionMade,
    KnownCall,
    read_before_the_result,
    signal_card,
)
from earnings_signals.trading_cost import POSITION_USD, trading_cost
from earnings_signals.validation_report import (
    AwaitedPrices,
    CallName,
    CallResult,
    Check,
    CheckResult,
    Coverage,
    Decision,
    EpsBasisRule,
    HorizonReturn,
    Improvement,
    Increment,
    PeerReturn,
    Rule,
    RuleResult,
    SignalCard,
    SignalSeen,
    StoredEps,
    ValidationReport,
    WaitingCall,
    Weeks,
)
from stock_agent import db
from stock_agent.db import DailyPrice
from stock_agent.error_text import first_line
from stock_agent.passing import Failure
from stock_agent.price_checks import ByDay, by_day, closes_of, find_large_moves, find_swings
from stock_agent.settings import DatabaseSettings, explain

# None of these is an option of the command: trying values until one looks good would fit the
# test to the past (ADR 0008). All were set on 2026-12-24, before any result existed, except
# PRICES_FROM and HEDGED_COST_FACTOR: they came with the Trading Cost, after a first result on
# 8 calls had been seen and before any cost was computed. The Checks came last, on 2026-12-25.

# Long enough before the first announcement to hold the 121 closes its Beta needs, even when it
# was reported a few days earlier than the SEC accepted it. The Trading Cost needs only 21.
PRICES_FROM = VALIDATED_FROM - timedelta(days=200)
# A month, beside the week that is the main measure.
SECONDARY_HORIZON = 20
# A macro week is one with an event in the main horizon's window, a label that says nothing about
# the rest of the secondary one; and nearly every window of 20 days contains an event.
REPORTED = [(MAIN_HORIZON, weeks) for weeks in Weeks] + [(SECONDARY_HORIZON, Weeks.ALL)]
# Hedging with the Peers trades a second position of the same size.
HEDGED_COST_FACTOR = 2
# Two of EPS, guidance and reaction: one alone is common, all three together rare.
BASELINE_NEGATIVES = 2
# Up to this day the EPS condition was the source's reported EPS below its estimate, which can be on
# another basis (ADR 0008). Calls announced later are the only honest test of the one since.
EPS_CONDITION_SINCE = date(2026, 12, 28)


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
    guidance_missing: bool
    peer_announced: bool
    # The reaction starts a day earlier than the SEC's time says: the release came pre-market.
    pre_market_start: bool
    # The SEC accepted the release on a later day than the EPS source says it was reported, so
    # the reaction may start after the news.
    accepted_later: bool
    # The release does not say whether one of its own EPS figures is GAAP; None without a Release
    # Reading that counts.
    has_unstated_eps: bool | None
    # The source has since given another EPS, or another time of the announcement, than when the
    # call was read.
    eps_changed: bool
    announcement_changed: bool
    # The shares and days whose closes moved by more than a factor of 2 within the reaction or a
    # return of the call, its own or a Peer's.
    large_moves: frozenset[tuple[str, date]]
    # The same for a move by a quarter that the next day took back, on a day one of them starts or
    # ends on: between these days it changes no return.
    swings: frozenset[tuple[str, date]]
    model: str

    def return_at(self, horizon: int) -> float | None:
        found = self.result.main if horizon == MAIN_HORIZON else self.result.secondary
        return None if found is None else found.relative


@dataclass(frozen=True)
class AnnouncedCall:
    """One announcement, whether or not its call can be measured."""

    industry: str
    announced_on: date
    # Whether it has a reading that counts.
    read: bool
    in_time: bool


@dataclass(frozen=True)
class Stored:
    """The Validation Group's rows, by ticker."""

    # Only those from the day on from which the Company's calls count.
    announcements: dict[str, list[Announcement]]
    # By ticker and Fiscal Quarter.
    readings: dict[store.CallKey, ChosenReading[CallReading]]
    release_readings: dict[store.CallKey, ChosenReading[ReleaseReading]]
    eps_results: dict[str, list[EpsResult]]
    # When both figures were first there, by the end of the period; missing when not known.
    eps_complete_since: dict[str, dict[date, datetime]]
    prices: dict[str, ByDay[DailyPrice]]
    # The Adjusted Closes among them.
    closes: Closes
    # Days on which any of the Companies has a price; oldest first.
    trading_days: list[date]
    # Readings without an announcement of any date, so nobody knows when the call was.
    undated_readings: int
    # Those before that day, whose releases give the outlook for the first measured calls.
    earlier_announcements: Mapping[str, list[Announcement]] = field(default_factory=dict)
    # The calls whose transcript is held, and why.
    held: Mapping[store.CallKey, HoldReason] = field(default_factory=dict)
    # Those whose transcript is used although something speaks against it.
    doubted: Mapping[store.CallKey, HoldReason | Doubt] = field(default_factory=dict)
    # Every version the sources gave, by ticker.
    source_versions: Mapping[store.Source, Mapping[str, list[store.SourceVersion]]] = field(
        default_factory=dict
    )

    # The days on which a share's closes moved by more than a factor of 2, by ticker.
    large_moves: Mapping[str, Collection[date]] = field(default_factory=dict)
    # The days whose move by a quarter or more the next day took back, by ticker.
    swings: Mapping[str, Collection[date]] = field(default_factory=dict)

    def company(self, ticker: str) -> StoredCompany:
        return StoredCompany(
            ticker,
            [*self.earlier_announcements.get(ticker, []), *self.announcements[ticker]],
            self.release_readings,
            list(self.prices[ticker].values()),
        )

    def changes_after(
        self, read_at: datetime, source: store.Source, ticker: str
    ) -> list[SourceChange]:
        versions = self.source_versions.get(source, {}).get(ticker, [])
        return find_changes(versions, lambda version: version.recorded_at <= read_at)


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
            summary = _validate(conn)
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


def _now() -> datetime:
    return datetime.now(UTC)


def _validate(conn: psycopg.Connection) -> str:
    """Store a new Validation Report. Returns its summary; raises Failure."""
    require_tables(conn)
    require_verdicts(conn)
    try:
        # First, so that no history counts as stored again that `_load` did not see.
        reloads = find_reloads(conn)
        stored = _load(conn)
        made = decision_made(conn)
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
    calls, excluded = measure(stored)
    known = known_calls(stored, calls)
    now = _now()
    priced = [ticker for ticker, days in stored.closes.items() if days]
    notes = [
        *_changed_condition_notes(conn, calls),
        *_peer_group_notes(stored, calls),
        *_transcript_notes(stored),
        *_held_later_notes(conn, stored, calls),
        reload_note(priced, reloads, eastern_date(now)),
    ]

    def build(notes: Sequence[str], *, waits_for_reload: bool = False) -> ValidationReport:
        return build_report(
            calls,
            excluded,
            now,
            announced_calls(stored),
            known,
            made,
            notes,
            awaited=awaited_prices(stored),
            waits_for_reload=waits_for_reload,
        )

    report = build(notes)
    card = report.card
    if made is None and card is not None and card.decided_on and card.due_since:
        last_day, tickers = not_reloaded(known, card.due_since, priced, reloads)
        if tickers:
            report = build([waiting_note(last_day, tickers), *notes], waits_for_reload=True)
    store.save_report(conn, report)
    return summarize(report, stored.trading_days[-1])


def decision_made(conn: psycopg.Connection) -> DecisionMade | None:
    """The first decision any stored report holds. Read on its own, so that a report in an older
    format, or one without a card stored since, does not reopen it."""
    row = conn.execute(
        """
        SELECT report->'card' FROM earnings.validation_reports
        WHERE report->'card'->>'decision' NOT IN (%s, %s)
        ORDER BY created_at LIMIT 1
        """,
        (Decision.NOT_YET, Decision.DUE),
    ).fetchone()
    if row is None:
        return None
    try:
        return DecisionMade.model_validate(row[0])
    except ValidationError:
        raise Failure(
            "the decision on the Caution Score is stored in a form this version cannot read; it is "
            "made only once, so restore that Validation Report instead of deleting it"
        ) from None


def _load(conn: psycopg.Connection) -> Stored:
    tickers = [ticker for industry in VALIDATION_GROUP.values() for ticker in industry]
    prices = {ticker: by_day(store.daily_prices(conn, ticker, PRICES_FROM)) for ticker in tickers}
    announcements = {ticker: store.find_announcements(conn, ticker) for ticker in tickers}
    readings = chosen_call_readings(conn, tickers)
    dated = {(a.ticker, a.fiscal_quarter) for found in announcements.values() for a in found}

    def announced(*, early: bool) -> dict[str, list[Announcement]]:
        return {
            ticker: [
                a
                for a in announcements[ticker]
                if (eastern_date(a.announced_at) < counts_from(ticker)) is early
            ]
            for ticker in tickers
        }

    return Stored(
        announcements=announced(early=False),
        earlier_announcements=announced(early=True),
        readings=readings,
        release_readings=chosen_release_readings(conn, tickers),
        eps_results={ticker: store.find_eps_results(conn, ticker) for ticker in tickers},
        eps_complete_since={ticker: store.eps_complete_since(conn, ticker) for ticker in tickers},
        prices=prices,
        closes={ticker: closes_of(days) for ticker, days in prices.items()},
        trading_days=group_trading_days(prices),
        undated_readings=len(readings.keys() - dated),
        held=store.held_transcripts(conn, tickers),
        doubted=store.doubted_transcripts(conn),
        large_moves={ticker: find_large_moves(days.values()) for ticker, days in prices.items()},
        swings={ticker: find_swings(days.values()) for ticker, days in prices.items()},
        source_versions={source: store.source_versions(conn, source) for source in store.Source},
    )


def measure(stored: Stored) -> tuple[list[MeasuredCall], dict[str, int]]:
    """Every call that can be measured at the main horizon, and the others counted by the
    first reason that rules each one out."""
    calls: list[MeasuredCall] = []
    excluded: Counter[str] = Counter()
    if stored.undated_readings:
        excluded["no announcement for the reading"] = stored.undated_readings
    for announcement in _in_order(stored):
        try:
            calls.append(_measure_stored_call(stored, announcement))
        except Unmeasurable as reason:
            excluded[str(reason)] += 1
    return calls, dict(excluded)


def _in_order(stored: Stored) -> list[Announcement]:
    """The announcements that can be measured, industry by industry."""
    return [
        announcement
        for tickers in VALIDATION_GROUP.values()
        for ticker in tickers
        for announcement in stored.announcements[ticker]
    ]


def _measure_stored_call(stored: Stored, announcement: Announcement) -> MeasuredCall:
    """Raises Unmeasurable with the reason the call is left out."""
    reading, chosen = _usable_reading(stored, announcement)
    release = _usable_release_reading(stored, announcement)
    return _measure_call(stored, announcement, reading, chosen, release)


def known_calls(stored: Stored, calls: Sequence[MeasuredCall]) -> list[KnownCall]:
    """Since when the stopping rule may use each measured call: from its fifth day on, once the
    releases its EPS condition needs are read. A call that waits for one, or was read too late, has
    none. The main result takes every call as it stands."""
    measured = {(call.result.ticker, call.result.fiscal_quarter): call for call in calls}
    return [
        known
        for announcement in _in_order(stored)
        if (call := measured.get((announcement.ticker, announcement.fiscal_quarter))) is not None
        and read_before_the_result(call.result)
        for known in _known_versions(stored, announcement, call.result)
    ]


def _known_versions(stored: Stored, announcement: Announcement, now: CallResult) -> list[KnownCall]:
    """The call as it stood from its fifth day on and from each later day on which something it
    rests on arrived, so that a run in between and one a year later take the same."""
    fifth_day = now.main.exit_day
    arrivals = _arrivals(stored, announcement)
    days = sorted({fifth_day, *(arrival.day for arrival in arrivals if arrival.day > fifth_day)})
    versions = []
    for day, until in zip(days, [*days[1:], None], strict=True):
        call = now
        if until is not None:
            then = stored
            for arrival in arrivals:
                if arrival.day > day:
                    then = arrival.without(then)
            try:
                call = _measure_stored_call(then, announcement).result
            except Unmeasurable:
                continue
        if call.eps_condition.waits_for is None:
            versions.append(KnownCall(call, day, until))
    return versions


@dataclass(frozen=True)
class _Arrival:
    """The day something that a call rests on was stored, and what is stored without it."""

    day: date
    without: Callable[[Stored], Stored]


def _arrivals(stored: Stored, announcement: Announcement) -> list[_Arrival]:
    """Of the source's EPS, which can move the start of the reaction, of the announcement of the
    quarter before, and of both Release Readings. What has no known time counts as always there."""
    ticker, quarter = announcement.ticker, announcement.fiscal_quarter
    before = previous_quarter(quarter)
    found = []

    eps = matching_result(stored.eps_results[ticker], eastern_date(announcement.announced_at))
    since = None if eps is None else stored.eps_complete_since[ticker].get(eps.period_end)
    if since is not None:

        def without_eps(then: Stored) -> Stored:
            others = [result for result in then.eps_results[ticker] if result != eps]
            return replace(then, eps_results={**then.eps_results, ticker: others})

        found.append(_Arrival(eastern_date(since), without_eps))

    versions = stored.source_versions.get(store.Source.ANNOUNCEMENTS, {}).get(ticker, [])
    first = min((v.recorded_at for v in versions if v.item == before), default=None)
    if first is not None:

        def without_earlier(then: Stored) -> Stored:
            def others(
                announced: Mapping[str, list[Announcement]],
            ) -> dict[str, list[Announcement]]:
                kept = [a for a in announced.get(ticker, []) if a.fiscal_quarter != before]
                return {**announced, ticker: kept}

            return replace(
                then,
                announcements=others(then.announcements),
                earlier_announcements=others(then.earlier_announcements),
            )

        found.append(_Arrival(eastern_date(first), without_earlier))

    for key in ((ticker, before), (ticker, quarter)):
        chosen = stored.release_readings.get(key)
        if chosen is not None and chosen.counts:

            def without_reading(then: Stored, key: store.CallKey = key) -> Stored:
                others = {k: v for k, v in then.release_readings.items() if k != key}
                return replace(then, release_readings=others)

            found.append(_Arrival(eastern_date(chosen.read_at), without_reading))
    return found


def announced_calls(stored: Stored) -> list[AnnouncedCall]:
    """Every stored announcement of the Validation Group from the day on that its Company's calls
    count."""
    found = []
    for industry, tickers in VALIDATION_GROUP.items():
        for announcement in (a for ticker in tickers for a in stored.announcements[ticker]):
            announced_at = announcement.announced_at
            chosen = stored.readings.get((announcement.ticker, announcement.fiscal_quarter))
            read = chosen is not None and chosen.counts
            found.append(
                AnnouncedCall(
                    industry=industry,
                    announced_on=eastern_date(announced_at),
                    read=read,
                    in_time=chosen is not None
                    and read
                    and chosen.in_time(
                        announced_at,
                        # A call read in the last days has no price on its entry day yet.
                        day_after_announcement(stored.trading_days, announced_at)
                        or trading_calendar.entry_day(announced_at),
                    ),
                )
            )
    return found


def _measure_call(
    stored: Stored,
    announcement: Announcement,
    reading: CallReading,
    chosen: ChosenReading[CallReading],
    release: ReleaseReading | None,
) -> MeasuredCall:
    """Measure one call; raises Unmeasurable with the reason it is left out."""
    ticker = announcement.ticker
    announced_on = eastern_date(announcement.announced_at)
    industry = peer_group(ticker, announced_on)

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
    if shares_behind(stored.closes, industry, main_exit):
        raise Unmeasurable(PRICES_BEHIND)
    main = compare_with_peers(stored.closes, ticker, industry, entry, main_exit)

    eps_result = matching_result(stored.eps_results[ticker], announced_on)
    before, pre_market_start = reaction_start(days, announcement.announced_at, eps_result)
    if before is None:
        raise Unmeasurable("no price on a needed Trading Day")
    reaction = compare_with_peers(stored.closes, ticker, industry, before, entry)
    company = stored.company(ticker)
    outlook_result = company.outlook_result(announcement.fiscal_quarter)
    if outlook_result is None:
        raise ValueError(f"{ticker} {announcement.fiscal_quarter} is measured but not announced")
    own_eps = eps_condition(outlook_result, announcement.fiscal_quarter)
    lowered = reading.release_guidance is Guidance.LOWERED
    fell = reaction.relative < 0
    baseline = baseline_avoids(own_eps.warns, lowered, fell)

    pair = None if eps_result is None else eps_result.numbers
    eps = None if pair is None else EpsAgainstEstimate(reported=pair[0], estimated=pair[1])
    basis = company.eps_pair(announcement.fiscal_quarter, eps).basis
    missed_the_estimate = eps is not None and eps.reported < eps.estimated

    outlook = outlook_state(reading.release_guidance, release)
    outlook_warns = new_period_outlook_warns(outlook, release)

    announced_peers = {
        peer
        for peer in industry
        if peer != ticker
        for other in stored.announcements[peer]
        if announced_on <= eastern_date(other.announced_at) <= main_exit
    }
    secondary = _secondary_return(stored, announcement, industry, entry)
    avoided_by = rules_avoiding(baseline=baseline, flagged=is_flagged(reading))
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
        eps_condition=own_eps,
        eps=None if eps is None else StoredEps(reported=eps.reported, estimated=eps.estimated),
        eps_pair_basis=basis,
        release_guidance=reading.release_guidance,
        outlook=outlook,
        next_quarter_change=next_quarter_change(release),
        next_quarter_not_compared=next_quarter_not_compared(release),
        reaction=reaction.own,
        reaction_vs_peers=reaction.relative,
        caution_score=caution_score(reading),
        avoided_by=[rule for rule in Rule if rule in avoided_by],
        avoided_by_old_definition=baseline_avoids(missed_the_estimate, lowered, fell)
        if announced_on <= EPS_CONDITION_SINCE
        else None,
        avoided_with_new_period_outlook=None
        if outlook_warns is None
        else baseline_avoids(own_eps.warns, outlook_warns, fell),
        avoided_with_analysts_estimate=baseline_avoids(
            missed_the_estimate and basis is PairBasis.SAME, lowered, fell
        ),
        read_at=chosen.read_at,
        in_time=chosen.in_time(announcement.announced_at, entry),
        migrated=chosen.logged.migrated,
        opening_gap=opening_gap(stored.prices[ticker], days, announcement.announced_at, eps_result),
        cost_percent=None
        if quiet_until is None
        else trading_cost(days, stored.prices[ticker], quiet_until),
    )
    spans = [(before, entry, reaction.peers), (entry, main_exit, main.peers)]
    if isinstance(secondary, HorizonReturn):
        later = compare_with_peers(stored.closes, ticker, industry, entry, secondary.exit_day)
        spans.append((entry, secondary.exit_day, later.peers))
    return MeasuredCall(
        result=result,
        announced_on=announced_on,
        no_secondary=secondary if isinstance(secondary, NoReturn) else None,
        in_macro_week=macro_events.has_macro_event(announced_on, main_exit),
        guidance_missing=reading.release_guidance is Guidance.NONE,
        peer_announced=bool(announced_peers),
        pre_market_start=pre_market_start,
        accepted_later=accepted_later,
        has_unstated_eps=None
        if release is None
        else bool(eps_basis_not_stated(release, announcement)),
        eps_changed=_eps_changed(stored, announcement, chosen.read_at),
        announcement_changed=any(
            change.item == announcement.fiscal_quarter
            for change in stored.changes_after(chosen.read_at, store.Source.ANNOUNCEMENTS, ticker)
        ),
        large_moves=frozenset(
            (share, day)
            for start, end, peers in spans
            for share in {ticker, *peers}
            for day in stored.large_moves.get(share, ())
            if start < day <= end
        ),
        swings=frozenset(
            (share, day)
            for start, end, peers in spans
            for share in {ticker, *peers}
            for day in (start, end)
            if day in stored.swings.get(share, ())
        ),
        model=reading.model,
    )


def _eps_changed(stored: Stored, announcement: Announcement, read_at: datetime) -> bool:
    announced_on = eastern_date(announcement.announced_at)
    return any(
        abs(date.fromisoformat(str(value["reported_on"])) - announced_on)
        <= timedelta(days=EPS_MATCH_DAYS)
        for change in stored.changes_after(read_at, store.Source.EPS_RESULTS, announcement.ticker)
        for value in (change.old, change.new)
        if value is not None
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


# Why no reading of a call counts. One in an older format fails the run before.
NOT_COUNTED = {
    Standing.OTHER_MODEL: "read by another model",
    Standing.OTHER_INSTRUCTIONS: "read under other instructions",
    Standing.RELEASE_REPLACED: "read with a release replaced since",
    Standing.MISSED_A_TEXT: "read without a text that is stored by now",
    Standing.HELD_TRANSCRIPT: "read from a held transcript",
    Standing.HELD_PREVIOUS_TRANSCRIPT: "read with a held transcript as the previous call",
}
HELD = "the transcript is held"
PREVIOUS_HELD = "the previous call's transcript is held"
LEFT_OUT_BY_A_HOLD = {
    HELD,
    PREVIOUS_HELD,
    NOT_COUNTED[Standing.HELD_TRANSCRIPT],
    NOT_COUNTED[Standing.HELD_PREVIOUS_TRANSCRIPT],
}


def _usable_reading(
    stored: Stored, announcement: Announcement
) -> tuple[CallReading, ChosenReading[CallReading]]:
    """The call's reading that counts, alone and as it was chosen; raises Unmeasurable when
    there is none the validation may use."""
    ticker, quarter = announcement.ticker, announcement.fiscal_quarter
    chosen = stored.readings.get((ticker, quarter))
    # One made from a good version still counts.
    if (ticker, quarter) in stored.held and not (chosen is not None and chosen.counts):
        raise Unmeasurable(HELD)
    if chosen is None:
        raise Unmeasurable("no reading")
    if chosen.reading is None:
        raise Failure(
            "a stored CallReading does not have the expected form; run `uv run signals-read --redo`"
        )
    if not chosen.counts:
        raise Unmeasurable(NOT_COUNTED[chosen.standing])
    # Without either text, "new in the call" was judged against less than for other calls.
    if not chosen.reading.had_release:
        raise Unmeasurable("no earnings release to compare with")
    if not chosen.reading.had_previous_call:
        if (ticker, previous_quarter(quarter)) in stored.held:
            raise Unmeasurable(PREVIOUS_HELD)
        raise Unmeasurable("no previous call to compare with")
    return chosen.reading, chosen


def _usable_release_reading(stored: Stored, announcement: Announcement) -> ReleaseReading | None:
    """The Release Reading that counts, or None."""
    chosen = stored.release_readings.get((announcement.ticker, announcement.fiscal_quarter))
    return chosen.reading if chosen is not None and chosen.counts else None


def _gives_next_quarter_revenue(release: ReleaseReading) -> bool:
    """Whether the model found an outlook for it, also one that was refused."""
    name = FigureName.NEXT_QUARTER_REVENUE
    return name in release.refused or release.figure(name) is not None


def _secondary_return(
    stored: Stored, announcement: Announcement, industry: Sequence[str], entry: date
) -> HorizonReturn | NoReturn:
    end = day_after_announcement(
        stored.trading_days, announcement.announced_at, later=SECONDARY_HORIZON
    )
    if end is None:
        return NoReturn(_not_over(SECONDARY_HORIZON))
    if shares_behind(stored.closes, industry, end):
        return NoReturn(PRICES_BEHIND)
    try:
        comparison = compare_with_peers(stored.closes, announcement.ticker, industry, entry, end)
    except Unmeasurable as reason:
        return NoReturn(str(reason))
    return _horizon_return(comparison, SECONDARY_HORIZON, end)


PRICES_BEHIND = "the prices of the share or of a Peer are not stored up to the day it ends on"


def shares_behind(closes: Closes, tickers: Collection[str], day: date) -> list[str]:
    """Those whose stored prices end before `day`, although they are still listed. One whose prices
    were asked for later than the others' must not leave the Peers' mean for a few hours, and the
    result with it. A Company without any price is not among them: it is left out by name."""
    return [
        ticker
        for ticker in tickers
        if (stored := closes.get(ticker)) and max(stored) < min(day, DELISTED.get(ticker, day))
    ]


def awaited_prices(stored: Stored) -> list[AwaitedPrices]:
    """The shares whose stored prices end before a call that needs them can be measured, each with
    those calls: the ones with a usable reading whose five days are over."""
    waiting: defaultdict[str, list[Announcement]] = defaultdict(list)
    for announcement in _in_order(stored):
        try:
            _usable_reading(stored, announcement)
        except Unmeasurable:
            continue
        exit_day = day_after_announcement(
            stored.trading_days, announcement.announced_at, later=MAIN_HORIZON
        )
        if exit_day is None:
            continue
        industry = peer_group(announcement.ticker, eastern_date(announcement.announced_at))
        for ticker in shares_behind(stored.closes, industry, exit_day):
            waiting[ticker].append(announcement)
    return [
        AwaitedPrices(
            ticker=ticker,
            last_price_on=max(stored.closes[ticker]),
            calls=[CallName(ticker=c.ticker, fiscal_quarter=c.fiscal_quarter) for c in calls],
            holds_decision=any(stopping_rule.counts(eastern_date(c.announced_at)) for c in calls),
        )
        for ticker, calls in sorted(waiting.items())
    ]


def _not_over(horizon: int) -> str:
    return f"{horizon} days not over yet"


def baseline_avoids(eps_warns: bool, outlook_warns: bool, reaction_warns: bool) -> bool:
    """Whether the published numbers alone warn. A figure that is not known does not warn."""
    return eps_warns + outlook_warns + reaction_warns >= BASELINE_NEGATIVES


def new_period_outlook_warns(outlook: OutlookState, release: ReleaseReading | None) -> bool | None:
    """The outlook condition of the New-period outlook Check. None when a figure it needs is not
    known or the outlook is too far from the reported quarter to compare. A first outlook that
    gives no revenue for the next quarter is known to give none, so it does not warn."""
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
    calls: list[MeasuredCall],
    excluded: dict[str, int],
    created_at: datetime,
    announced: Sequence[AnnouncedCall],
    known: Sequence[KnownCall],
    made: DecisionMade | None,
    transcript_notes: Sequence[str] = (),
    awaited: Sequence[AwaitedPrices] = (),
    *,
    waits_for_reload: bool = False,
) -> ValidationReport:
    """`known` says since when the stopping rule may use each call; `made` is the decision an
    earlier report holds. `awaited`: the shares whose prices calls wait for.
    `waits_for_reload`: prices the decision rests on have to be stored again first."""
    in_time = [call for call in calls if call.result.in_time]
    checks = check_results([call.result for call in calls], MAIN_HORIZON)
    results = [call.result for call in calls]
    judged = [call for call in announced if stopping_rule.counts(call.announced_on)]
    measured = [call.result for call in calls if stopping_rule.counts(call.announced_on)]
    in_reach = [call for call in measured if read_before_the_result(call)]

    def card(comparisons: int) -> SignalCard:
        return signal_card(
            known,
            waiting=[
                WaitingCall(
                    ticker=call.ticker, fiscal_quarter=call.fiscal_quarter, release_of=release_of
                )
                for call in in_reach
                if (release_of := call.eps_condition.waits_for) is not None
            ],
            read_too_late=len(measured) - len(in_reach),
            announced=len(judged),
            in_time=sum(call.in_time for call in judged),
            comparisons=comparisons,
            eps_condition_fixed_on=EPS_CONDITION_SINCE,
            today=eastern_date(created_at),
            made=made,
            waits_for_prices=waits_for_reload or any(share.holds_decision for share in awaited),
        )

    report = ValidationReport(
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
        eps_basis_rule=EpsBasisRule(number=EPS_BASIS_RULE_VERSION, fixed_on=EPS_BASIS_RULE_SINCE),
        measured=sorted(
            (call.result for call in calls), key=lambda call: call.announced_at, reverse=True
        ),
        notes=[
            *_notes(calls),
            _selection_note(announced),
            _label_note(),
            *transcript_notes,
            *_check_notes(checks, results),
            *NOT_CORRECTED_FOR,
        ],
        prices_awaited=list(awaited),
        increment=increment_of(results),
        card=card(comparisons=0),
        coverage=coverage_of(announced),
    )
    # Counted on the finished report, so that an interval added anywhere in it counts as well.
    return report.model_copy(update={"card": card(comparisons=intervals_in(report))})


def intervals_in(part: object) -> int:
    """How many intervals a part of the report has room for, known or not."""
    if isinstance(part, list):
        return sum(intervals_in(item) for item in part)
    if not isinstance(part, BaseModel):
        return 0
    own = len({"low", "spread_low"} & type(part).model_fields.keys())
    # The decision rests on the card's own interval, as it was on an earlier day.
    return own + sum(intervals_in(value) for name, value in part if name != "decided_by")


def coverage_of(announced: Collection[AnnouncedCall]) -> list[Coverage]:
    groups: dict[tuple[date, str], list[AnnouncedCall]] = {}
    for call in announced:
        monday = call.announced_on - timedelta(days=call.announced_on.weekday())
        groups.setdefault((monday, call.industry), []).append(call)
    return [
        Coverage(
            industry=industry,
            week=week,
            announced=len(calls),
            read=sum(call.read for call in calls),
            in_time=sum(call.in_time for call in calls),
        )
        for (week, industry), calls in sorted(groups.items())
    ]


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
    Check.ANALYSTS_ESTIMATE: "Analysts' estimate",
}
# In the order of the notes. "Not known" never warns.
EPS_NOT_KNOWN: dict[NoResults | NoResult, str] = {
    NoResults.NO_OUTLOOK: "no EPS outlook was found in the release before",
    NoResults.NO_RELEASE_BEFORE: "no release is stored for the quarter before",
    NoResults.BEFORE_NOT_READ: "the release before is not read yet",
    NoResults.BEFORE_OUTDATED: "the release before has to be read again",
    NoResult.RESULT_NOT_READ: "the quarter's own release is not read yet",
    NoResult.RESULT_OUTDATED: "the quarter's own release has to be read again",
    NoResult.OUTLOOK_REFUSED: "the outlook did not match its quote",
    NoResult.RESULT_REFUSED: "the reported figure did not match its quote",
    NoResult.NOT_IN_RELEASE: "the release reports no EPS on the basis of the outlook",
    NoResult.SCOPE_CHANGED: "the scope has probably changed since the outlook",
    NoResult.SCOPE_NOT_CHECKED: "no revenue outlook to tell a change of scope by",
    NoResult.SHARE_SPLIT: "the shares were split in between",
    NoResult.SPLIT_NOT_CHECKED: "the prices do not tell whether the shares were split in between",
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
    "Not corrected for: the Companies were chosen in December 2026, so for calls announced by then "
    "ones that had shrunk or been delisted may be missing. The added Companies count only from "
    f"calls announced on or after {LARGER_GROUP_FROM}.",
]


def _notes(calls: list[MeasuredCall]) -> list[str]:
    not_at_secondary = Counter(
        call.no_secondary.reason for call in calls if call.no_secondary is not None
    )
    return [
        f"Measured at {MAIN_HORIZON} days but not at {SECONDARY_HORIZON}: "
        f"{_counts(not_at_secondary)}.",
        *_eps_condition_notes(calls),
        "The release does not say whether an EPS figure of its own is GAAP or non-GAAP, so that is "
        "the model's word alone: "
        f"{_known_calls_with(calls, lambda call: call.has_unstated_eps)}.",
        "The source changed its EPS result after the call was read. The Check with the analysts' "
        "estimate uses the new one, and so does the start of the reaction: "
        f"{_calls_with(calls, lambda call: call.eps_changed)}.",
        "The time of the announcement changed after the call was read; the reaction is measured "
        f"from the new one: {_calls_with(calls, lambda call: call.announcement_changed)}.",
        "Both closes moved by more than a factor of 2 in one day within the reaction or a return. "
        "A real crash can do this, and so can a split the source did not restate, so check the "
        "day; nothing is left out for it: "
        f"{_shares_and_days(calls, lambda call: call.large_moves)}.",
        "Both closes moved by a quarter or more and back the next day, on a day the reaction or a "
        "return starts or ends on. A real share can do this, and so can an error in the source, so "
        "check the day; nothing is left out for it: "
        f"{_shares_and_days(calls, lambda call: call.swings)}.",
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
        "Read after the close the validation enters at but before that of the fifth Trading Day, "
        "so whoever chose which calls to read could already see their first days' returns. They "
        "count all the same, on the signal card too: "
        f"{_calls_with(calls, _was_read_within_the_days)}.",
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


def _eps_condition_notes(calls: Sequence[MeasuredCall]) -> list[str]:
    """What the baseline's EPS condition said of each call, and what its definition up to
    EPS_CONDITION_SINCE would have."""

    def reason(call: MeasuredCall) -> NoResult | NoResults | None:
        return call.result.eps_condition.not_known

    def is_gaap(call: MeasuredCall) -> bool:
        condition = call.result.eps_condition
        return condition.against is not None and condition.basis is EpsBasis.GAAP

    not_known = [
        f"{words}: {_calls_with(calls, lambda call, why=why: reason(call) is why)}"
        for why, words in EPS_NOT_KNOWN.items()
        if any(reason(call) is why for call in calls)
    ]
    notes = [
        "The EPS condition of the published numbers: the Company's own EPS below the low end of "
        "the outlook it gave one quarter before. It warned for "
        f"{_calls_with(calls, lambda call: call.result.eps_condition.warns)}; compared as GAAP, "
        "since the outlook gave no non-GAAP EPS: "
        f"{_calls_with(calls, is_gaap)}.",
        f"The EPS condition is not known, so it does not warn, where {'; '.join(not_known)}."
        if not_known
        else "The EPS condition is known for every call.",
    ]
    pairs = [call for call in calls if call.result.eps_pair_basis is not None]

    def on(basis: PairBasis) -> str:
        return _calls_with(pairs, lambda call: call.result.eps_pair_basis is basis, name_all=True)

    notes.append(
        "The outside source does not say on which basis its EPS figures are. Of the measured calls "
        "with both figures, the Company's own releases show reported and estimated to be on "
        f"different bases for {on(PairBasis.DIFFERENT)}, and do not show their basis for "
        f"{on(PairBasis.NOT_SHOWN)}. Only the Check with the analysts' estimate uses the "
        "source's figures, and of none of these."
    )
    if known_then := [c.result for c in calls if c.result.avoided_by_old_definition is not None]:

        def said(avoided: bool | None) -> str:
            return "avoided" if avoided else "kept"

        decisions = "; ".join(
            f"{call.ticker} {call.fiscal_quarter} {said(call.avoided_by_old_definition)} before, "
            f"{said(Rule.BASELINE in call.avoided_by)} now"
            for call in sorted(known_then, key=lambda call: (call.ticker, call.fiscal_quarter))
        )
        notes.append(
            f"The EPS condition was changed on {EPS_CONDITION_SINCE}: before, it was the source's "
            "reported EPS below the analysts' estimate, and the two can be on different bases. The "
            "calls announced by then were known when the definition changed, so only calls "
            f"announced after {EPS_CONDITION_SINCE} are an honest test. The published numbers "
            f"under both definitions: {decisions}."
        )
    return notes


def _label_note() -> str:
    return (
        f"Since {OUTLOOK_IN_RELEASE_SINCE} a lowered outlook whose figures the release gives is "
        "not new in the call, even when the release does not call it lowered. That was decided "
        "after 29 calls had been measured, so only calls announced after that day are an honest "
        "test of it. A cut that a release shows only by a lower range, without comparing it, is "
        "counted neither by the signals nor by the published numbers. The model decides; when a "
        "range it calls new also stands in the release, it is asked about it once."
    )


def _selection_note(announced: Collection[AnnouncedCall]) -> str:
    return (
        "The calls read are no random sample of those announced: dates decide which transcripts "
        "are fetched first, and some calls have none. The result says nothing about the unread "
        f"ones. Read: {sum(call.read for call in announced)} of {len(announced)} announced calls."
    )


class MeasuredBefore(BaseModel):
    """What an earlier Validation Report holds of one call; the fields a spread needs."""

    class Main(BaseModel):
        relative: float

    announced_at: AwareDatetime
    main: Main
    avoided_by: list[Rule]


def _changed_condition_notes(conn: psycopg.Connection, calls: Sequence[MeasuredCall]) -> list[str]:
    """Names the calls whose EPS condition is not what it was when a report first had it settled:
    a release that was replaced or read under new instructions must not change a counted call
    unnoticed."""
    rows = conn.execute(
        """
        SELECT DISTINCT ON (call ->> 'ticker', call ->> 'fiscal_quarter')
            call ->> 'ticker', call ->> 'fiscal_quarter', created_at, call -> 'eps_condition'
        FROM earnings.validation_reports, jsonb_path_query(report, '$.measured[*]') AS call
        WHERE call ? 'eps_condition' AND call -> 'eps_condition' ->> 'waits_for' IS NULL
        ORDER BY call ->> 'ticker', call ->> 'fiscal_quarter', created_at
        """
    ).fetchall()
    now = {(c.result.ticker, c.result.fiscal_quarter): c.result.eps_condition for c in calls}
    changed = []
    for ticker, quarter, created_at, body in rows:
        if (ticker, quarter) not in now:
            continue
        try:
            is_same = EpsCondition.model_validate(body) == now[ticker, quarter]
        except ValidationError:
            is_same = False
        if not is_same:
            changed.append(
                f"{ticker} {quarter} (settled in the report of "
                f"{created_at.astimezone(UTC):%Y-%m-%d})"
            )
    if not changed:
        return []
    return [
        "The EPS condition is no longer what it was when a report first had it settled, because a "
        "release came late, was replaced or was read again under other instructions, or prices "
        "changed: "
        f"{', '.join(changed)}."
    ]


class _SpreadThen(BaseModel):
    """One line of an earlier report's results."""

    rule: Rule
    weeks: Weeks
    trading_days: int
    spread: float | None


def _held_later_notes(
    conn: psycopg.Connection, stored: Stored, calls: Sequence[MeasuredCall]
) -> list[str]:
    """Names the calls that an earlier report measured and that are left out now because of a hold:
    whoever holds a transcript then can already know the return."""
    left_out = {
        (ticker, announcement.fiscal_quarter)
        for ticker, announcements in stored.announcements.items()
        for announcement in announcements
        if _rests_on_a_held_transcript(stored, announcement)
    }
    rows = conn.execute(
        """
        SELECT DISTINCT ON (call ->> 'ticker', call ->> 'fiscal_quarter')
            call ->> 'ticker', call ->> 'fiscal_quarter', created_at, call, report -> 'results'
        FROM earnings.validation_reports, jsonb_path_query(report, '$.measured[*]') AS call
        ORDER BY call ->> 'ticker', call ->> 'fiscal_quarter', created_at DESC
        """
    ).fetchall()
    found = [row for row in rows if (row[0], row[1]) in left_out]
    if not found:
        return []
    names = ", ".join(
        f"{ticker} {quarter} (last measured in the report of {created_at.astimezone(UTC):%Y-%m-%d})"
        for ticker, quarter, created_at, *_ in found
    )
    said = (
        "Left out because of a Held Transcript only after an earlier report had measured them, so "
        f"when their return was already known: {names}. "
    )
    try:
        before = [MeasuredBefore.model_validate(row[3]) for row in found]
    except ValidationError:
        _, _, created_at, _, results = max(found, key=lambda row: row[2])
        return [
            f"{said}The result with them cannot be computed from that report. Its own "
            f"{MAIN_HORIZON}-day spreads on {created_at.astimezone(UTC):%Y-%m-%d} were: "
            f"{_spreads_then(results)}."
        ]
    parts = []
    for rule in Rule:
        without = _outcomes(list(calls), rule, Weeks.ALL, MAIN_HORIZON)
        those = [
            Outcome(eastern_date(call.announced_at), rule in call.avoided_by, call.main.relative)
            for call in before
        ]
        parts.append(
            f"{RULE_NAMES[rule]} {_number(spread([*without, *those]))} with them and "
            f"{_number(spread(without))} without"
        )
    return [
        f"{said}The {MAIN_HORIZON}-day spread, with their figures from that report: "
        f"{'; '.join(parts)}."
    ]


def _rests_on_a_held_transcript(stored: Stored, announcement: Announcement) -> bool:
    try:
        _usable_reading(stored, announcement)
    except Unmeasurable as reason:
        return str(reason) in LEFT_OUT_BY_A_HOLD
    return False


def _spreads_then(results: object) -> str:
    try:
        spreads = TypeAdapter(list[_SpreadThen]).validate_python(results)
    except ValidationError:
        return "not known"
    return (
        "; ".join(
            f"{RULE_NAMES[found.rule]} {_number(found.spread)}"
            for found in spreads
            if (found.weeks, found.trading_days) == (Weeks.ALL, MAIN_HORIZON)
        )
        or "not known"
    )


def _peer_group_notes(stored: Stored, calls: Sequence[MeasuredCall]) -> list[str]:
    """Which Peers the calls are compared with, and by name each one a mean lacks."""
    larger = sum(call.announced_on >= LARGER_GROUP_FROM for call in calls)
    missing: Counter[str] = Counter()
    for call in calls:
        result = call.result
        used = {result.ticker, *(peer.ticker for peer in result.peers)}
        missing.update({*peer_group(result.ticker, call.announced_on)} - used)
    named = [
        f"{ticker} ({_count(count, 'call')})"
        for ticker, count in sorted(missing.items())
        if stored.closes[ticker]
    ]
    if without := sorted(ticker for ticker in missing if not stored.closes[ticker]):
        named.append(f"without any stored price: {' '.join(without)}")
    notes = [
        f"The Peers changed on {LARGER_GROUP_FROM}: calls announced before it are compared with "
        "the first Companies of their industry, later ones with the larger industry chosen on "
        "2026-12-29. A result over both mixes the two. With more calls in each season, the "
        f"{stopping_rule.NEEDED} of the stopping rule come from fewer seasons, and so from fewer "
        "weeks, than with the first Companies alone. Compared with the larger industry: "
        f"{larger} of {len(calls)}.",
        "Peers left out of a call's mean, since they have no usable price on the day it starts or "
        f"ends: {', '.join(named) or 'none'}.",
    ]
    if DELISTED:
        gone = ", ".join(f"{ticker} (last on {day})" for ticker, day in sorted(DELISTED.items()))
        notes.append(f"Delisted since it was chosen, a Peer until then and not replaced: {gone}.")
    return notes


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _transcript_notes(stored: Stored) -> list[str]:
    def named(reasons: Mapping[store.CallKey, HoldReason | Doubt]) -> str:
        return "; ".join(
            f"{ticker} {quarter} ({in_words(reason)})"
            for (ticker, quarter), reason in sorted(reasons.items())
            if ticker in stored.announcements
        )

    notes = [f"Held Transcripts, which are never used: {named(stored.held) or 'none'}."]
    if doubted := named(stored.doubted):
        notes.append(
            "Used although something speaks against the transcript, too little to hold it or found "
            f"only after its verdict, which stands: {doubted}."
        )
    return notes


def _was_read_within_the_days(call: MeasuredCall) -> bool:
    return not call.result.in_time and read_before_the_result(call.result)


# A note names the calls it counts up to this many.
NAMED_CALLS = 10


def _calls_with(
    calls: Sequence[MeasuredCall],
    holds: Callable[[MeasuredCall], bool],
    *,
    name_all: bool = False,
) -> str:
    """ "2 of 9 (NVDA 2027Q3, AMD 2026Q4)"; more than NAMED_CALLS are only counted."""
    names = [f"{call.result.ticker} {call.result.fiscal_quarter}" for call in calls if holds(call)]
    named = (
        f" ({', '.join(sorted(names))})"
        if names and (name_all or len(names) <= NAMED_CALLS)
        else ""
    )
    return f"{len(names)} of {len(calls)}{named}"


def _shares_and_days(
    calls: Sequence[MeasuredCall], days_of: Callable[[MeasuredCall], Collection[tuple[str, date]]]
) -> str:
    """Each share and day with every call it is part of."""
    parts = []
    for share, day in sorted({move for call in calls for move in days_of(call)}):
        within = [call.result for call in calls if (share, day) in days_of(call)]
        names = [
            f"{result.ticker} {result.fiscal_quarter}"
            + ("" if result.ticker == share else " as a Peer")
            for result in within
        ]
        parts.append(f"{share} on {day} (in {', '.join(sorted(names))})")
    return "; ".join(parts) or "none"


def _known_calls_with(
    calls: Sequence[MeasuredCall], holds: Callable[[MeasuredCall], bool | None]
) -> str:
    """As `_calls_with`, over the calls for which the answer is known."""
    known = [call for call in calls if holds(call) is not None]
    if not known:
        return "not known, as no call has a current Release Reading"
    found = _calls_with(known, lambda call: bool(holds(call)))
    if not (unknown := len(calls) - len(known)):
        return found
    return f"{found}, and not known for {unknown} without a current Release Reading"


def _check_notes(checks: Sequence[CheckResult], measured: Sequence[CallResult]) -> list[str]:
    """How much the two Checks that change a condition tested, of the `measured` calls."""
    notes = []
    other_scope = sorted(
        f"{call.ticker} {call.fiscal_quarter}"
        for call in measured
        if call.outlook is OutlookState.NEW_PERIOD and call.next_quarter_not_compared is not None
    )
    named = (
        f" Left out because the outlook is more than {COMPARED_WITHIN}% above or below the quarter "
        "just reported, so the scope has probably changed, for example by a merger: "
        f"{', '.join(other_scope)}."
        if other_scope
        else ""
    )
    for found in checks:
        name, left_out = CHECK_NAMES[found.check], len(measured) - found.calls
        if found.check is Check.NEW_PERIOD_OUTLOOK:
            notes.append(
                f"Check {name}: {found.used} of its {found.calls} calls used a first outlook for "
                "the next quarter; the others are as in the main result. Left out because a figure "
                f"is not known: {left_out - len(other_scope)}.{named} An outlook "
                "below the quarter just reported can be the season alone, which the Check cannot "
                "tell."
            )
        elif found.check is Check.ANALYSTS_ESTIMATE:
            notes.append(
                f"Check {name}: {found.used} of its {found.calls} calls used the source's EPS and "
                "estimate; in the others the two are not shown to be on the Company's non-GAAP "
                "basis, so the EPS condition is not known and does not warn. The rule for this "
                f"is number {EPS_BASIS_RULE_VERSION}, fixed on {EPS_BASIS_RULE_SINCE}."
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
        "Checks: the same question with one thing changed. Each was added after results had "
        "been seen, so only calls announced after the day it was added are an honest test of it, "
        "and none replaces the answer above.",
        *(line for check in report.checks for line in _check_answer(check)),
        "",
        *_increment_lines(report.increment),
        "",
        *_card_lines(report.card),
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
        f"{'95% interval':>16} {'lagging':>8}",
        *(_row(result) for result in report.results),
        "",
        *_coverage_lines(report.coverage),
        "",
        f"Announcements: from {report.announced_from}, measured up to "
        f"{report.announced_to or 'none'}; prices stored up to {prices_until}.",
        f"Models: {', '.join(report.models) or 'none'}.",
        f"Left out: {_counts(report.excluded)}.",
        "",
        "Notes:",
        *(f"- {note}" for note in report.notes),
        "This describes past calls. It is not investment advice.",
        # Last, where a terminal ends, since nothing else reports it.
        *_awaited_lines(report),
    ]
    return "\n".join(lines)


def _awaited_lines(report: ValidationReport) -> list[str]:
    if not (awaited := report.prices_awaited):
        return []
    calls = len({str(call) for share in awaited for call in share.calls})
    is_open = report.card is None or report.card.decided_on is None
    held = is_open and any(share.holds_decision for share in awaited)
    return [
        "",
        f"WAITING FOR PRICES: {_count(calls, 'call')} {'is' if calls == 1 else 'are'} not measured"
        f"{', and no decision can be made' if held else ''}.",
        *(
            f"- {share.ticker} has no price after {share.last_price_on}: "
            f"{', '.join(map(str, share.calls))} {'waits' if len(share.calls) == 1 else 'wait'} "
            "for it."
            for share in awaited
        ),
        "Run `uv run stock-ingest-prices` first. A share that still has none afterwards may be no "
        "longer listed. Then enter its last Trading Day, from its Form 25 at the SEC, in DELISTED "
        "in src/earnings_signals/groups.py and run `uv run signals-validate` again. If that is the "
        "day of its last price:",
        *(
            f'    "{share.ticker}": date({day.year}, {day.month}, {day.day}),'
            for share in awaited
            for day in [share.last_price_on]
        ),
    ]


def _increment_lines(increment: Increment | None) -> list[str]:
    if increment is None:
        return ["Increment: this report does not have it."]
    return [
        "Increment, one more Check: among the calls the published numbers keep, the mean return of "
        "the unflagged ones minus that of the flagged, in points. Added on "
        f"{stopping_rule.FIXED_ON}, after 11 calls had been seen: only calls announced after that "
        "date are an honest test of it, and it does not replace the answer above.",
        f"- All measured calls: {_increment_figures(increment)}",
        f"  {_increment_in_words(increment)}",
    ]


def _increment_figures(increment: Increment) -> str:
    counts = (
        f"{increment.flagged} flagged (weeks: {increment.flagged_weeks}), "
        f"{increment.unflagged} not flagged, overlap {increment.overlap}"
    )
    if increment.value is None:
        return counts
    return (
        f"{_number(increment.value)}, 95% interval {_interval(increment.low, increment.high)} "
        f"({counts})"
    )


def _increment_in_words(increment: Increment) -> str:
    if increment.flagged == 0:
        if increment.overlap:
            return (
                "There is no increment to measure, which is not an increment of 0: the published "
                "numbers already avoid every flagged call."
            )
        return "There is no increment to measure: no call is flagged."
    if increment.low is None or increment.high is None:
        return (
            "The sample is too small to tell: an increment needs at least "
            f"{MIN_NEWLY_AVOIDED} flagged calls, in at least {MIN_NEWLY_AVOIDED_WEEKS} different "
            f"weeks, and {MIN_CALLS_PER_SIDE} that are not flagged, spread over enough weeks."
        )
    if increment.low <= 0 <= increment.high:
        return "The interval includes zero, so this may be chance: no increment is shown."
    if increment.low > 0:
        return (
            "In this sample the signals found laggards the published numbers had missed; an early "
            "indication only."
        )
    return (
        "In this sample the flagged calls did better than the others the numbers keep; an early "
        "indication only."
    )


def _card_lines(card: SignalCard | None) -> list[str]:
    if card is None:
        return ["Signal card: this report does not have it."]
    increment = card.increment
    lines = [f"Signal card: only calls announced after {card.counted_after} count here."]
    if card.confirmed_on is None:
        lines.append(
            "PROPOSAL: the developer still has to confirm this stopping rule, before the first "
            "announcement of January 2027."
        )
    else:
        already = card.known_at_confirmation or 0
        lines.append(
            f"The developer confirmed the stopping rule on {card.confirmed_on}. Newly avoided "
            f"calls known by then: {already}{', which weakens the test' if already else ''}."
        )
    rule = "The rule as proposed" if card.confirmed_on is None else "The rule"
    interim = (
        "interim, no decision"
        if card.decision in (Decision.NOT_YET, Decision.DUE)
        else "it decides nothing now"
    )
    eps_condition = (
        ""
        if card.eps_condition_fixed_on is None
        else f", its EPS condition on {card.eps_condition_fixed_on}"
    )
    return [
        *lines,
        f"- Definition fixed on {card.fixed_on}{eps_condition}. Comparisons in this report: "
        f"{card.comparisons} intervals.",
        f"- In Time: {card.in_time} of {card.announced} announced calls.",
        f"- Newly avoided: {increment.flagged} of the {card.needed} calls needed. Not In Time "
        f"among them, and counted all the same: {increment.flagged_not_in_time}. Overlap: "
        f"{increment.overlap}.",
        f"- Measured but not counted yet, since a release that their EPS condition needs is not "
        f"read yet: {_waiting(card)}.",
        "- Measured but never counted, since they were read only after the close of their fifth "
        f"Trading Day, or the time of the reading is not proven: {card.read_too_late}.",
        f"- Increment ({interim}): {_increment_figures(increment)}",
        f"  {_increment_in_words(increment)}",
        *_decision_lines(card),
        f"- {rule}: one decision, at {card.needed} newly avoided calls. With that many in too few "
        "weeks for an interval, it waits for one. If the lower end of the interval is then above "
        "0, the score stays as a filter; otherwise it is retired and the quotes stay. Without an "
        f"interval from {card.needed} calls by {card.ends_on}: could not be measured.",
        "- Only calls known on the day that allowed the decision count, and a day is looked at a "
        "week later, so the day of the run changes nothing. A call counts from its fifth day on, "
        "once the releases its EPS condition needs are read.",
        "- Only calls read before the close of their fifth Trading Day count, so nobody can choose "
        "what to read by the finished result.",
        "- Not passing means no evidence, not proof of no effect: 40 calls can only show a "
        "difference of about 4 points reliably. With a true effect of 3 points the score would "
        "be retired about 3 times in 10. Both are estimates from a simulation. It assumes that "
        "the shares of the Companies added for calls from 2027 on move about as much as those of "
        "the first 50; if they move more, a difference is missed more often.",
    ]


def _waiting(card: SignalCard) -> str:
    named = ", ".join(
        f"{call.ticker} {call.fiscal_quarter} for the release of {call.release_of}"
        for call in card.waiting_for_release
    )
    return f"{len(card.waiting_for_release)}{f' ({named})' if named else ''}"


def _decision_lines(card: SignalCard) -> list[str]:
    match card.decision:
        case Decision.NOT_YET:
            review = (
                f" Next review of the counts: {card.next_review_on}." if card.next_review_on else ""
            )
            return [f"- Decision: none yet.{review} Last day: {card.ends_on}."]
        case Decision.DUE:
            return [
                f"- Decision: due since {card.due_since}, waits for the developer's confirmation "
                "of the rule."
            ]
        case Decision.KEEP:
            answer = "the score stays as a filter"
        case Decision.RETIRE:
            answer = "the score is retired and the quotes stay"
        case Decision.NOT_MEASURED:
            answer = "could not be measured, and the validation ends"
    since = f" from the calls known on {card.due_since}" if card.due_since else ""
    lines = [f"- Decision of {card.decided_on}, made once{since}: {answer}."]
    if card.decided_by is not None:
        lines.append(
            f"  It rests on: {_increment_figures(card.decided_by)}; not In Time among the flagged: "
            f"{card.decided_by.flagged_not_in_time}."
        )
    return lines


def _coverage_lines(coverage: list[Coverage] | None) -> list[str]:
    """One line a week: the calls read of those announced, by industry."""
    if coverage is None:
        return ["Calls read of those announced: this report does not have it."]
    industries = sorted({row.industry for row in coverage})
    cells = {(row.week, row.industry): row for row in coverage}

    def line(label: str, rows: list[list[Coverage]]) -> str:
        counts = (
            f"{sum(r.read for r in part)} of {sum(r.announced for r in part)} "
            f"({sum(r.in_time for r in part)})"
            if part
            else "-"
            for part in rows
        )
        return f"{label:<10} " + " ".join(f"{count:>16}" for count in counts)

    return [
        "Calls read of those announced, by week of announcement (In Time in brackets). Dates alone "
        "decide which transcripts are fetched first, so a week or an industry can weigh more than "
        "its share:",
        f"{'week of':<10} " + " ".join(f"{industry:>16}" for industry in industries),
        *(
            line(
                str(week),
                [[cells[week, i]] if (week, i) in cells else [] for i in industries],
            )
            for week in sorted({row.week for row in coverage})
        ),
        line("all", [[row for row in coverage if row.industry == i] for i in industries]),
    ]


def _answer(result: RuleResult) -> list[str]:
    return [
        f"- {RULE_NAMES[result.rule]}: spread {_number(result.spread)}, 95% interval "
        f"{_interval(result.spread_low, result.spread_high)} "
        f"({result.avoided} avoided, {result.kept} kept)",
        f"  {_in_words(result)}",
    ]


def _check_answer(result: CheckResult) -> list[str]:
    """Under the minimum sample a Check shows its counts and no change."""
    name, added = CHECK_NAMES[result.check], f"added on {result.added_on}"
    if not result.calls:
        return [f"- {name} ({added}; 0 calls)", f"  {TESTED_NOTHING}: it can measure no call."]
    if not result.used:
        return [
            f"- {name} ({added}; {result.calls} calls, none used what the Check changes)",
            f"  {TESTED_NOTHING}: in each of its calls it is the same as the main result.",
        ]
    improvement = result.improvement
    line = (
        f"- {name} ({added}; {result.calls} calls, {improvement.newly_avoided} avoided by the "
        "signals alone)"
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
    return (
        f"{result.trading_days:>4} {result.weeks:<6} {RULE_NAMES[result.rule]:<18} "
        f"{result.avoided:>7} {result.kept:>5} {_number(result.avoided_mean):>8} "
        f"{_number(result.kept_mean):>7} {_number(result.kept_mean_after_costs):>11} "
        f"{_number(result.kept_mean_after_hedged_costs):>7} "
        f"{_number(result.spread):>7} {_interval(result.spread_low, result.spread_high):>16} "
        f"{_lagging(result):>8}"
    )


def _lagging(result: RuleResult) -> str:
    """The avoided calls that lagged: a percentage only where the sample is large enough for an
    interval, since 100% of two calls says next to nothing."""
    share = result.avoided_lagging_share
    if share is None:
        return "-"
    if result.spread_low is None:
        return f"{round(share * result.avoided)} of {result.avoided}"
    return f"{share:.0%}"


def _number(value: float | None) -> str:
    return "-" if value is None else f"{value:+.2f}"


def _interval(low: float | None, high: float | None) -> str:
    return "none" if low is None or high is None else f"{low:+.2f} to {high:+.2f}"


def _counts(reasons: dict[str, int]) -> str:
    return ", ".join(f"{reason} ({count})" for reason, count in sorted(reasons.items())) or "none"
