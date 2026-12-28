"""Seam: what came against the outlook given one quarter before, worked out from two Release
Readings. Every figure is invented and every result worked out by hand."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from earnings_signals.outlook_result import (
    EpsCondition,
    FigureResult,
    NoResult,
    NoResults,
    OutlookResult,
    ResultAgainst,
    eps_condition,
    outlook_result,
)
from earnings_signals.release_numbers import EpsBasis
from earnings_signals.release_reading import (
    Amount,
    FigureName,
    Outlook,
    Range,
    ReleaseReading,
    RevenueAmount,
    RevenueRange,
)

BEFORE = "The words before."
SINCE = "The words since."


def release(quarter: str, **changes: object) -> ReleaseReading:
    fields = {
        "ticker": "NVDA",
        "fiscal_quarter": quarter,
        "gives_outlook": False,
        "model": "test-model",
        "instructions_hash": "test",
        "release_accession": "0000000001-26-000001",
        "read_at": datetime(2026, 12, 1, tzinfo=UTC),
    }
    return ReleaseReading.model_validate(fields | changes)


def expecting(low: str = "95", high: str = "105", **changes: object) -> ReleaseReading:
    """2027Q2's release, which reports 100 and expects `low` to `high` of 2027Q3."""
    revenue = RevenueRange(low=Decimal(low), high=Decimal(high), quote=BEFORE)
    fields = {
        "gives_outlook": True,
        "revenue": RevenueAmount(value=Decimal(100), quote=BEFORE),
        "next_quarter": Outlook(period="2027Q3", revenue=revenue),
    }
    return release("2027Q2", **fields | changes)


def test_an_outlook_whose_scope_cannot_be_checked_is_not_compared():
    outlook = Outlook(
        period="2027Q3",
        revenue=RevenueRange(low=Decimal(95), high=Decimal(105), quote=BEFORE),
        eps_gaap=Range(low=Decimal("0.1"), high=Decimal("0.2"), quote=BEFORE),
    )
    refused = expecting(revenue=None, next_quarter=outlook, refused=[FigureName.REVENUE])
    absent = expecting(revenue=None, next_quarter=outlook)
    # Any outlook is infinitely far from a revenue of zero.
    zero = expecting(revenue=RevenueAmount(value=Decimal(0), quote=BEFORE), next_quarter=outlook)

    for before in (refused, absent, zero):
        figures = of(before, reporting("100", eps_gaap=eps("0.15"))).figures

        assert [f.not_compared for f in figures] == [NoResult.SCOPE_NOT_CHECKED] * 2
        assert [(f.against, f.percent_from_midpoint, f.usd_from_midpoint) for f in figures] == [
            (None, None, None)
        ] * 2
        assert [f.reported for f in figures] == [100, Decimal("0.15")]
        assert all(f.expected for f in figures)


def expecting_eps(low: str, high: str, basis: str = "eps_gaap") -> ReleaseReading:
    """With the revenue outlook of `expecting`, by which the scope is checked."""
    eps = Range(low=Decimal(low), high=Decimal(high), quote=BEFORE)
    revenue = RevenueRange(low=Decimal(95), high=Decimal(105), quote=BEFORE)
    outlook = {"period": "2027Q3", "revenue": revenue, basis: eps}
    return expecting(next_quarter=Outlook.model_validate(outlook))


def reporting(revenue: str | None = "100", **changes: object) -> ReleaseReading:
    own = None if revenue is None else RevenueAmount(value=Decimal(revenue), quote=SINCE)
    return release("2027Q3", revenue=own, **changes)


def eps(value: str) -> Amount:
    return Amount(value=Decimal(value), quote=SINCE)


def of(
    before: ReleaseReading | None, now: ReleaseReading | None, was_split: bool | None = False
) -> OutlookResult:
    return outlook_result("2027Q3", before, now, before_is_stored=True, was_split=was_split)


def only(result: OutlookResult, name: str = "revenue") -> FigureResult:
    [figure] = [each for each in result.figures if each.figure == name]
    assert result.not_compared is None
    return figure


