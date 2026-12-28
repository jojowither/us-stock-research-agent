"""Whether a reported EPS and its estimate are on one basis, told from the Company's own releases.
Every figure is invented; the cases copy the shapes the outside source was seen to send."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from earnings_signals.eps_basis import NotShown, PairBasis, judge_pair
from earnings_signals.release_reading import (
    Amount,
    FigureName,
    Outlook,
    Range,
    ReleaseReading,
)


def release(quarter: str = "2027Q3", ticker: str = "NVDA", **changes: Any) -> ReleaseReading:
    fields: dict[str, object] = {
        "ticker": ticker,
        "fiscal_quarter": quarter,
        "gives_outlook": False,
        "model": "test-model",
        "instructions_hash": "test",
        "release_accession": "0000000001-26-000001",
        "read_at": datetime(2026, 12, 1, tzinfo=UTC),
    }
    return ReleaseReading.model_validate(fields | changes)


def reported(gaap: str | None, non_gaap: str | None, **changes: Any) -> ReleaseReading:
    def amount(value: str | None) -> Amount | None:
        return None if value is None else Amount(value=Decimal(value), quote="Made up words.")

    return release(eps_gaap=amount(gaap), eps_non_gaap=amount(non_gaap), **changes)


def outlook(low: str, high: str, *, name: str = "eps_non_gaap") -> ReleaseReading:
    given = Range(low=Decimal(low), high=Decimal(high), quote="Made up words.")
    next_quarter = Outlook.model_validate({"period": "2027Q3", name: given})
    return release("2027Q2", gives_outlook=True, next_quarter=next_quarter)


@pytest.mark.parametrize(
    ("eps", "estimate", "expected"),
    [
        pytest.param("2.00", "1.95", PairBasis.SAME, id="both non-GAAP"),
        pytest.param("2.00", "2.10", PairBasis.SAME, id="exactly 5% above the middle"),
        pytest.param("2.00", "2.11", PairBasis.NOT_SHOWN, id="analysts expect more"),
        # The range is 1.90 to 2.10 and 5% of its middle 0.10, so 1.80 is the edge.
        pytest.param("2.00", "1.80", PairBasis.NOT_SHOWN, id="just below the range"),
        pytest.param("2.00", "1.79", PairBasis.DIFFERENT, id="estimate on another basis"),
        pytest.param("1.20", "1.95", PairBasis.DIFFERENT, id="GAAP reported"),
        pytest.param("1.60", "1.95", PairBasis.DIFFERENT, id="a third basis reported"),
        pytest.param("1.60", "1.55", PairBasis.NOT_SHOWN, id="both on a third basis"),
        pytest.param("2.004", "1.95", PairBasis.SAME, id="more decimals than the release"),
    ],
)
def test_a_pair_is_compared_with_the_companys_own_figures(
    eps: str, estimate: str, expected: PairBasis
):
    found = judge_pair(
        Decimal(eps),
        Decimal(estimate),
        reported("1.20", "2.00"),
        outlook("1.90", "2.10"),
        may_be_split=False,
    )

    assert found.basis is expected


@pytest.mark.parametrize(
    ("estimate", "expected"),
    [("0.12", PairBasis.SAME), ("0.13", PairBasis.NOT_SHOWN), ("0.07", PairBasis.DIFFERENT)],
)
def test_a_small_eps_has_a_tolerance_of_two_cents(estimate: str, expected: PairBasis):
    found = judge_pair(
        Decimal("0.11"),
        Decimal(estimate),
        reported("-0.09", "0.11"),
        outlook("0.10", "0.10"),
        may_be_split=False,
    )

    assert found.basis is expected


def test_the_tolerance_of_a_loss_grows_with_its_size():
    now, before = reported("-3.00", "-2.00"), outlook("-2.00", "-2.00")

    assert (
        judge_pair(Decimal(-2), Decimal("-2.10"), now, before, may_be_split=False).basis
        is PairBasis.SAME
    )


@pytest.mark.parametrize(
    ("now", "before", "may_be_split", "why"),
    [
        pytest.param(
            None, outlook("2.00", "2.00"), False, NotShown.RELEASE_NOT_READ, id="release not read"
        ),
        pytest.param(
            reported("1.20", "2.00"),
            None,
            False,
            NotShown.BEFORE_NOT_READ,
            id="release before not read",
        ),
        pytest.param(
            reported("2.00", None),
            outlook("2.00", "2.00"),
            False,
            NotShown.NO_NON_GAAP_EPS,
            id="only GAAP",
        ),
        pytest.param(
            reported("1.20", None, refused=[FigureName.EPS_NON_GAAP]),
            outlook("2.00", "2.00"),
            False,
            NotShown.NO_NON_GAAP_EPS,
            id="reported figure refused",
        ),
        pytest.param(
            reported("1.20", "2.00"),
            outlook("2.00", "2.00", name="eps_gaap"),
            False,
            NotShown.NO_OUTLOOK,
            id="outlook on GAAP alone",
        ),
        pytest.param(
            reported("1.20", "2.00"),
            release("2027Q2", gives_outlook=False),
            False,
            NotShown.NO_OUTLOOK,
            id="no outlook",
        ),
        pytest.param(
            reported("1.20", "2.00"),
            outlook("2.00", "2.00"),
            True,
            NotShown.MAY_BE_SPLIT,
            id="may be split",
        ),
    ],
)
def test_without_a_figure_of_the_company_nothing_is_shown(
    now: ReleaseReading | None, before: ReleaseReading | None, may_be_split: bool, why: NotShown
):
    found = judge_pair(Decimal("2.00"), Decimal("2.00"), now, before, may_be_split=may_be_split)

    assert (found.basis, found.why_not_shown) == (PairBasis.NOT_SHOWN, why)


def test_releases_that_do_not_follow_each_other_are_refused():
    with pytest.raises(ValueError, match="is not the quarter before"):
        judge_pair(
            Decimal(1), Decimal(1), reported("1", "1"), release("2027Q1"), may_be_split=False
        )


def test_a_reading_made_under_the_companys_old_ticker_still_shows_the_basis():
    before = outlook("2.00", "2.00").model_copy(update={"ticker": "OLD"})

    found = judge_pair(
        Decimal("2.00"), Decimal("2.00"), reported("1.20", "2.00"), before, may_be_split=False
    )

    assert found.basis is PairBasis.SAME


@pytest.mark.parametrize(
    ("eps", "estimate", "why"),
    [
        pytest.param("2.00", "2.11", NotShown.ESTIMATE_AWAY, id="analysts expect more"),
        pytest.param("1.60", "2.11", NotShown.ESTIMATE_AWAY, id="the reported one is on another"),
        pytest.param("1.60", "1.55", NotShown.NEITHER, id="both on a third basis"),
        pytest.param("2.00", "1.95", None, id="same"),
        pytest.param("2.00", "1.50", None, id="different"),
    ],
)
def test_a_pair_says_why_its_basis_is_not_shown(eps: str, estimate: str, why: NotShown | None):
    found = judge_pair(
        Decimal(eps),
        Decimal(estimate),
        reported("1.20", "2.00"),
        outlook("2.00", "2.00"),
        may_be_split=False,
    )

    assert found.why_not_shown is why


def test_a_figure_as_near_to_gaap_as_to_non_gaap_is_not_settled():
    now = reported("1.990", "2.000")

    found = judge_pair(
        Decimal("1.995"), Decimal("2.00"), now, outlook("2.00", "2.00"), may_be_split=False
    )

    assert found.why_not_shown is NotShown.REPORTED_NOT_SETTLED
