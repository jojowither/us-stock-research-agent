"""A Release Reading: the figures a model found in one Earnings Release, each with its quote. It
never changes a Call Signal or the Caution Score (ADR 0008)."""

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    Field,
    StringConstraints,
    model_validator,
)

from earnings_signals.calls import FiscalQuarter, next_quarter
from stock_agent.facts import Ticker

# "2027Q4" for a quarter and "2027" for a year, both as the Company names them.
FiscalPeriod = Annotated[str, StringConstraints(pattern=r"^\d{4}(Q[1-4])?$")]


def _whole_dollars(value: Decimal) -> Decimal:
    if value < 0 or value != value.to_integral_value():
        raise ValueError("revenue is in whole US dollars, not in thousands, millions or billions")
    # Written out: 1.25E+9 would reach the page as it is.
    return Decimal(int(value))


Dollars = Annotated[Decimal, AfterValidator(_whole_dollars)]
Quote = Annotated[
    str, Field(min_length=1, description="The release's own words that give it, exactly.")
]


class Amount(BaseModel):
    """US dollars: per share for EPS, a loss below zero."""

    value: Decimal
    quote: Quote


class RevenueAmount(Amount):
    """Whole US dollars, whatever unit the release uses."""

    value: Dollars


class Range(BaseModel):
    """What a Company expects, in the units of an Amount; `low` equals `high` for a single figure.
    For "10 billion, plus or minus 2%" they are worked out from the quote, not found in it."""

    low: Decimal
    high: Decimal
    quote: Quote

    @model_validator(mode="after")
    def _is_in_order(self) -> Self:
        if self.low > self.high:
            raise ValueError("low is above high")
        return self

    @property
    def midpoint(self) -> Decimal:
        return (self.low + self.high) / 2


class RevenueRange(Range):
    """Whole US dollars, whatever unit the release uses."""

    low: Dollars
    high: Dollars


class Outlook(BaseModel):
    """What the release expects of one period; null for a figure it does not give, or one that
    was refused."""

    period: FiscalPeriod = Field(description='A quarter like "2027Q4" or a year like "2027".')
    revenue: RevenueRange | None = None
    eps_gaap: Range | None = None
    eps_non_gaap: Range | None = None


class FigureName(StrEnum):
    """Every figure of a Release Reading."""

    REVENUE = "revenue"
    EPS_GAAP = "eps_gaap"
    EPS_NON_GAAP = "eps_non_gaap"
    NEXT_QUARTER_REVENUE = "next_quarter_revenue"
    NEXT_QUARTER_EPS_GAAP = "next_quarter_eps_gaap"
    NEXT_QUARTER_EPS_NON_GAAP = "next_quarter_eps_non_gaap"
    YEAR_REVENUE = "year_revenue"
    YEAR_EPS_GAAP = "year_eps_gaap"
    YEAR_EPS_NON_GAAP = "year_eps_non_gaap"


class ReleaseReading(BaseModel):
    """What the model read in one Earnings Release, after its quotes were checked."""

    ticker: Ticker
    # The quarter the release reports.
    fiscal_quarter: FiscalQuarter
    # Any outlook, also one for something else than revenue or EPS. None when not known: what the
    # model gave for it was refused.
    gives_outlook: bool | None
    next_quarter: Outlook | None = None
    # The Fiscal Year of the reported quarter, or the one after it.
    year: Outlook | None = None
    # Of the reported quarter alone; EPS is diluted.
    revenue: RevenueAmount | None = None
    eps_gaap: Amount | None = None
    eps_non_gaap: Amount | None = None
    # Given by the model and refused by the quote checks: not known, which is not the same as not
    # in the release.
    refused: list[FigureName] = []
    # The model's whole answer before the checks, for `signals-replay-releases` alone: it can hold
    # figures that were refused. As plain JSON, so that a later shape of the answer leaves this
    # reading readable. None for a reading made before 2026-12-26.
    answer: dict[str, Any] | None = Field(default=None, repr=False)
    model: str
    # Of the release's instructions, not the call's.
    instructions_hash: str
    # A corrected release is filed under another number.
    release_accession: str
    read_at: AwareDatetime

    def figure(self, name: FigureName) -> Amount | Range | None:
        for prefix, outlook in (("next_quarter_", self.next_quarter), ("year_", self.year)):
            if name.startswith(prefix):
                return None if outlook is None else getattr(outlook, name.removeprefix(prefix))
        return getattr(self, name)

    @model_validator(mode="after")
    def _does_not_contradict_itself(self) -> Self:
        if self.next_quarter and self.next_quarter.period != next_quarter(self.fiscal_quarter):
            raise ValueError("next_quarter is not the quarter after the reported one")
        reported_year = int(self.fiscal_quarter[:4])
        if self.year and self.year.period not in (str(reported_year), str(reported_year + 1)):
            raise ValueError("year is neither the reported quarter's Fiscal Year nor the next one")
        if not self.gives_outlook and (self.next_quarter or self.year):
            raise ValueError("there is an outlook, so gives_outlook must be true")
        of_an_outlook = [n for n in self.refused if n.startswith(("next_quarter_", "year_"))]
        if self.gives_outlook is False and of_an_outlook:
            raise ValueError("an outlook was refused, so gives_outlook must be null, not false")
        if both := [name for name in self.refused if self.figure(name) is not None]:
            raise ValueError(f"refused, but there: {', '.join(both)}")
        return self


def current_reading(
    reading: ReleaseReading | None, release_accession: str | None
) -> ReleaseReading | None:
    """The reading if it is of the release stored now; one of a release replaced since is out of
    date and must not be used."""
    if reading is None or reading.release_accession != release_accession:
        return None
    return reading