@pytest.mark.parametrize(
    ("reported", "against", "percent"),
    [
        ("106", ResultAgainst.ABOVE, 6),
        # Exactly on an end is within.
        ("105", ResultAgainst.WITHIN, 5),
        ("100", ResultAgainst.WITHIN, 0),
        ("95", ResultAgainst.WITHIN, -5),
        ("94", ResultAgainst.BELOW, -6),
    ],
)
def test_revenue_is_set_against_the_range_and_its_midpoint(reported, against, percent):
    figure = only(of(expecting(), reporting(reported)))

    assert figure.figure is FigureName.REVENUE
    assert figure.against is against
    assert figure.percent_from_midpoint == pytest.approx(percent)
    assert figure.usd_from_midpoint is None
    assert figure.not_compared is None
    assert figure.expected is not None
    assert (figure.expected.low, figure.expected.high, figure.expected.quote) == (95, 105, BEFORE)
    assert figure.reported == Decimal(reported)


@pytest.mark.parametrize(
    ("low", "high", "reported", "against", "dollars"),
    [
        ("0.40", "0.50", "0.51", ResultAgainst.ABOVE, "0.06"),
        ("0.40", "0.50", "0.50", ResultAgainst.WITHIN, "0.05"),
        ("0.40", "0.50", "0.39", ResultAgainst.BELOW, "-0.06"),
        # A smaller loss per share than expected is above.
        ("-0.12", "-0.10", "-0.08", ResultAgainst.ABOVE, "0.03"),
        ("-0.12", "-0.10", "-0.12", ResultAgainst.WITHIN, "-0.01"),
        ("-0.12", "-0.10", "-0.13", ResultAgainst.BELOW, "-0.02"),
        # Around zero a percentage would mean nothing.
        ("-0.01", "0.01", "0.02", ResultAgainst.ABOVE, "0.02"),
    ],
)
@pytest.mark.parametrize("basis", ["eps_gaap", "eps_non_gaap"])
def test_eps_is_set_against_its_range_in_dollars(basis, low, high, reported, against, dollars):
    figure = only(
        of(expecting_eps(low, high, basis), reporting(None, **{basis: eps(reported)})), basis
    )

    assert figure.figure == basis
    assert figure.against is against
    assert figure.usd_from_midpoint == Decimal(dollars)
    assert figure.percent_from_midpoint is None


@pytest.mark.parametrize(
    ("expected", "other"), [("eps_gaap", "eps_non_gaap"), ("eps_non_gaap", "eps_gaap")]
)
def test_eps_is_never_compared_with_the_other_basis(expected, other):
    figure = only(
        of(expecting_eps("0.40", "0.50", expected), reporting("100", **{other: eps("0.45")})),
        expected,
    )

    assert figure.figure == expected
    assert (figure.reported, figure.against, figure.usd_from_midpoint) == (None, None, None)
    assert figure.not_compared is NoResult.NOT_IN_RELEASE


@pytest.mark.parametrize("refused", [[], [FigureName.NEXT_QUARTER_REVENUE]])
def test_eps_is_not_compared_without_a_revenue_outlook_to_check_the_scope_by(refused):
    outlook = Outlook(
        period="2027Q3", eps_gaap=Range(low=Decimal("0.4"), high=Decimal("0.5"), quote=BEFORE)
    )
    before = expecting(next_quarter=outlook, refused=refused)

    figure = only(of(before, reporting("100", eps_gaap=eps("0.45"))), "eps_gaap")

    assert (figure.against, figure.usd_from_midpoint) == (None, None)
    assert figure.not_compared is NoResult.SCOPE_NOT_CHECKED
    assert (figure.reported, figure.expected) == (Decimal("0.45"), outlook.eps_gaap)


