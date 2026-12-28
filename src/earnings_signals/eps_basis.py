"""Whether the outside source's reported and estimated EPS of one quarter are on one basis, told
from the Company's own two releases alone (ADR 0008). The source states no basis and changes it
from quarter to quarter. Nothing here reads the store, a price, a return or a signal."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum

from earnings_signals.calls import previous_quarter
from earnings_signals.release_numbers import EpsBasis, eps_basis
from earnings_signals.release_reading import Range, ReleaseReading

# Fixed on this day, before any call that the stopping rule counts was announced. Another rule or
# tolerance gets another number and day; every Validation Report holds both.
RULE_VERSION = 1
RULE_SINCE = date(2026, 12, 28)
# How far from the middle of the Company's own outlook an estimate on the same basis may lie: the
# larger of the two.
ESTIMATE_TOLERANCE_PERCENT = 5
ESTIMATE_TOLERANCE_USD = Decimal("0.02")


class PairBasis(StrEnum):
    """What the Company's releases show about a reported EPS and its estimate."""

    # Both are shown to be on the Company's non-GAAP basis.
    SAME = "same"
    # One is shown to be on it and the other not to be.
    DIFFERENT = "different"
    # Anything else, also when both are shown not to be: the source may have others in common.
    NOT_SHOWN = "not_shown"


class NotShown(StrEnum):
    """The first thing that keeps the basis of a pair from being shown."""

    # No reading of the quarter's own release, or of the one before, counts.
    RELEASE_NOT_READ = "release_not_read"
    BEFORE_NOT_READ = "before_not_read"
    # Not given, or refused by the checks.
    NO_NON_GAAP_EPS = "no_non_gaap_eps"
    NO_OUTLOOK = "no_outlook"
    # The reported EPS lies as near to the release's GAAP figure as to its non-GAAP one, or a
    # figure to tell it by is missing.
    REPORTED_NOT_SETTLED = "reported_not_settled"
    MAY_BE_SPLIT = "may_be_split"
    # Too far from the outlook to be on its basis for certain, and not low enough to be on another.
    ESTIMATE_AWAY = "estimate_away"
    NEITHER = "neither"


@dataclass(frozen=True)
class EpsPair:
    """What is told of a reported EPS and its estimate; both are None when there is no pair."""

    basis: PairBasis | None = None
    # None unless `basis` is NOT_SHOWN.
    why_not_shown: NotShown | None = None


def judge_pair(
    reported: Decimal,
    estimated: Decimal,
    release: ReleaseReading | None,
    earlier: ReleaseReading | None,
    *,
    may_be_split: bool,
) -> EpsPair:
    """`release` is the reading of the quarter's own release and `earlier` that of the quarter
    before, which gives the outlook. `may_be_split` is true when the shares were split between the
    two, and when that is not known. Raises ValueError for readings that do not follow each other.
    """
    # Not the tickers: a reading keeps the one its Company had then.
    if release and earlier and earlier.fiscal_quarter != previous_quarter(release.fiscal_quarter):
        raise ValueError(
            f"{earlier.fiscal_quarter} is not the quarter before {release.fiscal_quarter}"
        )

    def not_shown(why: NotShown) -> EpsPair:
        return EpsPair(PairBasis.NOT_SHOWN, why)

    if release is None:
        return not_shown(NotShown.RELEASE_NOT_READ)
    if release.eps_non_gaap is None:
        return not_shown(NotShown.NO_NON_GAAP_EPS)
    if earlier is None:
        return not_shown(NotShown.BEFORE_NOT_READ)
    outlook = earlier.next_quarter.eps_non_gaap if earlier.next_quarter else None
    if outlook is None:
        return not_shown(NotShown.NO_OUTLOOK)
    if may_be_split:
        return not_shown(NotShown.MAY_BE_SPLIT)
    reported_is = _reported_is_non_gaap(reported, release)
    if reported_is is None:
        return not_shown(NotShown.REPORTED_NOT_SETTLED)
    estimated_is = _estimate_is_non_gaap(estimated, outlook)
    if estimated_is is None:
        return not_shown(NotShown.ESTIMATE_AWAY)
    if reported_is and estimated_is:
        return EpsPair(PairBasis.SAME)
    return (
        EpsPair(PairBasis.DIFFERENT) if reported_is != estimated_is else not_shown(NotShown.NEITHER)
    )


def _reported_is_non_gaap(reported: Decimal, release: ReleaseReading) -> bool | None:
    """None when not shown either way."""
    match eps_basis(reported, release):
        case EpsBasis.NON_GAAP | EpsBasis.BOTH:
            return True
        case EpsBasis.GAAP | EpsBasis.NEITHER:
            return False
        case EpsBasis.NOT_KNOWN:
            return None


def _estimate_is_non_gaap(estimated: Decimal, outlook: Range) -> bool | None:
    """None when not shown either way. Every other basis seen counts costs that the non-GAAP one
    leaves out, so only an estimate well below the whole range is shown to be on another; analysts
    often expect more than a Company does."""
    tolerance = max(
        abs(outlook.midpoint) * ESTIMATE_TOLERANCE_PERCENT / 100, ESTIMATE_TOLERANCE_USD
    )
    if abs(estimated - outlook.midpoint) <= tolerance:
        return True
    return False if estimated < outlook.low - tolerance else None
