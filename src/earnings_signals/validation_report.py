"""The Validation Report: what the validation computes and the page shows."""

from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, Field

from earnings_signals.calls import FiscalQuarter
from earnings_signals.eps_basis import PairBasis
from earnings_signals.outlook_result import EpsCondition
from earnings_signals.release_numbers import NotCompared, OutlookState
from earnings_signals.signals import Guidance, SignalKind
from stock_agent.facts import Ticker


class Rule(StrEnum):
    BASELINE = "baseline"
    BASELINE_PLUS_SIGNALS = "baseline_plus_signals"
    SIGNALS_ONLY = "signals_only"


class Weeks(StrEnum):
    ALL = "all"
    MACRO = "macro"
    QUIET = "quiet"


class RuleResult(BaseModel):
    """How the calls a rule avoided did against the ones it kept. Every return is in percent,
    relative to the same-industry peers over the same Trading Days."""

    rule: Rule
    weeks: Weeks
    trading_days: int
    avoided: int
    kept: int
    avoided_mean: float | None
    kept_mean: float | None
    # Kept minus avoided: above zero when the rule avoided the weaker shares.
    spread: float | None
    spread_low: float | None = Field(description="Lower end of the 95% interval.")
    spread_high: float | None = Field(description="Upper end of the 95% interval.")
    avoided_lagging_share: float | None = Field(
        description="Share of avoided calls that did worse than their peers, 0 to 1."
    )
    # Null when the Trading Cost of a kept call is unknown.
    kept_mean_after_costs: float | None
    kept_mean_after_hedged_costs: float | None = Field(
        default=None, description="After buying the shares and hedging them with their peers."
    )


class Check(StrEnum):
    """One thing changed about the main question, at the main horizon and in all weeks. Added
    after a first result had been seen (ADR 0008), so none of them replaces the main result."""

    # The baseline avoids a call when its reaction against the Peers is below zero.
    REACTION_ONLY = "reaction_only"
    # The Peers' mean leaves out those that announce up to the exit day.
    WITHOUT_ANNOUNCING_PEERS = "without_announcing_peers"
    # The Peers' mean counts times the share's beta to it.
    BETA_ADJUSTED = "beta_adjusted"
    # When the release compares no outlook, the baseline's outlook condition is met if the
    # midpoint for the next quarter's revenue is below the revenue just reported.
    NEW_PERIOD_OUTLOOK = "new_period_outlook"
    # The baseline's EPS condition is met if the source's reported EPS is below the analysts'
    # estimate, and used only when both are shown to be on the Company's non-GAAP basis.
    ANALYSTS_ESTIMATE = "analysts_estimate"


class HorizonReturn(BaseModel):
    """What one share did from the entry day's close, in percent."""

    trading_days: int
    exit_day: date
    own: float
    peers_mean: float
    # Own minus the peers' mean: the figure the results average.
    relative: float


class PeerReturn(BaseModel):
    """One Peer over the main horizon."""

    ticker: Ticker
    percent: float
    announced: bool = Field(
        description="Whether it announced its own results from the announcement to the exit day."
    )


class SignalSeen(BaseModel):
    """One Call Signal, without its quotes: a report holds no transcript text."""

    kind: SignalKind
    new_in_call: bool


class StoredEps(BaseModel):
    """The outside source's figures for one quarter. It does not say on which basis they are."""

    reported: Decimal
    estimated: Decimal


