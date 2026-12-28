"""Whether the outside source's reported and estimated EPS of one quarter are on one basis, told
from the Company's own two releases alone (ADR 0008). The source states no basis and changes it
from quarter to quarter. Nothing here reads the store, a price, a return or a signal."""

from datetime import date
from decimal import Decimal
from enum import StrEnum

from earnings_signals.calls import previous_quarter
from earnings_signals.release_numbers import EpsBasis, eps_basis
from earnings_signals.release_reading import Range, ReleaseReading

# Fixed on this day, before any call that the stopping rule counts was announced. Another rule or
# tolerance gets another number and day.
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


def pair_basis(
    reported: Decimal,
    estimated: Decimal,
    release: ReleaseReading | None,
    earlier: ReleaseReading | None,
    *,
    may_be_split: bool,
) -> PairBasis:
    """`release` is the reading of the quarter's own release and `earlier` that of the quarter
    before, which gives the outlook. `may_be_split` is true when the shares were split between the
    two, and when that is not known. Raises ValueError for readings that do not follow each other.
    """
    if release and earlier:
        follows = earlier.fiscal_quarter == previous_quarter(release.fiscal_quarter)
        if earlier.ticker != release.ticker or not follows:
            raise ValueError(
                f"{earlier.ticker} {earlier.fiscal_quarter} is not the quarter before "
                f"{release.ticker} {release.fiscal_quarter}"
            )
    reported_is = _reported_is_non_gaap(reported, release)
    outlook = earlier.next_quarter.eps_non_gaap if earlier and earlier.next_quarter else None
    estimated_is = (
        None if outlook is None or may_be_split else _estimate_is_non_gaap(estimated, outlook)
    )
    if reported_is is None or estimated_is is None:
        return PairBasis.NOT_SHOWN
    if reported_is and estimated_is:
        return PairBasis.SAME
    return PairBasis.NOT_SHOWN if reported_is == estimated_is else PairBasis.DIFFERENT


def _reported_is_non_gaap(reported: Decimal, release: ReleaseReading | None) -> bool | None:
    """None when not shown either way."""
    if release is None or release.eps_non_gaap is None:
        return None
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
