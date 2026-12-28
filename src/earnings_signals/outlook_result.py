"""What a Company reported for a quarter against the outlook it gave for it one quarter before,
from its two Release Readings alone. Its EPS is also the validation's baseline's EPS condition; it
never enters the Caution Score (ADR 0008). Nothing here reads the store."""

from decimal import Decimal
from enum import StrEnum
from typing import Literal, assert_never

from pydantic import BaseModel, Field

from earnings_signals.calls import FiscalQuarter, previous_quarter
from earnings_signals.release_numbers import (
    EpsBasis,
    next_quarter_change,
    next_quarter_not_compared,
)
from earnings_signals.release_reading import Amount, FigureName, Range, ReleaseReading


class ResultAgainst(StrEnum):
    """Where a reported figure lies; a figure exactly on an end of the range is within it."""

    ABOVE = "above"
    WITHIN = "within"
    BELOW = "below"


class NoResult(StrEnum):
    """Why one figure is not compared."""

    # The reading of the release before gave it, and it did not match its quote.
    OUTLOOK_REFUSED = "outlook_refused"
    # That outlook was too far from the quarter it was given in (`next_quarter_not_compared`).
    SCOPE_CHANGED = "scope_changed"
    # The release before lacks a known revenue, or a known revenue outlook, to tell that by.
    SCOPE_NOT_CHECKED = "scope_not_checked"
    # There is no Release Reading of the quarter's own release, or one that no longer counts.
    RESULT_NOT_READ = "result_not_read"
    RESULT_OUTDATED = "result_outdated"
    RESULT_REFUSED = "result_refused"
    # Also when the release gives EPS on the other basis only.
    NOT_IN_RELEASE = "not_in_release"
    # Of EPS alone: the shares were split between the two announcements, or no price tells.
    SHARE_SPLIT = "share_split"
    SPLIT_NOT_CHECKED = "split_not_checked"


class NoResults(StrEnum):
    """Why there is no outlook to compare anything with."""

    NO_RELEASE_BEFORE = "no_release_before"
    BEFORE_NOT_READ = "before_not_read"
    BEFORE_OUTDATED = "before_outdated"
    NO_OUTLOOK = "no_outlook"


type ComparedFigure = Literal[FigureName.REVENUE, FigureName.EPS_GAAP, FigureName.EPS_NON_GAAP]
COMPARED: tuple[ComparedFigure, ...] = (
    FigureName.REVENUE,
    FigureName.EPS_GAAP,
    FigureName.EPS_NON_GAAP,
)


class FigureResult(BaseModel):
    """One figure of the outlook, and what came."""

    figure: ComparedFigure
    expected: Range | None = Field(
        description="From the release one quarter before; null when it was refused."
    )
    reported: Decimal | None = Field(description="From the quarter's own release, in US dollars.")
    against: ResultAgainst | None = Field(
        description="Where the reported figure lies; exactly on an end of the range is `within`. A "
        "smaller loss than expected is `above`. Null for the reason in `not_compared`."
    )
    percent_from_midpoint: float | None = Field(
        description="For revenue: from the middle of the outlook to the reported figure."
    )
    usd_from_midpoint: Decimal | None = Field(description="The same for EPS, in US dollars.")
    not_compared: NoResult | None = Field(
        description="`outlook_refused` and `result_refused`: the figure did not match its quote. "
        "`scope_changed`: the outlook was more than 40% above or below the quarter it was given "
        "in. `scope_not_checked`: the release before has no known revenue above zero or no "
        "known revenue outlook, so that cannot be told. `result_not_read`: there is no reading of "
        "the quarter's own release. `result_outdated`: its reading is outdated and is made again "
        "by `signals-update`. "
        "`not_in_release`: none was found there; EPS on the other basis does not count. "
        "`share_split`, of EPS alone: the shares were split between the two announcements. "
        "`split_not_checked`: the stored prices between them are missing or do not settle it."
    )


class OutlookResult(BaseModel):
    """What the Company reported against the outlook it gave one quarter before. It never enters the
    Caution Score; the validation's published numbers use its EPS."""

    quarter_before: FiscalQuarter = Field(description="The quarter whose release gave the outlook.")
    figures: list[FigureResult] = Field(
        description="Revenue, GAAP EPS and non-GAAP EPS, each only when that outlook gave it. "
        "Empty for the reason in `not_compared`."
    )
    not_compared: NoResults | None = Field(
        description="`no_release_before`: no Earnings Release is stored for the quarter before. "
        "`before_not_read`: there is no reading of it. `before_outdated`: its reading is outdated "
        "and is made again by `signals-update`. `no_outlook`: no revenue or EPS outlook for this "
        "quarter was found in it."
    )


class EpsCondition(BaseModel):
    """The baseline's EPS condition: it warns when the Company's own EPS is below the low end of the
    outlook it gave for the quarter, both from its own releases and on one basis."""

    basis: EpsBasis | None = Field(
        description="`non_gaap`, or `gaap` when the outlook gave no non-GAAP EPS; null without an "
        "EPS outlook."
    )
    low: Decimal | None = Field(description="The low end of the outlook, or its one figure.")
    high: Decimal | None
    reported: Decimal | None = Field(description="On the same basis, from the quarter's release.")
    against: ResultAgainst | None = Field(
        description="Only `below` warns; exactly on the low end is `within`."
    )
    not_known: NoResult | NoResults | None = Field(
        description="Why the two are not compared, so that the condition does not warn; the "
        "reasons are those of the Outlook Result. `no_outlook`: no EPS outlook was found."
    )
    waits_for: FiscalQuarter | None = Field(
        description="The quarter whose release is stored and has no reading that counts yet, "
        "although the condition needs it."
    )

    @property
    def warns(self) -> bool:
        return self.against is ResultAgainst.BELOW


