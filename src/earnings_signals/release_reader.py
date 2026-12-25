"""Makes a Release Reading: the model copies figures out of one Earnings Release, and code keeps
only those their quotes show (ADR 0008)."""

from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RunUsage

from earnings_signals.calls import Announcement
from earnings_signals.release_instructions import (
    FoundFigure,
    FoundOutlook,
    FoundRevenue,
    ReleaseFigures,
    release_instructions,
    release_instructions_hash,
)
from earnings_signals.release_quotes import Refused, ReleaseText
from earnings_signals.release_reading import (
    Amount,
    FigureName,
    Outlook,
    Range,
    ReleaseReading,
    RevenueAmount,
    RevenueRange,
)
from earnings_signals.release_text import Period

# For an answer that is not of the asked shape. A figure whose quote does not hold is refused
# without asking again: the model would only look for words that pass.
OUTPUT_RETRIES = 1
# Copying needs little thought, and left alone the model thought for up to 20,000 tokens about one
# release. The most an answer may have, thinking included; one cut off there is a failure and is
# not asked for again.
MAX_OUTPUT_TOKENS = 4_000
SETTINGS = ModelSettings(thinking="low", max_tokens=MAX_OUTPUT_TOKENS)

# As with the call's reader, the command passes the model and the instructions.
release_reader = Agent(
    None,
    name="release-reader",
    output_type=ReleaseFigures,
    model_settings=SETTINGS,
    retries={"output": OUTPUT_RETRIES},
)


@dataclass(frozen=True)
class ReleaseToRead:
    """One Earnings Release to read."""

    cik: int
    announcement: Announcement

    @property
    def ticker(self) -> str:
        return self.announcement.ticker

    @property
    def fiscal_quarter(self) -> str:
        return self.announcement.fiscal_quarter

    @property
    def name(self) -> str:
        return f"{self.ticker} {self.fiscal_quarter} release"

    def prompt(self) -> str:
        release = self.announcement
        return (
            f"Company: {release.ticker}. Fiscal quarter the release reports: "
            f"{release.fiscal_quarter}, ended {release.period_end}.\n\n"
            f"<release>\n{release.release_text}\n</release>"
        )


async def read_release(
    release: ReleaseToRead,
    model: Model,
    model_name: str,
    usage: RunUsage,
    capabilities: Sequence[AbstractCapability[Any]],
    clock: Callable[[], datetime],
) -> ReleaseReading:
    """The Release Reading of one release. `usage` counts what it cost, also when it fails; raises
    one of `answering.MODEL_FAILURES` when the model gives no reading."""
    result = await release_reader.run(
        release.prompt(),
        model=model,
        instructions=release_instructions(),
        usage=usage,
        capabilities=list(capabilities),
    )
    return checked_reading(result.output, release.announcement, model_name, clock())


def checked_reading(
    figures: ReleaseFigures, announcement: Announcement, model_name: str, read_at: datetime
) -> ReleaseReading:
    """The figures whose quotes hold, and the names of those that were refused."""
    checks = _Checks(
        ReleaseText(announcement.release_text, announcement.fiscal_quarter, announcement.period_end)
    )
    release = checks.release
    revenue = checks.revenue(FigureName.REVENUE, figures.revenue, release.reported)
    eps_gaap = checks.eps(FigureName.EPS_GAAP, figures.eps_gaap, release.reported)
    eps_non_gaap = checks.eps(FigureName.EPS_NON_GAAP, figures.eps_non_gaap, release.reported)
    next_quarter = checks.outlook("next_quarter_", figures.next_quarter, release.coming)
    year = None
    if figures.year is not None:
        period = None
        with suppress(Refused):
            period = release.outlook_year(figures.year.period.strip())
        year = checks.outlook("year_", figures.year, period)
    return ReleaseReading(
        ticker=announcement.ticker,
        fiscal_quarter=announcement.fiscal_quarter,
        gives_outlook=checks.gives_outlook(figures, any_kept=bool(next_quarter or year)),
        next_quarter=next_quarter,
        year=year,
        revenue=_single(revenue, RevenueAmount),
        eps_gaap=_single(eps_gaap, Amount),
        eps_non_gaap=_single(eps_non_gaap, Amount),
        refused=checks.refused,
        answer=figures.model_dump(mode="json"),
        model=model_name,
        instructions_hash=release_instructions_hash(),
        release_accession=announcement.accession_number,
        read_at=read_at,
    )


@dataclass
class _Checks:
    release: ReleaseText
    refused: list[FigureName] = field(default_factory=list)

    def revenue(
        self, name: FigureName, found: FoundRevenue | None, period: Period | None
    ) -> RevenueRange | None:
        return self._kept(
            name, found, period, lambda found, period: self.release.revenue(found, period)
        )

    def eps(self, name: FigureName, found: FoundFigure | None, period: Period | None):
        non_gaap = name.endswith("non_gaap")
        return self._kept(
            name,
            found,
            period,
            lambda found, period: self.release.eps(found, period, non_gaap=non_gaap),
        )

    def _kept[F: FoundFigure, R: Range](
        self,
        name: FigureName,
        found: F | None,
        period: Period | None,
        check: Callable[[F, Period], R],
    ) -> R | None:
        """What the check makes of the figure; None when there is none, or when it was refused."""
        if found is None:
            return None
        try:
            if period is None:
                raise Refused("the period is not one an outlook can be for")
            value = check(found, period)
            if period == self.release.reported and value.low != value.high:
                raise Refused("a reported figure is one figure, not a range")
        except Refused:
            self.refused.append(name)
            return None
        return value

    def outlook(
        self, prefix: str, found: FoundOutlook | None, period: Period | None
    ) -> Outlook | None:
        """None when no figure of it is left."""
        if found is None:
            return None
        revenue = self.revenue(FigureName(f"{prefix}revenue"), found.revenue, period)
        eps_gaap = self.eps(FigureName(f"{prefix}eps_gaap"), found.eps_gaap, period)
        eps_non_gaap = self.eps(FigureName(f"{prefix}eps_non_gaap"), found.eps_non_gaap, period)
        if period is None or not (revenue or eps_gaap or eps_non_gaap):
            return None
        return Outlook(
            period=period.name, revenue=revenue, eps_gaap=eps_gaap, eps_non_gaap=eps_non_gaap
        )

    def gives_outlook(self, figures: ReleaseFigures, *, any_kept: bool) -> bool | None:
        """The model's word, which a figure kept for the outlook outweighs. A quote only backs a
        yes: that a sentence is in the release does not make it an outlook. None when neither
        holds."""
        if any_kept:
            return True
        if figures.gives_outlook:
            with suppress(Refused):
                self.release.check_outlook(figures.outlook_quote or "")
                return True
            return None
        refused = [name for name in self.refused if name.startswith(("next_quarter_", "year_"))]
        return None if refused else False


def _single[A: Amount](found: Range | None, kind: type[A]) -> A | None:
    return None if found is None else kind(value=found.low, quote=found.quote)