@pytest.mark.parametrize(
    ("was_split", "why"),
    [(True, NoResult.SHARE_SPLIT), (None, NoResult.SPLIT_NOT_CHECKED)],
)
@pytest.mark.parametrize("basis", ["eps_gaap", "eps_non_gaap"])
def test_eps_is_not_compared_across_a_split_and_revenue_still_is(basis, was_split, why):
    before = expecting_eps("5.00", "5.20", basis)

    result = of(before, reporting("106", **{basis: eps("0.53")}), was_split)

    figure = only(result, basis)
    assert (figure.against, figure.usd_from_midpoint) == (None, None)
    assert figure.not_compared is why
    assert figure.reported == Decimal("0.53")
    assert figure.expected is not None
    revenue = only(result)
    assert (revenue.against, revenue.not_compared) == (ResultAgainst.ABOVE, None)


def test_every_figure_of_the_outlook_is_compared():
    before = expecting(
        next_quarter=Outlook(
            period="2027Q3",
            revenue=RevenueRange(low=Decimal(95), high=Decimal(105), quote=BEFORE),
            eps_gaap=Range(low=Decimal("0.1"), high=Decimal("0.2"), quote=BEFORE),
            eps_non_gaap=Range(low=Decimal("0.3"), high=Decimal("0.4"), quote=BEFORE),
        )
    )
    now = reporting("120", eps_gaap=eps("0.15"), eps_non_gaap=eps("0.25"))

    assert [(f.figure, f.against) for f in of(before, now).figures] == [
        (FigureName.REVENUE, ResultAgainst.ABOVE),
        (FigureName.EPS_GAAP, ResultAgainst.WITHIN),
        (FigureName.EPS_NON_GAAP, ResultAgainst.BELOW),
    ]


def test_a_refused_result_is_not_known_rather_than_not_given():
    figure = only(of(expecting(), reporting(None, refused=[FigureName.REVENUE])))

    assert (figure.against, figure.not_compared) == (None, NoResult.RESULT_REFUSED)
    assert figure.expected is not None


def test_a_refused_outlook_is_named_with_what_came():
    before = expecting(
        gives_outlook=None, next_quarter=None, refused=[FigureName.NEXT_QUARTER_REVENUE]
    )

    figure = only(of(before, reporting("100")))

    assert (figure.expected, figure.reported, figure.against) == (None, 100, None)
    assert figure.not_compared is NoResult.OUTLOOK_REFUSED


@pytest.mark.parametrize(
    ("low", "is_compared"),
    [("140", True), ("141", False), ("60", True), ("59", False)],
)
def test_an_outlook_for_another_scope_is_not_compared_nor_is_its_eps(low, is_compared):
    before = expecting(
        next_quarter=Outlook(
            period="2027Q3",
            revenue=RevenueRange(low=Decimal(low), high=Decimal(low), quote=BEFORE),
            eps_gaap=Range(low=Decimal("0.1"), high=Decimal("0.2"), quote=BEFORE),
        )
    )

    figures = of(before, reporting("150", eps_gaap=eps("0.3"))).figures

    assert [f.against is not None for f in figures] == [is_compared] * 2
    assert [f.not_compared for f in figures] == [
        None if is_compared else NoResult.SCOPE_CHANGED
    ] * 2
    # Both sides stay to be seen.
    assert [f.reported for f in figures] == [150, Decimal("0.3")]
    assert all(f.expected for f in figures)


def test_a_known_split_is_the_reason_even_before_the_release_is_read():
    result = of(expecting_eps("5.00", "5.20", "eps_gaap"), None, True)

    assert only(result, "eps_gaap").not_compared is NoResult.SHARE_SPLIT
    assert only(result, "revenue").not_compared is NoResult.RESULT_NOT_READ


def test_a_release_not_read_yet_leaves_the_outlook_to_be_seen():
    figure = only(of(expecting(), None))

    assert figure.expected is not None
    assert figure.not_compared is NoResult.RESULT_NOT_READ