class CallResult(BaseModel):
    """One measured call: what the results are made of."""

    ticker: Ticker
    fiscal_quarter: FiscalQuarter
    announced_at: AwareDatetime
    entry_day: date
    main: HorizonReturn
    secondary: HorizonReturn | None = Field(
        description="Null while its days are not over, or without a price it needs."
    )
    # Only those with a price on both days.
    peers: list[PeerReturn]
    relative_without_announcing: float | None = Field(
        description="The main horizon's own return minus the mean of the Peers that did not "
        "announce up to the exit day; null with too few of them."
    )
    beta: float | None = Field(
        description="Slope of the share's daily returns on its Peers' mean daily return, up to "
        "the last close before the announcement; null with too few prices."
    )
    relative_beta_adjusted: float | None = Field(
        description="The main horizon's own return minus beta times the Peers' mean; null "
        "without a beta."
    )
    signals: list[SignalSeen]
    eps_condition: EpsCondition = Field(
        description="The first of the published numbers: the Company's own EPS against the outlook "
        "it gave one quarter before."
    )
    eps: StoredEps | None = Field(
        description="For the Check with the analysts' estimate alone; null unless both are stored."
    )
    eps_pair_basis: PairBasis | None = Field(
        description="Whether the two of `eps` are on one basis, as the Company's own releases show "
        "it. The Check uses them only when `same`; null without `eps`."
    )
    release_guidance: Guidance
    outlook: OutlookState = Field(
        description="`release_guidance`, with a New-Period Outlook told from none at all."
    )
    next_quarter_change: float | None = Field(
        description="From the reported quarter's revenue to the midpoint of the next quarter's "
        "outlook, in percent; null when not known or not compared."
    )
    next_quarter_not_compared: NotCompared | None = Field(
        default=None, description="Why the two are not compared although both are known."
    )
    reaction: float = Field(
        description="The share's Price Change from the last close before the announcement to the "
        "entry day's close, in percent."
    )
    reaction_vs_peers: float
    caution_score: int
    avoided_by: list[Rule]
    avoided_by_old_definition: bool | None = Field(
        description="Whether the published numbers avoided the call by their definition up to "
        "2026-12-28, with the source's EPS below its estimate as the EPS condition. Null for a "
        "call announced after that day."
    )
    # What the baseline does under each of the two Checks that change one of its conditions. Null
    # when a figure it needs is not known: the call is then left out of that Check alone.
    avoided_with_new_period_outlook: bool | None
    avoided_with_analysts_estimate: bool
    read_at: AwareDatetime
    in_time: bool = Field(
        description="Whether the reading was stored after the announcement and before the entry "
        "day's close. When false, "
        "the call is a backtest: nobody could have acted on its signals at entry."
    )
    migrated: bool = Field(
        default=False,
        description="Whether the reading was taken over from the tables before the logs. Its time "
        "proves nothing, so it is never In Time and never on the Signal Card.",
    )
    opening_gap: float | None = Field(
        description="Percent from the last close before the announcement to the next open; null "
        "without that open, and when the release came while the market was open."
    )
    cost_percent: float | None = Field(
        description="Estimated cost of buying and selling the share once; null when a "
        "price or a volume it needs is missing."
    )


class Improvement(BaseModel):
    """The main question: what adding the Call Signals to the baseline changed. The two rules
    judge the same calls, so the interval resamples them together; comparing the two rules' own
    intervals would not answer it."""

    weeks: Weeks
    trading_days: int
    # The spread of baseline_plus_signals minus the baseline's, in percentage points: above
    # zero when the signals helped.
    spread_change: float | None
    low: float | None = Field(description="Lower end of the 95% interval.")
    high: float | None = Field(description="Upper end of the 95% interval.")
    # Calls only the signals avoided: with none, the two rules are the same.
    newly_avoided: int


class CheckResult(BaseModel):
    check: Check
    added_on: date = Field(
        description="Only calls announced after this day are an honest test of the Check."
    )
    # Calls the check can measure.
    calls: int
    used: int = Field(
        description="Those of `calls` in which the Check used what it changes. In the others it "
        "is the main result again, so with 0 it has tested nothing."
    )
    improvement: Improvement


class Increment(BaseModel):
    """What the signals add to the published numbers: among the calls the baseline keeps, those
    the signals flag against the others, at the main horizon (ADR 0008)."""

    flagged: int = Field(description="Kept by the baseline and flagged: the newly avoided calls.")
    flagged_weeks: int = Field(description="Different weeks in which those were announced.")
    flagged_not_in_time: int = Field(
        description="Those of `flagged` that are backtests: nobody could have acted on their "
        "signals at entry. They count like the others."
    )
    unflagged: int = Field(description="Kept by the baseline and not flagged.")
    overlap: int = Field(
        description="Avoided by the baseline and flagged as well, so in neither group. When every "
        "flagged call is, there is no increment to measure, which is not an increment of 0."
    )
    flagged_mean: float | None = Field(
        description="Mean return against the Peers, percent. Null, like the figures below, under "
        "the minimum sample: 10 flagged calls in 4 different weeks and 5 unflagged; and when these "
        "sit in too few of the weeks for an interval."
    )
    unflagged_mean: float | None
    value: float | None = Field(
        description="The unflagged mean minus the flagged one, in points. Above zero: the signals "
        "found laggards that the published numbers had missed."
    )
    low: float | None = Field(description="Lower end of the 95% interval.")
    high: float | None = Field(description="Upper end of the 95% interval.")


class Decision(StrEnum):
    """What the stopping rule says of the Caution Score."""

    NOT_YET = "not_yet"
    # The calls or the last day are reached, but nobody has confirmed the rule: none is made.
    DUE = "due"
    # The interval at the deciding call is above zero: the score stays as a filter.
    KEEP = "keep"
    # It is not: the score is retired and the quotes stay.
    RETIRE = "retire"
    # The time limit came first.
    NOT_MEASURED = "not_measured"


class WaitingCall(BaseModel):
    """A measured call that the stopping rule cannot use yet."""

    ticker: Ticker
    fiscal_quarter: FiscalQuarter
    release_of: FiscalQuarter = Field(
        description="The quarter whose stored Earnings Release has no reading that counts yet."
    )