def outlook_result(
    quarter: FiscalQuarter,
    before: ReleaseReading | None,
    now: ReleaseReading | None,
    *,
    before_is_stored: bool,
    was_split: bool | None,
    before_is_outdated: bool = False,
    now_is_outdated: bool = False,
) -> OutlookResult:
    """`before` and `now` are the readings of the releases of the quarter before and of `quarter`,
    as `current_reading` gives them, and `was_split` says whether the shares were split between the
    two, None when not known. The two `is_outdated` tell why a reading is None.
    Raises ValueError for a reading of another quarter."""
    quarter_before = previous_quarter(quarter)
    if before is not None and before.fiscal_quarter != quarter_before:
        raise ValueError(f"{before.fiscal_quarter} is not the quarter before {quarter}")
    if now is not None and now.fiscal_quarter != quarter:
        raise ValueError(f"{now.fiscal_quarter} is not {quarter}")

    if before is None:
        why = NoResults.BEFORE_NOT_READ if before_is_stored else NoResults.NO_RELEASE_BEFORE
        if before_is_outdated:
            why = NoResults.BEFORE_OUTDATED
        return OutlookResult(quarter_before=quarter_before, figures=[], not_compared=why)
    no_reading = NoResult.RESULT_OUTDATED if now_is_outdated else NoResult.RESULT_NOT_READ
    figures = [
        found
        for name in COMPARED
        if (found := _figure_result(name, before, now, was_split, no_reading))
    ]
    return OutlookResult(
        quarter_before=quarter_before,
        figures=figures,
        not_compared=None if figures else NoResults.NO_OUTLOOK,
    )


UNREAD_BEFORE = (NoResults.BEFORE_NOT_READ, NoResults.BEFORE_OUTDATED)
UNREAD_SINCE = (NoResult.RESULT_NOT_READ, NoResult.RESULT_OUTDATED)


def eps_condition(result: OutlookResult, quarter: FiscalQuarter) -> EpsCondition:
    """The baseline's EPS condition of `quarter`, from its Outlook Result. GAAP counts only when
    the outlook gave no non-GAAP EPS, a refused one included."""
    rows = {row.figure: row for row in result.figures}
    row = rows.get(FigureName.EPS_NON_GAAP) or rows.get(FigureName.EPS_GAAP)
    if row is None:
        why = result.not_compared or NoResults.NO_OUTLOOK
        return EpsCondition(
            basis=None,
            low=None,
            high=None,
            reported=None,
            against=None,
            not_known=why,
            waits_for=result.quarter_before if why in UNREAD_BEFORE else None,
        )
    return EpsCondition(
        basis=EpsBasis.NON_GAAP if row.figure is FigureName.EPS_NON_GAAP else EpsBasis.GAAP,
        low=None if row.expected is None else row.expected.low,
        high=None if row.expected is None else row.expected.high,
        reported=row.reported,
        against=row.against,
        not_known=row.not_compared,
        waits_for=quarter if row.not_compared in UNREAD_SINCE else None,
    )


def _figure_result(
    name: ComparedFigure,
    before: ReleaseReading,
    now: ReleaseReading | None,
    was_split: bool | None,
    no_reading: NoResult,
) -> FigureResult | None:
    """None when the outlook did not give the figure; `no_reading` is the reason when `now` is
    None."""
    in_outlook = FigureName(f"next_quarter_{name}")
    expected = before.figure(in_outlook)
    reported = None if now is None else now.figure(name)
    if expected is None and in_outlook not in before.refused:
        return None
    # `figure` cannot tell by its type that an outlook is a Range and a result an Amount.
    if isinstance(expected, Amount) or isinstance(reported, Range):
        raise TypeError(f"{name} is not of the form a Release Reading holds")

    def result(
        against: ResultAgainst | None = None,
        percent: float | None = None,
        dollars: Decimal | None = None,
        why: NoResult | None = None,
    ) -> FigureResult:
        return FigureResult(
            figure=name,
            expected=expected,
            reported=None if reported is None else reported.value,
            against=against,
            percent_from_midpoint=percent,
            usd_from_midpoint=dollars,
            not_compared=why,
        )

    if expected is None:
        return result(why=NoResult.OUTLOOK_REFUSED)
    # Of revenue, but another scope has another EPS too.
    if next_quarter_not_compared(before):
        return result(why=NoResult.SCOPE_CHANGED)
    if next_quarter_change(before) is None:
        return result(why=NoResult.SCOPE_NOT_CHECKED)
    # Before the release is read, so that nothing waits for what can never be compared.
    if was_split and name is not FigureName.REVENUE:
        return result(why=NoResult.SHARE_SPLIT)
    if now is None:
        return result(why=no_reading)
    if reported is None:
        is_refused = name in now.refused
        return result(why=NoResult.RESULT_REFUSED if is_refused else NoResult.NOT_IN_RELEASE)

    against = _against(reported.value, expected)
    difference = reported.value - expected.midpoint
    match name:
        case FigureName.REVENUE:
            # Not zero: that is too far from any revenue to get here.
            return result(against, percent=float(difference * 100 / expected.midpoint))
        case FigureName.EPS_GAAP | FigureName.EPS_NON_GAAP:
            if was_split is None:
                return result(why=NoResult.SPLIT_NOT_CHECKED)
            return result(against, dollars=difference)
        case _:
            assert_never(name)


def _against(reported: Decimal, expected: Range) -> ResultAgainst:
    if reported > expected.high:
        return ResultAgainst.ABOVE
    return ResultAgainst.BELOW if reported < expected.low else ResultAgainst.WITHIN