@pytest.mark.parametrize(
    ("before", "is_stored", "why"),
    [
        (None, False, NoResults.NO_RELEASE_BEFORE),
        (None, True, NoResults.BEFORE_NOT_READ),
        (release("2027Q2"), True, NoResults.NO_OUTLOOK),
        # An outlook for the year alone, or in words.
        (release("2027Q2", gives_outlook=True), True, NoResults.NO_OUTLOOK),
        (release("2027Q2", gives_outlook=None), True, NoResults.NO_OUTLOOK),
        (
            release("2027Q2", gives_outlook=None, refused=[FigureName.YEAR_REVENUE]),
            True,
            NoResults.NO_OUTLOOK,
        ),
    ],
)
def test_without_an_outlook_for_the_quarter_the_reason_is_given(before, is_stored, why):
    result = outlook_result(
        "2027Q3", before, reporting(), before_is_stored=is_stored, was_split=False
    )

    assert (result.quarter_before, result.figures) == ("2027Q2", [])
    assert result.not_compared is why


def test_an_outlook_from_two_quarters_before_is_never_used():
    older = release(
        "2027Q1",
        gives_outlook=True,
        next_quarter=Outlook(
            period="2027Q2",
            revenue=RevenueRange(low=Decimal(95), high=Decimal(105), quote=BEFORE),
        ),
    )

    with pytest.raises(ValueError, match="2027Q1 is not the quarter before 2027Q3"):
        of(older, reporting())
    with pytest.raises(ValueError, match="2027Q2 is not 2027Q3"):
        of(expecting(), release("2027Q2"))


def test_a_first_quarter_follows_the_fourth_of_the_year_before():
    before = release(
        "2026Q4",
        gives_outlook=True,
        revenue=RevenueAmount(value=Decimal(100), quote=BEFORE),
        next_quarter=Outlook(
            period="2027Q1",
            revenue=RevenueRange(low=Decimal(95), high=Decimal(105), quote=BEFORE),
        ),
    )
    now = release("2027Q1", revenue=RevenueAmount(value=Decimal(94), quote=SINCE))

    result = outlook_result("2027Q1", before, now, before_is_stored=True, was_split=False)

    assert result.quarter_before == "2026Q4"
    assert only(result).against is ResultAgainst.BELOW


def expecting_both(gaap: tuple[str, str] | None, non_gaap: tuple[str, str] | None, **changes):
    revenue = RevenueRange(low=Decimal(95), high=Decimal(105), quote=BEFORE)
    ranges = {
        name: Range(low=Decimal(given[0]), high=Decimal(given[1]), quote=BEFORE)
        for name, given in (("eps_gaap", gaap), ("eps_non_gaap", non_gaap))
        if given
    }
    outlook = Outlook.model_validate({"period": "2027Q3", "revenue": revenue, **ranges})
    return expecting(next_quarter=outlook, **changes)


def condition(before: ReleaseReading | None, now: ReleaseReading | None, **known) -> EpsCondition:
    options = {"before_is_stored": True, "was_split": False} | known
    return eps_condition(outlook_result("2027Q3", before, now, **options), "2027Q3")


@pytest.mark.parametrize(
    ("low", "high", "reported", "against"),
    [
        pytest.param("0.50", "0.60", "0.49", "below", id="below the low end"),
        pytest.param("0.50", "0.60", "0.50", "within", id="equal to the low end"),
        pytest.param("0.50", "0.60", "0.54", "within", id="within, below the middle"),
        pytest.param("0.50", "0.50", "0.49", "below", id="below a single figure"),
        pytest.param("0.50", "0.50", "0.50", "within", id="equal to a single figure"),
        pytest.param("-0.30", "-0.20", "-0.31", "below", id="a larger loss"),
        pytest.param("-0.30", "-0.20", "-0.10", "above", id="a smaller loss"),
    ],
)
def test_the_eps_condition_warns_only_below_the_low_end(low, high, reported, against):
    found = condition(expecting_both(None, (low, high)), reporting(eps_non_gaap=eps(reported)))

    assert found.warns is (against == "below")
    assert found == EpsCondition(
        basis=EpsBasis.NON_GAAP,
        low=Decimal(low),
        high=Decimal(high),
        reported=Decimal(reported),
        against=ResultAgainst(against),
        not_known=None,
        waits_for=None,
    )


