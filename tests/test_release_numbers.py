"""What a Release Reading may hold, and what the page, the API and the validation derive from it.
Every release here is invented and every result worked out by hand."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from earnings_signals.release_numbers import (
    EpsBasis,
    NotCompared,
    OutlookState,
    eps_basis,
    next_quarter_change,
    next_quarter_not_compared,
    outlook_state,
    release_eps,
    release_numbers,
)
from earnings_signals.release_reading import (
    Amount,
    FigureName,
    Outlook,
    Range,
    ReleaseReading,
    RevenueAmount,
    RevenueRange,
    current_reading,
)
from earnings_signals.signals import Guidance


def amount(value: str) -> Amount:
    return Amount(value=Decimal(value), quote="Made up words.")


def revenue(value: str) -> RevenueAmount:
    return RevenueAmount(value=Decimal(value), quote="Made up words.")


def dollars(low: str, high: str) -> RevenueRange:
    return RevenueRange(low=Decimal(low), high=Decimal(high), quote="Made up words.")


def between(low: str, high: str) -> Range:
    return Range(low=Decimal(low), high=Decimal(high), quote="Made up words.")


def release(**changes: object) -> ReleaseReading:
    fields = {
        "ticker": "NVDA",
        "fiscal_quarter": "2027Q3",
        "gives_outlook": False,
        "model": "test-model",
        "instructions_hash": "test",
        "release_accession": "0000000001-26-000001",
        "read_at": datetime(2026, 12, 1, tzinfo=UTC),
    }
    return ReleaseReading.model_validate(fields | changes)


def next_quarter(low: str, high: str, reported: str | None = "100000000") -> ReleaseReading:
    return release(
        gives_outlook=True,
        revenue=None if reported is None else revenue(reported),
        next_quarter=Outlook(period="2027Q4", revenue=dollars(low, high)),
    )


def test_revenue_is_kept_in_whole_dollars_without_an_exponent():
    # 1.25 billion, as a reader multiplies it out.
    reading = release(
        revenue=RevenueAmount(value=Decimal("1.25") * Decimal("1E9"), quote="Made up.")
    )

    assert reading.revenue is not None
    assert str(reading.revenue.value) == "1250000000"
    assert '"value":"1250000000"' in reading.model_dump_json()


@pytest.mark.parametrize(
    "wrong",
    [
        pytest.param({"revenue": {"value": "1.5", "quote": "Made up."}}, id="revenue in billions"),
        pytest.param({"revenue": {"value": "-1", "quote": "Made up."}}, id="negative revenue"),
        pytest.param(
            {"gives_outlook": True, "next_quarter": Outlook(period="2027Q3")}, id="reported quarter"
        ),
        pytest.param(
            {"gives_outlook": True, "next_quarter": Outlook(period="2028")}, id="year as quarter"
        ),
        pytest.param({"gives_outlook": True, "year": Outlook(period="2026")}, id="year before"),
        pytest.param({"gives_outlook": True, "year": Outlook(period="2029")}, id="two years on"),
        pytest.param({"gives_outlook": True, "year": Outlook(period="2027Q4")}, id="quarter"),
        pytest.param({"year": Outlook(period="2027")}, id="an outlook in a release without one"),
        pytest.param({"refused": [FigureName.NEXT_QUARTER_REVENUE]}, id="refused outlook of none"),
        pytest.param({"refused": [FigureName.YEAR_EPS_GAAP]}, id="refused year of none"),
        pytest.param(
            {"eps_gaap": amount("1"), "refused": [FigureName.EPS_GAAP]}, id="refused and there"
        ),
    ],
)
def test_a_contradiction_is_refused(wrong):
    with pytest.raises(ValidationError):
        release(**wrong)


def test_a_refused_outlook_leaves_it_not_known_whether_there_is_one():
    reading = release(gives_outlook=None, refused=[FigureName.NEXT_QUARTER_REVENUE])

    assert outlook_state(Guidance.NONE, reading) is OutlookState.NOT_KNOWN
    # Another figure says nothing about the outlook.
    without = release(gives_outlook=False, refused=[FigureName.EPS_GAAP])
    assert outlook_state(Guidance.NONE, without) is OutlookState.NONE


def test_a_range_goes_from_low_to_high():
    assert between("5", "5").midpoint == 5
    with pytest.raises(ValidationError):
        between("6", "5")


def test_the_quarter_after_a_fourth_one_is_in_the_next_year():
    reading = release(
        fiscal_quarter="2027Q4",
        gives_outlook=True,
        next_quarter=Outlook(period="2028Q1"),
        year=Outlook(period="2028"),
    )

    assert reading.next_quarter is not None


def test_a_reading_of_a_release_replaced_since_does_not_count():
    reading = release()

    assert current_reading(reading, "0000000001-26-000001") == reading
    assert current_reading(reading, "0000000001-26-000002") is None
    # Nothing stored for the quarter any more, or nothing read.
    assert current_reading(reading, None) is None
    assert current_reading(None, "0000000001-26-000001") is None


@pytest.mark.parametrize(
    ("guidance", "gives_outlook", "state"),
    [
        (Guidance.RAISED, None, OutlookState.RAISED),
        (Guidance.MAINTAINED, True, OutlookState.MAINTAINED),
        (Guidance.LOWERED, False, OutlookState.LOWERED),
        (Guidance.NONE, True, OutlookState.NEW_PERIOD),
        (Guidance.NONE, False, OutlookState.NONE),
        # The model's outlook was refused.
        (Guidance.NONE, None, OutlookState.NOT_KNOWN),
        # The call is not read, or was read without the release.
        (None, False, OutlookState.NONE),
        (None, True, OutlookState.NOT_KNOWN),
    ],
)
def test_the_outlook_state_needs_both_readings(guidance, gives_outlook, state):
    assert outlook_state(guidance, release(gives_outlook=gives_outlook)) is state


@pytest.mark.parametrize(
    ("guidance", "state"),
    [
        (Guidance.LOWERED, OutlookState.LOWERED),
        (Guidance.NONE, OutlookState.NOT_KNOWN),
        (None, OutlookState.NOT_KNOWN),
    ],
)
def test_without_a_release_reading_none_is_never_claimed(guidance, state):
    assert outlook_state(guidance, None) is state


@pytest.mark.parametrize(
    ("low", "high", "change"),
    [
        ("90000000", "100000000", -5),
        ("80000000", "80000000", -20),
        ("95000000", "105000000", 0),
        ("110000000", "120000000", 15),
    ],
)
def test_the_next_quarters_midpoint_is_compared_with_the_reported_quarter(low, high, change):
    assert next_quarter_change(next_quarter(low, high)) == pytest.approx(change)


@pytest.mark.parametrize(
    "reading",
    [
        None,
        release(),
        next_quarter("90", "100", reported=None),
        next_quarter("90", "100", reported="0"),
        release(
            gives_outlook=True,
            revenue=revenue("100"),
            year=Outlook(period="2027", revenue=dollars("500", "600")),
        ),
    ],
    ids=["nothing read", "no outlook", "revenue not known", "no revenue", "a year only"],
)
def test_a_missing_side_leaves_the_change_not_known(reading):
    assert next_quarter_change(reading) is None
    assert next_quarter_not_compared(reading) is None


@pytest.mark.parametrize(
    ("low", "high", "change"),
    [
        ("60000000", "60000000", -40),
        ("59000000", "60999998", None),
        ("130000000", "150000000", 40),
        ("140000001", "140000001", None),
    ],
)
def test_an_outlook_more_than_40_percent_away_is_not_compared(low, high, change):
    reading = next_quarter(low, high)

    numbers = release_numbers(reading, Guidance.NONE, None, None)

    reason = NotCompared.SCOPE_CHANGED if change is None else None
    assert next_quarter_not_compared(reading) is reason
    assert numbers.next_quarter_not_compared is reason
    assert numbers.next_quarter_change == (None if change is None else pytest.approx(change))
    # The figures themselves are still there.
    assert (numbers.next_quarter, numbers.revenue) == (reading.next_quarter, reading.revenue)


@pytest.mark.parametrize(
    ("source", "gaap", "non_gaap", "basis"),
    [
        ("1.10", "1.10", "1.30", EpsBasis.GAAP),
        ("1.30", "1.10", "1.30", EpsBasis.NON_GAAP),
        ("1.10", "1.10", "1.10", EpsBasis.BOTH),
        ("1.20", "1.10", "1.30", EpsBasis.NEITHER),
        ("1.11", "1.10", "1.30", EpsBasis.NEITHER),
        ("-0.05", "0.05", None, EpsBasis.NEITHER),
        # The source sometimes gives more digits than the Company.
        ("1.1049", "1.10", "1.30", EpsBasis.GAAP),
        ("1.095", "1.10", "1.30", EpsBasis.GAAP),
        ("1.1051", "1.10", "1.30", EpsBasis.NEITHER),
        # Near both of two different figures: the nearer one, if there is one.
        ("1.101", "1.10", "1.104", EpsBasis.GAAP),
        ("1.103", "1.10", "1.104", EpsBasis.NON_GAAP),
        ("1.105", "1.10", "1.11", EpsBasis.NOT_KNOWN),
        ("1.102", "1.10", "1.100", EpsBasis.BOTH),
        # The Company gives no non-GAAP figure.
        ("1.10", "1.10", None, EpsBasis.GAAP),
        ("1.20", "1.10", None, EpsBasis.NEITHER),
        # Every Company gives a GAAP figure, so without one something was missed.
        ("1.20", None, "1.30", EpsBasis.NOT_KNOWN),
        ("1.30", None, "1.30", EpsBasis.NON_GAAP),
        ("1.20", None, None, EpsBasis.NOT_KNOWN),
        (None, "1.10", "1.30", EpsBasis.NOT_KNOWN),
    ],
)
def test_the_sources_eps_is_told_from_the_companys_two(source, gaap, non_gaap, basis):
    reading = release(
        eps_gaap=None if gaap is None else amount(gaap),
        eps_non_gaap=None if non_gaap is None else amount(non_gaap),
    )

    assert eps_basis(None if source is None else Decimal(source), reading) is basis


def test_a_refused_figure_is_not_taken_for_one_the_company_does_not_give():
    refused = release(eps_gaap=amount("1.10"), refused=[FigureName.EPS_NON_GAAP])

    assert eps_basis(Decimal("1.20"), refused) is EpsBasis.NOT_KNOWN
    assert eps_basis(Decimal("1.10"), refused) is EpsBasis.GAAP
    assert release_eps(refused) is None
    assert eps_basis(Decimal("1.10"), None) is EpsBasis.NOT_KNOWN


def test_the_releases_eps_is_non_gaap_and_gaap_only_when_there_is_none():
    both = release(eps_gaap=amount("1.10"), eps_non_gaap=amount("1.30"))

    assert release_eps(both) == Decimal("1.30")
    assert release_eps(release(eps_gaap=amount("1.10"))) == Decimal("1.10")
    assert release_eps(release()) is None
    assert release_eps(None) is None


def test_the_view_holds_the_figures_and_what_follows_from_them():
    reading = next_quarter("90000000", "100000000").model_copy(update={"eps_gaap": amount("1.10")})

    numbers = release_numbers(reading, Guidance.NONE, Decimal("1.10"), None)

    assert numbers.read_at == reading.read_at
    assert numbers.outlook is OutlookState.NEW_PERIOD
    assert numbers.next_quarter == reading.next_quarter
    assert numbers.next_quarter_change == pytest.approx(-5)
    assert numbers.eps_basis is EpsBasis.GAAP
    assert (numbers.revenue, numbers.eps_gaap) == (reading.revenue, reading.eps_gaap)
    assert numbers.gives_outlook


def test_the_view_without_a_release_reading_holds_nothing_made_up():
    numbers = release_numbers(None, Guidance.RAISED, Decimal("1.10"), None)

    assert numbers.model_dump(exclude_none=True) == {
        "is_outdated": False,
        "outlook": OutlookState.RAISED,
        "eps_basis": EpsBasis.NOT_KNOWN,
        "eps_basis_not_stated": [],
        "refused": [],
    }


def test_the_figures_only_the_model_gives_a_basis_are_named(announcement):
    sentence = "Diluted earnings per share were $1.10; adjusted earnings per share were $1.30."
    text = f"{sentence} Non-GAAP measures are explained below."
    reading = release(
        eps_gaap=Amount(value=Decimal("1.10"), quote=sentence),
        eps_non_gaap=Amount(value=Decimal("1.30"), quote=sentence),
    )

    numbers = release_numbers(
        reading, None, None, announcement.model_copy(update={"release_text": text})
    )

    assert numbers.eps_basis_not_stated == [FigureName.EPS_GAAP]
