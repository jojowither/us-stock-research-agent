"""What follows from a Release Reading, for the page, the API and the validation alike. Nothing
here reads the store."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field

from earnings_signals.calls import Announcement
from earnings_signals.release_quotes import ReleaseText
from earnings_signals.release_reading import (
    Amount,
    FigureName,
    Outlook,
    ReleaseReading,
    RevenueAmount,
)
from earnings_signals.signals import Guidance

# The EPS source gives up to four decimals and a Company gives cents, so half a cent apart is the
# same figure rounded.
EPS_ROUNDING = Decimal("0.005")
# Further from the quarter just reported, in percent, an outlook is probably for another scope, for
# example after a merger. Set on 2026-12-25 after one such case. The Check that uses the
# difference had been run once by then, on calls this limit leaves as they were (ADR 0008).
COMPARED_WITHIN = 40


class OutlookState(StrEnum):
    """What the Earnings Release does about the Company's own outlook."""

    RAISED = "raised"
    MAINTAINED = "maintained"
    LOWERED = "lowered"
    # It gives a New-Period Outlook, which no earlier one can be compared with.
    NEW_PERIOD = "new_period"
    # It gives none at all.
    NONE = "none"
    NOT_KNOWN = "not_known"


class NotCompared(StrEnum):
    """Why an outlook with known figures is not compared with the quarter just reported."""

    # More than COMPARED_WITHIN percent apart.
    SCOPE_CHANGED = "scope_changed"


class EpsBasis(StrEnum):
    """Which of the Company's own EPS figures the source's one is."""

    GAAP = "gaap"
    NON_GAAP = "non_gaap"
    # The Company's two are the same.
    BOTH = "both"
    NEITHER = "neither"
    NOT_KNOWN = "not_known"


class ReleaseNumbers(BaseModel):
    """What the Release Reading of the release stored now holds, and what follows from it. A null
    figure is not known when `refused` names it or `read_at` is null, and otherwise not in the
    release."""

    read_at: datetime | None = Field(
        default=None,
        description="Null when no Release Reading of the stored release counts.",
    )
    is_outdated: bool = Field(
        default=False,
        description="One of it is stored, but made by another model, under other instructions or "
        "in an older format, so nothing of it is given until `signals-update` reads the release "
        "again. False with a null `read_at`: the release was never read.",
    )
    outlook: OutlookState = Field(
        description="`new_period`: an outlook for a period that had none before, so it is "
        "compared with nothing. `none`: the release gives no outlook."
    )
    next_quarter: Outlook | None = None
    year: Outlook | None = None
    next_quarter_change: float | None = Field(
        default=None,
        description="From the reported quarter's revenue to the midpoint of the next quarter's "
        "outlook, in percent. It includes the season. Null when a figure is not known, and for the "
        "reason in `next_quarter_not_compared`.",
    )
    next_quarter_not_compared: NotCompared | None = Field(
        default=None,
        description="`scope_changed`: the outlook is more than 40% above or below the reported "
        "quarter, so the scope has probably changed, for example by a merger.",
    )
    revenue: RevenueAmount | None = Field(
        default=None, description="Of the reported quarter, in whole US dollars."
    )
    eps_gaap: Amount | None = None
    eps_non_gaap: Amount | None = None
    eps_basis: EpsBasis = Field(
        description="Which of the two the reported EPS of the published numbers is."
    )
    eps_basis_not_stated: list[FigureName] = Field(
        default=[],
        description="Those of `eps_gaap` and `eps_non_gaap` whose basis the release does not "
        "state: which of the two it is, is the model's word alone.",
    )
    refused: list[FigureName] = Field(
        default=[], description="Figures the reading gave that did not match their quotes."
    )
    gives_outlook: bool | None = Field(
        default=None,
        description="Whether the release gives any outlook, also one for something else than "
        "total revenue or EPS. Null when not known.",
    )


def release_numbers(
    reading: ReleaseReading | None,
    guidance: Guidance | None,
    source_eps: Decimal | None,
    release: Announcement | None,
    *,
    is_outdated: bool = False,
) -> ReleaseNumbers:
    """`reading` as `current_reading` gives it, `guidance` as for `outlook_state`, the reported
    EPS of the outside source, and the release that was read. `is_outdated` tells why `reading` is
    None."""
    outlook, basis = outlook_state(guidance, reading), eps_basis(source_eps, reading)
    if reading is None:
        return ReleaseNumbers(is_outdated=is_outdated, outlook=outlook, eps_basis=basis)
    return ReleaseNumbers(
        read_at=reading.read_at,
        outlook=outlook,
        next_quarter=reading.next_quarter,
        year=reading.year,
        next_quarter_change=next_quarter_change(reading),
        next_quarter_not_compared=next_quarter_not_compared(reading),
        revenue=reading.revenue,
        eps_gaap=reading.eps_gaap,
        eps_non_gaap=reading.eps_non_gaap,
        eps_basis=basis,
        eps_basis_not_stated=eps_basis_not_stated(reading, release),
        refused=reading.refused,
        gives_outlook=reading.gives_outlook,
    )