HIGH, LOW = ("2.00", "2.20"), ("0.10", "0.20")


@pytest.mark.parametrize(
    ("before", "now", "basis", "warns", "why"),
    [
        # GAAP far below its own outlook says nothing while there is a non-GAAP one.
        pytest.param(
            expecting_both(HIGH, LOW),
            {"eps_gaap": eps("0.01"), "eps_non_gaap": eps("0.15")},
            EpsBasis.NON_GAAP,
            False,
            None,
            id="non-GAAP goes first",
        ),
        pytest.param(
            expecting_both(LOW, None),
            {"eps_gaap": eps("0.05"), "eps_non_gaap": eps("0.90")},
            EpsBasis.GAAP,
            True,
            None,
            id="GAAP without a non-GAAP outlook",
        ),
        pytest.param(
            expecting_both(HIGH, LOW),
            {"eps_gaap": eps("0.01")},
            EpsBasis.NON_GAAP,
            False,
            NoResult.NOT_IN_RELEASE,
            id="only GAAP reported",
        ),
        pytest.param(
            expecting_both(LOW, None, refused=[FigureName.NEXT_QUARTER_EPS_NON_GAAP]),
            {"eps_gaap": eps("0.05"), "eps_non_gaap": eps("0.05")},
            EpsBasis.NON_GAAP,
            False,
            NoResult.OUTLOOK_REFUSED,
            id="a refused non-GAAP outlook is one",
        ),
        pytest.param(
            expecting_both(None, HIGH),
            {"refused": [FigureName.EPS_NON_GAAP]},
            EpsBasis.NON_GAAP,
            False,
            NoResult.RESULT_REFUSED,
            id="the result refused",
        ),
        pytest.param(
            expecting(),
            {"eps_non_gaap": eps("0.05")},
            None,
            False,
            NoResults.NO_OUTLOOK,
            id="a revenue outlook alone",
        ),
    ],
)
def test_the_eps_condition_compares_one_basis_and_names_why_it_is_not_known(
    before, now, basis, warns, why
):
    found = condition(before, reporting(**now))

    assert (found.basis, found.warns, found.not_known, found.waits_for) == (basis, warns, why, None)


@pytest.mark.parametrize(
    ("known", "why"),
    [
        ({"was_split": True}, NoResult.SHARE_SPLIT),
        ({"was_split": None}, NoResult.SPLIT_NOT_CHECKED),
    ],
)
def test_the_eps_condition_does_not_warn_across_a_split(known, why):
    found = condition(expecting_both(None, HIGH), reporting(eps_non_gaap=eps("0.50")), **known)

    assert (found.warns, found.not_known, found.waits_for) == (False, why, None)


@pytest.mark.parametrize(
    ("before", "now", "known", "waits_for"),
    [
        pytest.param(None, None, {}, "2027Q2", id="the release before not read"),
        pytest.param(None, None, {"before_is_outdated": True}, "2027Q2", id="or outdated"),
        pytest.param(None, None, {"before_is_stored": False}, None, id="no release before"),
        pytest.param(expecting_both(None, HIGH), None, {}, "2027Q3", id="its own not read"),
        pytest.param(
            expecting_both(None, HIGH),
            None,
            {"now_is_outdated": True},
            "2027Q3",
            id="its own outdated",
        ),
        # Whatever its own release says then changes nothing.
        pytest.param(expecting(), None, {}, None, id="its own not needed"),
        pytest.param(
            expecting_both(None, HIGH),
            None,
            {"was_split": True},
            None,
            id="split, so never compared",
        ),
        pytest.param(
            expecting_both(None, HIGH), None, {"was_split": None}, "2027Q3", id="split not known"
        ),
        pytest.param(expecting_both(None, HIGH, revenue=None), None, {}, None, id="scope"),
    ],
)
def test_the_eps_condition_names_the_release_it_waits_for(before, now, known, waits_for):
    found = condition(before, now, **known)

    assert (found.waits_for, found.warns) == (waits_for, False)
    assert found.not_known is not None