class SignalCard(BaseModel):
    """What the signals are judged by, fixed before the calls that judge them. Only calls announced
    after `counted_after` are in any figure here."""

    fixed_on: date = Field(description="When the increment and the rule were written down.")
    eps_condition_fixed_on: date | None = Field(
        default=None,
        description="When the EPS condition of the published numbers got its present definition. "
        "Null in a report made before it was changed.",
    )
    confirmed_on: date | None = Field(
        description="When the developer confirmed the rule. Null: it is still a proposal."
    )
    known_at_confirmation: int | None = Field(
        default=None,
        description="Newly avoided calls known by the end of `confirmed_on`. Above 0 the rule was "
        "confirmed with a part of the result in sight, which weakens the test. Null while it is "
        "not confirmed.",
    )
    counted_after: date
    comparisons: int = Field(
        description="Intervals the whole report can show, the one of `decided_by` aside."
    )
    announced: int = Field(description="Calls of the Validation Group.")
    in_time: int = Field(description="Those of them with a reading that counts and was In Time.")
    waiting_for_release: list[WaitingCall] = Field(
        description="Measured calls that do not count yet: a release that their EPS condition "
        "needs is not read. It could still show that the published numbers avoid them."
    )
    read_too_late: int = Field(
        default=0,
        description="Measured calls that never count: they were read after the close of their "
        "fifth Trading Day, when the result could be seen, or their reading was taken over from "
        "the tables before the logs. They are in the main result.",
    )
    increment: Increment = Field(
        description="Of these calls alone, without those of the two counts above; interim, so no "
        "decision, while `decision` is `not_yet` or `due`."
    )
    needed: int = Field(description="Newly avoided calls the one decision needs.")
    ends_on: date = Field(description="The last day to reach them.")
    next_review_on: date | None = Field(
        description="Null once `decision` is due or made, and after the last review."
    )
    decision: Decision
    due_since: date | None = Field(
        default=None,
        description="The first day whose calls allowed a decision. Only what was known on it "
        "counts, so it does not depend on when the report was computed.",
    )
    decided_on: date | None = Field(
        description="Null while `decision` is `not_yet` or `due`, which waits for `confirmed_on`."
    )
    decided_by: Increment | None = Field(
        description="The increment the decision was made on. Later calls never change it."
    )


class Coverage(BaseModel):
    """How many of the calls announced in one week by one industry were read. Which transcripts are
    fetched first depends on dates, so an industry or a week can be over-represented."""

    industry: str
    week: date = Field(description="Its Monday, in US Eastern time.")
    announced: int
    read: int = Field(description="Those with a reading that counts.")
    in_time: int


class CallName(BaseModel):
    ticker: str
    fiscal_quarter: FiscalQuarter

    def __str__(self) -> str:
        return f"{self.ticker} {self.fiscal_quarter}"


class AwaitedPrices(BaseModel):
    """A share whose stored prices end while calls still need them. If it is no longer listed, they
    wait until its last Trading Day is entered in `DELISTED` in groups.py."""

    ticker: str
    last_price_on: date
    calls: list[CallName] = Field(
        description="Those not measured for it: its own, and those it is a Peer of."
    )
    holds_decision: bool = Field(
        description="Whether one of these calls counts for the stopping rule, which makes no "
        "decision until then."
    )


class EpsBasisRule(BaseModel):
    """The rule that says whether the source's EPS and estimate are on one basis."""

    number: int
    fixed_on: date


class ValidationReport(BaseModel):
    created_at: AwareDatetime
    announced_from: date
    announced_to: date | None
    # Calls measured at the main horizon.
    calls: int
    # Calls left out, by reason: every call of the Validation Group is measured or named here.
    excluded: dict[str, int]
    # The size of the position the Trading Costs are estimated for.
    position_usd: int
    models: list[str]
    results: list[RuleResult]
    improvements: list[Improvement]
    # The same, of the calls In Time alone, for all weeks at the main horizon.
    in_time_results: list[RuleResult]
    in_time_improvement: Improvement
    # One of each kind, in the order of Check.
    checks: list[CheckResult]
    # Every measured call, newest announcement first.
    measured: list[CallResult]
    # What a reader must know to weigh the numbers, one plain sentence each: calls missing at 20
    # days, missing EPS estimates, and what the intervals do not correct for.
    notes: list[str]
    # Those below are missing from a report stored before they existed.
    prices_awaited: list[AwaitedPrices] | None = Field(
        default=None,
        description="The shares whose missing prices keep calls from being measured, by ticker. "
        "Null: the report does not have it.",
    )
    eps_basis_rule: EpsBasisRule | None = Field(
        default=None,
        description="The rule behind every `eps_pair_basis` here. Null: the report does not have "
        "it.",
    )
    increment: Increment | None = Field(
        default=None, description="Of every measured call. Null: the report does not have it."
    )
    card: SignalCard | None = Field(default=None, description="Null: the report does not have it.")
    coverage: list[Coverage] | None = Field(
        default=None,
        description="Of the Validation Group, by week, then industry; only weeks with an "
        "announcement. Null: the report does not have it.",
    )