def outlook_state(guidance: Guidance | None, reading: ReleaseReading | None) -> OutlookState:
    """`guidance` is the Call Reading's `release_guidance`, or None when the call is not read or
    was read without the release. Its `none` also stands for a New-Period Outlook, so only the
    Release Reading can tell the two apart."""
    if guidance is not None and guidance is not Guidance.NONE:
        return OutlookState(guidance.value)
    if reading is None or reading.gives_outlook is None:
        return OutlookState.NOT_KNOWN
    if not reading.gives_outlook:
        return OutlookState.NONE
    return OutlookState.NOT_KNOWN if guidance is None else OutlookState.NEW_PERIOD


def next_quarter_change(reading: ReleaseReading | None) -> float | None:
    """From the revenue just reported to the midpoint of the next quarter's outlook, in percent;
    None when either is not known or the two are too far apart to compare. Below
    zero is what the New-period outlook Check asks for."""
    change = _exact_change(reading)
    return None if change is None or abs(change) > COMPARED_WITHIN else float(change)


def next_quarter_not_compared(reading: ReleaseReading | None) -> NotCompared | None:
    """None also when there is nothing to compare."""
    change = _exact_change(reading)
    too_far = change is not None and abs(change) > COMPARED_WITHIN
    return NotCompared.SCOPE_CHANGED if too_far else None


def _exact_change(reading: ReleaseReading | None) -> Decimal | None:
    if reading is None or reading.next_quarter is None:
        return None
    reported, expected = reading.revenue, reading.next_quarter.revenue
    if reported is None or expected is None or not reported.value:
        return None
    return (expected.midpoint - reported.value) * 100 / reported.value


def eps_basis(source_eps: Decimal | None, reading: ReleaseReading | None) -> EpsBasis:
    if source_eps is None or reading is None:
        return EpsBasis.NOT_KNOWN

    distances = {
        basis: abs(own.value - source_eps)
        for basis, own in (
            (EpsBasis.GAAP, reading.eps_gaap),
            (EpsBasis.NON_GAAP, reading.eps_non_gaap),
        )
        if own is not None and abs(own.value - source_eps) <= EPS_ROUNDING
    }
    if distances:
        if reading.eps_gaap and reading.eps_non_gaap:
            if reading.eps_gaap.value == reading.eps_non_gaap.value:
                return EpsBasis.BOTH
        nearest = [basis for basis, apart in distances.items() if apart == min(distances.values())]
        return nearest[0] if len(nearest) == 1 else EpsBasis.NOT_KNOWN
    # Every release gives a GAAP figure, but not every one a non-GAAP figure.
    if reading.eps_gaap is None or FigureName.EPS_NON_GAAP in reading.refused:
        return EpsBasis.NOT_KNOWN
    return EpsBasis.NEITHER


def eps_basis_not_stated(
    reading: ReleaseReading | None, release: Announcement | None
) -> list[FigureName]:
    """The Company's EPS figures that only the model calls GAAP or non-GAAP. It is worked out from
    the stored release each time, so no reading has to be made again for it."""
    if reading is None or release is None:
        return []
    text = ReleaseText(release.release_text, release.fiscal_quarter, release.period_end)
    return [
        name
        for name, eps in (
            (FigureName.EPS_GAAP, reading.eps_gaap),
            (FigureName.EPS_NON_GAAP, reading.eps_non_gaap),
        )
        if eps is not None and not text.states_basis(eps, non_gaap=name is FigureName.EPS_NON_GAAP)
    ]


def release_eps(reading: ReleaseReading | None) -> Decimal | None:
    """The Company's own EPS for the Check: non-GAAP, or GAAP when the release gives no other.
    None when not known, also when a non-GAAP figure was refused."""
    if reading is None or FigureName.EPS_NON_GAAP in reading.refused:
        return None
    own = reading.eps_non_gaap or reading.eps_gaap
    return None if own is None else own.value
