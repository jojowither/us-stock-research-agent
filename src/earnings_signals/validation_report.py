"""The Validation Report: what the validation computes and the page shows."""

from datetime import date
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, Field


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
    kept_mean_after_costs: float | None


class ValidationReport(BaseModel):
    created_at: AwareDatetime
    announced_from: date
    announced_to: date | None
    # Calls measured at the main horizon.
    calls: int
    # Calls left out, by reason: every call of the Validation Group is measured or named here.
    excluded: dict[str, int]
    round_trip_cost_percent: float
    models: list[str]
    results: list[RuleResult]
