"""The Validation Report: what the validation computes and the page shows."""

from datetime import date
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, Field

from earnings_signals.calls import FiscalQuarter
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
    caution_score: int
    avoided_by: list[Rule]
    read_at: AwareDatetime
    in_time: bool = Field(
        description="Whether the reading was stored after the announcement and before the entry "
        "day's close. When false, "
        "the call is a backtest: nobody could have acted on its signals at entry."
    )
    opening_gap: float | None = Field(
        description="Percent from the last close before the announcement to the next open; null "
        "without that open."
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
    # Every measured call, newest announcement first.
    measured: list[CallResult]
    # What a reader must know to weigh the numbers, one plain sentence each: calls missing at 20
    # days, missing EPS estimates, and what the intervals do not correct for.
    notes: list[str]
