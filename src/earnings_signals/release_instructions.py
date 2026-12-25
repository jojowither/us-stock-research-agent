"""What a Release Reading is made with: the instructions, and the shape of the model's answer.
Loads neither the model nor tracing, so that the validation can tell current readings from
others."""

import hashlib
import json
from enum import StrEnum
from importlib.resources import files

from pydantic import BaseModel, Field

# Raise it with every change of `release_quotes`, `release_text` or `release_reader` that keeps or
# refuses other figures than before, or that fixes an error a release failed with: the releases,
# those given up included, are then read again, as after a change of the instructions.
# `tests/test_release_outcomes.py` fails when an outcome changed and this did not.
CHECKS_VERSION = 4


class Unit(StrEnum):
    DOLLARS = "dollars"
    THOUSANDS = "thousands"
    MILLIONS = "millions"
    BILLIONS = "billions"


class FoundFigure(BaseModel):
    """A figure as the model copied it; code works out its value and checks it."""

    quote: str = Field(
        description="The whole table row, or the one sentence, that gives the figure, copied "
        "exactly from the release."
    )
    figure: str = Field(
        description="The figure alone, copied exactly from the quote: '$1,234.5', '(0.12)', "
        "'$2.10 to $2.20', '$5.0 billion, plus or minus 2%'."
    )


class FoundRevenue(FoundFigure):
    unit: Unit = Field(
        description="What the figure is counted in: its own word if it has one, otherwise what "
        "the table's heading says, like '(in thousands)'."
    )


class FoundOutlook(BaseModel):
    revenue: FoundRevenue | None = Field(
        description="Expected revenue for the whole company, in money; null when not given."
    )
    eps_gaap: FoundFigure | None = Field(
        description="Expected GAAP diluted earnings per share; null when not given."
    )
    eps_non_gaap: FoundFigure | None = Field(
        description="Expected non-GAAP or adjusted diluted earnings per share; null when not given."
    )


class FoundYear(FoundOutlook):
    period: str = Field(description="The fiscal year as the company numbers it, like '2027'.")


class ReleaseFigures(BaseModel):
    """The figures one earnings release gives."""

    gives_outlook: bool = Field(
        description="True when the release says what the company expects of any measure in a "
        "coming or current period, in figures or in words."
    )
    outlook_quote: str | None = Field(
        description="One sentence or table row, copied exactly, that shows the outlook; null when "
        "gives_outlook is false."
    )
    next_quarter: FoundOutlook | None = Field(
        description="The outlook for the quarter right after the reported one; null when none."
    )
    year: FoundYear | None = Field(
        description="The outlook for a whole fiscal year; null when none."
    )
    revenue: FoundRevenue | None = Field(
        description="The whole company's revenue in the reported quarter; null when not given."
    )
    eps_gaap: FoundFigure | None = Field(
        description="GAAP diluted earnings per share of the reported quarter; null when not given."
    )
    eps_non_gaap: FoundFigure | None = Field(
        description="Non-GAAP or adjusted diluted earnings per share of the reported quarter; null "
        "when not given."
    )


def release_instructions() -> str:
    return files("earnings_signals").joinpath("release_instructions.txt").read_text("utf-8")


def release_instructions_hash() -> str:
    """Names the current instructions and checks: a reading made under others has another hash."""
    # The field descriptions are instructions too: the model is sent the schema with them.
    schema = json.dumps(ReleaseFigures.model_json_schema(), sort_keys=True)
    made_with = f"{release_instructions()}\n{schema}\n{CHECKS_VERSION}"
    return hashlib.sha256(made_with.encode()).hexdigest()[:12]
