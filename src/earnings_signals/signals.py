"""A Call Reading: the Call Signals a model found in an Earnings Call, and the fixed formula
that scores them (ADR 0008)."""

from datetime import date
from enum import StrEnum
from typing import Any

from pydantic import (
    BaseModel,
    Field,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
)

from earnings_signals.calls import FiscalQuarter
from stock_agent.facts import Ticker

# The one model whose readings are validated: its knowledge ends in March 2026, before the first
# validated call (ADR 0008). A reading by any other model rests on another cutoff.
VALIDATED_MODEL = "gemini-3.8-flash"
# The first announcement date the validation counts, in US Eastern time: after that cutoff.
VALIDATED_FROM = date(2026, 4, 1)


class SignalKind(StrEnum):
    GUIDANCE_CUT = "guidance_cut"
    CAUTIOUS_TONE = "cautious_tone"
    CUSTOMER_DELAY = "customer_delay"
    MILESTONE_DELAY = "milestone_delay"
    FUNDING_PRESSURE = "funding_pressure"


class Guidance(StrEnum):
    """What the Earnings Release does to the Company's own outlook."""

    RAISED = "raised"
    MAINTAINED = "maintained"
    LOWERED = "lowered"
    NONE = "none"


class OutlookItem(StrEnum):
    """What a guidance cut lowers."""

    REVENUE = "revenue"
    MARGIN = "margin"
    EARNINGS = "earnings"
    CASH_FLOW = "cash_flow"
    OTHER = "other"


class Source(StrEnum):
    CALL = "call"
    PREVIOUS_CALL = "previous_call"
    RELEASE = "release"


class Evidence(BaseModel):
    source: Source = Field(description="Which of the given texts the quote is copied from.")
    quote: str = Field(
        min_length=1,
        description="The words that show it, copied exactly from the source, one or two sentences.",
    )


class CallSignal(BaseModel):
    kind: SignalKind
    new_in_call: bool = Field(
        description="True only if neither the earnings release nor the previous call says it."
    )
    explanation: str = Field(description="One sentence: what management said and why it counts.")
    evidence: list[Evidence] = Field(min_length=1)
    # The two below help a reader check a guidance cut. They never decide whether a signal
    # counts: they were added after a first result was seen (ADR 0008).
    lowered: OutlookItem | None = Field(
        default=None, description="For guidance_cut only: what the lowered outlook is about."
    )
    earlier_outlook: Evidence | None = Field(
        default=None,
        description="For a guidance_cut that is new in the call only: the outlook the company "
        "gave before, quoted from the previous call or the release; null when neither has it.",
    )

    @field_validator("lowered", "earlier_outlook", mode="wrap")
    @classmethod
    def _none_when_malformed(cls, value: Any, validate: ValidatorFunctionWrapHandler) -> Any:
        # An error here would send the whole answer back to the model, which could then drop the
        # signal, or fail the call.
        try:
            return validate(value)
        except ValidationError:
            return None


class CallReading(BaseModel):
    """What the model read in one Earnings Call. A kind that is not listed was not found."""

    ticker: Ticker
    fiscal_quarter: FiscalQuarter
    release_guidance: Guidance
    signals: list[CallSignal]
    model: str
    # Changes with the instructions, so readings made under different ones are told apart.
    instructions_hash: str
    # Without the previous call or the release, "new in the call" rests on less.
    had_previous_call: bool
    had_release: bool
    # The release it was read with; a corrected one is filed under another number.
    release_accession: str | None = None


# Set on 2026-12-24, before any result was seen. Changing them after looking at a validation
# would fit the formula to the past, so a change needs calls announced after it (ADR 0008).
WEIGHTS = {
    SignalKind.GUIDANCE_CUT: 3,
    SignalKind.CUSTOMER_DELAY: 2,
    SignalKind.MILESTONE_DELAY: 2,
    SignalKind.FUNDING_PRESSURE: 2,
    SignalKind.CAUTIOUS_TONE: 1,
}
FLAG_SCORE = 2


def caution_score(reading: CallReading) -> int:
    """The summed weights of the kinds that are new in the call."""
    return sum(WEIGHTS[kind] for kind in {s.kind for s in reading.signals if s.new_in_call})


def is_flagged(reading: CallReading) -> bool:
    return caution_score(reading) >= FLAG_SCORE
