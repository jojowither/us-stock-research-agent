"""Which figures of an Earnings Release are kept. Every release and number is made up."""

import subprocess
import sys
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from earnings_signals.calls import Announcement
from earnings_signals.release_instructions import (
    FoundRevenue,
    ReleaseFigures,
    release_instructions,
    release_instructions_hash,
)
from earnings_signals.release_quotes import ReleaseText
from earnings_signals.release_reader import ReleaseToRead, checked_reading
from earnings_signals.release_reading import Amount, FigureName, Range, ReleaseReading

READ_AT = datetime(2026, 11, 17, 23, tzinfo=UTC)

HEADLINE = "Chipco Reports Third Quarter Fiscal 2027 Results"
RELEASE = f"""{HEADLINE}

Revenue for the third quarter of fiscal 2027 was $5.12 billion, up 20% from $4.27 billion a year ago.
GAAP and non-GAAP earnings per diluted share were $1.10 and $1.25, respectively.

Fourth Quarter of Fiscal 2027 Outlook
Revenue is expected to be $5.50 billion, plus or minus 2%.
GAAP and non-GAAP diluted earnings per share are expected to be $1.20 to $1.24 and $1.35 to $1.39, respectively.

Fiscal Year 2027 Outlook
We expect total revenue of $19.0 billion to $19.4 billion.
Non-GAAP diluted earnings per share are expected to be $4.80 to $4.90, compared to our previous outlook of $4.60 to $4.70.

CHIPCO CONDENSED CONSOLIDATED STATEMENTS OF OPERATIONS
(in millions, except per share data)
Three Months Ended Nine Months Ended
October 25, 2026 October 26, 2025 October 25, 2026 October 26, 2025
Data center $4,000 $3,100 $11,000 $8,000
Total revenue $5,123 $4,270 $14,001 $11,850
Net income per share:
Basic $1.12 $0.92 $3.05 $2.40
Diluted $1.10 $0.90 $3.00 $2.35

RECONCILIATION OF GAAP TO NON-GAAP FINANCIAL MEASURES
(in millions, except per share data)
Three Months Ended
October 25, 2026 October 26, 2025
GAAP net income per diluted share $1.10 $0.90
Non-GAAP net income per diluted share $1.25 $1.02
"""  # noqa: E501
REVENUE_ROW = "Total revenue $5,123 $4,270 $14,001 $11,850"
DILUTED_ROW = "Diluted $1.10 $0.90 $3.00 $2.35"
NEXT_REVENUE = "Revenue is expected to be $5.50 billion, plus or minus 2%."
NEXT_EPS = (
    "GAAP and non-GAAP diluted earnings per share are expected to be $1.20 to $1.24 and $1.35 "
    "to $1.39, respectively."
)
YEAR_REVENUE = "We expect total revenue of $19.0 billion to $19.4 billion."
YEAR_EPS = (
    "Non-GAAP diluted earnings per share are expected to be $4.80 to $4.90, compared to our "
    "previous outlook of $4.60 to $4.70."
)


def money(quote: str, figure: str, unit: str = "millions") -> dict:
    return {"quote": quote, "figure": figure, "unit": unit}


def eps(quote: str, figure: str) -> dict:
    return {"quote": quote, "figure": figure}


def outlook(**figures) -> dict:
    return {"revenue": None, "eps_gaap": None, "eps_non_gaap": None} | figures


def figures(**found) -> dict:
    """What the model answers; without arguments, that the release gives nothing."""
    return {
        "gives_outlook": False,
        "outlook_quote": None,
        "next_quarter": None,
        "year": None,
        "revenue": None,
        "eps_gaap": None,
        "eps_non_gaap": None,
    } | found


def checked(text: str, quarter: str = "2027Q3", **found) -> ReleaseReading:
    announcement = Announcement(
        ticker="NVDA",
        fiscal_quarter=quarter,
        period_end=date(2026, 10, 25),
        announced_at=datetime(2026, 11, 17, 21, 20, tzinfo=UTC),
        accession_number="0000000001-26-000001",
        release_text=text,
    )
    answer = ReleaseFigures.model_validate(figures(**found))
    return checked_reading(answer, announcement, "test-model", READ_AT)


def bounds(found: Range | None) -> tuple[Decimal, Decimal] | None:
    return None if found is None else (found.low, found.high)


def between(low: str, high: str) -> tuple[Decimal, Decimal]:
    return Decimal(low), Decimal(high)


def next_revenue(text: str, quote: str, figure: str, unit: str = "millions"):
    """The low and high end kept, or None, which is then a refusal."""
    reading = checked(text, next_quarter=outlook(revenue=money(quote, figure, unit)))
    if reading.next_quarter is None:
        assert reading.refused == [FigureName.NEXT_QUARTER_REVENUE]
        return None
    assert reading.refused == []
    return bounds(reading.next_quarter.revenue)


def next_eps(text: str, quote: str, figure: str, *, non_gaap: bool = True):
    name = "eps_non_gaap" if non_gaap else "eps_gaap"
    reading = checked(text, next_quarter=outlook() | {name: eps(quote, figure)})
    if reading.next_quarter is None:
        assert reading.refused == [f"next_quarter_{name}"]
        return None
    return bounds(getattr(reading.next_quarter, name))


def reported_revenue(text: str, quote: str, figure: str, unit: str = "millions") -> Decimal | None:
    reading = checked(text, revenue=money(quote, figure, unit))
    if reading.revenue is None:
        assert reading.refused == [FigureName.REVENUE]
        return None
    return reading.revenue.value


def reported_eps(text: str, quote: str, figure: str, *, non_gaap: bool = False) -> Decimal | None:
    name = "eps_non_gaap" if non_gaap else "eps_gaap"
    found = {name: eps(quote, figure)}
    reading = checked(text, "2027Q3", **found)
    kept = getattr(reading, name)
    if kept is None:
        assert reading.refused == [name]
        return None
    return kept.value


# A whole release


def test_every_figure_a_release_prints_is_kept_with_its_quote():
    reading = checked(
        RELEASE,
        gives_outlook=True,
        outlook_quote=NEXT_REVENUE,
        revenue=money(REVENUE_ROW, "$5,123"),
        eps_gaap=eps(DILUTED_ROW, "$1.10"),
        eps_non_gaap=eps("Non-GAAP net income per diluted share $1.25 $1.02", "$1.25"),
        next_quarter=outlook(
            revenue=money(NEXT_REVENUE, "$5.50 billion, plus or minus 2%", "billions"),
            eps_gaap=eps(NEXT_EPS, "$1.20 to $1.24"),
            eps_non_gaap=eps(NEXT_EPS, "$1.35 to $1.39"),
        ),
        year=outlook(
            period="2027",
            revenue=money(YEAR_REVENUE, "$19.0 billion to $19.4 billion", "billions"),
            eps_non_gaap=eps(YEAR_EPS, "$4.80 to $4.90"),
        ),
    )

    assert reading.refused == []
    assert reading.gives_outlook is True
    assert reading.revenue is not None and reading.eps_gaap is not None
    assert reading.eps_non_gaap is not None
    assert reading.revenue.value == Decimal("5123000000")
    assert reading.revenue.quote == REVENUE_ROW
    assert (reading.eps_gaap.value, reading.eps_non_gaap.value) == between("1.10", "1.25")
    assert reading.next_quarter is not None and reading.year is not None
    assert reading.next_quarter.period == "2027Q4"
    assert bounds(reading.next_quarter.revenue) == between("5390000000", "5610000000")
    assert bounds(reading.next_quarter.eps_gaap) == between("1.20", "1.24")
    assert bounds(reading.next_quarter.eps_non_gaap) == between("1.35", "1.39")
    assert reading.year.period == "2027"
    assert bounds(reading.year.revenue) == between("19000000000", "19400000000")
    assert reading.year.eps_gaap is None
    assert bounds(reading.year.eps_non_gaap) == between("4.80", "4.90")
    assert (reading.model, reading.instructions_hash) == ("test-model", release_instructions_hash())
    assert (reading.release_accession, reading.read_at) == ("0000000001-26-000001", READ_AT)


def test_a_refused_figure_costs_no_other_figure():
    reading = checked(
        RELEASE, revenue=money(REVENUE_ROW, "$4,270"), eps_gaap=eps(DILUTED_ROW, "$1.10")
    )

    assert reading.refused == [FigureName.REVENUE]
    assert reading.revenue is None
    assert reading.eps_gaap is not None


# The quote


@pytest.mark.parametrize(
    ("quote", "figure"),
    [
        ("Total revenue $5,124 $4,270 $14,001 $11,850", "$5,124"),
        (REVENUE_ROW, "$5,124"),
        (REVENUE_ROW, "5,12"),
        ("Total revenue $5,123 $14,001", "$5,123"),
        ("Sales $5,123", "$5,123"),
        ("otal revenue $5,12", "$5,12"),
        ("", "$5,123"),
        (REVENUE_ROW, ""),
    ],
    ids=[
        "changed-digit",
        "figure-not-in-quote",
        "cut-digits",
        "cells-left-out",
        "other-words",
        "quote-cuts-a-number",
        "no-quote",
        "no-figure",
    ],
)
def test_a_quote_or_figure_that_is_not_printed_is_refused(quote, figure):
    assert reported_revenue(RELEASE, quote, figure) is None


@pytest.mark.parametrize(
    "quote",
    [
        "Total  revenue\n$5,123 $4,270 $14,001 $11,850",
        f'"{REVENUE_ROW}"',
        "Total revenue $ 5,123 $ 4,270 $ 14,001 $ 11,850",
    ],
    ids=["spaces", "added-marks", "spaces-behind-signs"],
)
def test_a_quote_may_differ_in_spaces_and_the_marks_around_it(quote):
    assert reported_revenue(RELEASE, quote, "$5,123") == Decimal("5123000000")


# Units


@pytest.mark.parametrize(
    ("heading", "cell", "unit", "expected"),
    [
        ("(in thousands, except per share data)", "$5,123,000", "thousands", "5123000000"),
        ("(In millions)", "$5,123", "millions", "5123000000"),
        ("(In billions)", "$5.123", "billions", "5123000000"),
        ("(in millions)", "$5,123", "thousands", None),
        ("(in thousands)", "$5,123,000", "millions", None),
        ("(unaudited)", "$5,123", "millions", None),
        ("(unaudited)", "$5,123,000,000", "dollars", "5123000000"),
    ],
)
def test_the_unit_is_the_one_above_the_table(heading, cell, unit, expected):
    text = f"{heading}\nThree Months Ended\nOctober 25, 2026\nRevenue {cell}\n"

    found = reported_revenue(text, f"Revenue {cell}", cell, unit)

    assert found == (None if expected is None else Decimal(expected))


def test_a_figure_that_says_its_unit_needs_none_from_the_model():
    sentence = (
        "For the fourth quarter of fiscal 2027, we expect revenue of $4.7 billion +/- $200 million."
    )
    figure = "$4.7 billion +/- $200 million"

    assert next_revenue(sentence, sentence, figure, "dollars") == between(
        "4500000000", "4900000000"
    )


def test_the_figures_own_unit_goes_before_the_tables():
    text = "(in thousands)\nFourth Quarter Fiscal 2027 Outlook\nRevenue $5.5 billion\n"

    assert next_revenue(text, "Revenue $5.5 billion", "$5.5 billion", "billions") == between(
        "5500000000", "5500000000"
    )


# Ranges


@pytest.mark.parametrize(
    ("words", "unit", "low", "high"),
    [
        ("$480 million to $510 million", "millions", "480000000", "510000000"),
        ("$480 to $510 million", "millions", "480000000", "510000000"),
        ("$480 million - $510 million", "millions", "480000000", "510000000"),
        ("$480–$510 million", "millions", "480000000", "510000000"),
        ("between $480 million and $510 million", "millions", "480000000", "510000000"),
        ("$500 million, plus or minus $10 million", "millions", "490000000", "510000000"),
        ("$500 million ± 2%", "millions", "490000000", "510000000"),
        ("$500 million +/- $10 million", "millions", "490000000", "510000000"),
        ("$1.0 billion, plus or minus $50 million", "billions", "950000000", "1050000000"),
        ("approximately $500 million", "millions", "500000000", "500000000"),
    ],
)
def test_an_outlook_is_kept_as_its_low_and_high_end(words, unit, low, high):
    sentence = f"For the fourth quarter of fiscal 2027, we expect revenue of {words}."
    figure = words.removeprefix("between ").removeprefix("approximately ")

    assert next_revenue(sentence, sentence, figure, unit) == between(low, high)


@pytest.mark.parametrize(
    "words",
    [
        "We pay a dividend per share of",
        "Cash dividends declared per share",
        "Stock-based compensation per diluted share",
        "The average price per share was",
        "Book value per share",
        "Free cash flow per diluted share",
        "Revenue per share",
    ],
)
def test_another_amount_per_share_is_no_earnings_per_share(words):
    line = f"{words} $0.25"

    assert reported_eps(line, line, "$0.25") is None


OUTLOOK_HEADING = "Fourth Quarter of Fiscal 2027 Outlook"


@pytest.mark.parametrize(
    "change", ["14 percent", "14%", "12% to 14%", "150 basis points", "150 basis-points", "2x"]
)
def test_a_percentage_and_an_amount_after_it_are_no_range(change):
    revenue = f"Revenue grew {change} to $4.4 billion."
    own_eps = f"GAAP diluted earnings per share grew {change} to $1.10, from $0.96."

    assert reported_revenue(revenue, revenue, "$4.4 billion") == Decimal(4_400_000_000)
    assert reported_eps(own_eps, own_eps, "$1.10") == Decimal("1.10")
    assert reported_revenue(revenue, revenue, f"{change} to $4.4 billion") is None


def test_an_outlook_after_a_percentage_keeps_its_own_range():
    sentence = "Revenue is expected to grow 14 percent to $4.4 billion to $4.6 billion."
    text = f"{OUTLOOK_HEADING}\n{sentence}"

    assert next_revenue(text, sentence, "$4.4 billion to $4.6 billion") == between(
        "4400000000", "4600000000"
    )


def test_an_amount_and_a_percentage_after_it_are_no_range():
    row = "Total revenue $4,400 - 14%"
    text = f"(in millions)\nThree Months Ended October 25, 2026\n{row}"

    assert reported_revenue(text, row, "$4,400") == Decimal(4_400_000_000)
    assert reported_revenue(text, row, "$4,400 - 14%") is None


@pytest.mark.parametrize("figure", ["12 - 14%", "12 to 14 percent", "12 to 14 percentage points"])
def test_a_range_of_percentages_that_says_so_only_at_its_end_is_no_money(figure):
    row = f"Total revenue growth {figure}"
    text = f"{OUTLOOK_HEADING}\n(in millions)\n{row}"

    assert next_revenue(text, row, figure) is None
    assert next_revenue(text, row, figure.split(" p")[0].rstrip("%")) is None


@pytest.mark.parametrize("unit", ["percent", "percentage points", "basis points", "basis-points"])
def test_a_small_range_of_percentages_is_no_earnings_per_share(unit):
    sentence = f"Growth of non-GAAP diluted EPS is expected to be 0.10 to 0.14 {unit}."

    assert next_eps(f"{OUTLOOK_HEADING}\n{sentence}", sentence, "0.10 to 0.14") is None


@pytest.mark.parametrize(
    "words",
    [
        "Revenue is expected to grow from",
        "Revenue is expected to rise 14 percent from",
        "Revenue is expected to decline from",
        "We are raising our revenue outlook from",
        "We expect revenue growth from",
        "Revenue is expected to go from",
        "Revenue is expected to grow by about",
        "Revenue is expected to rise approximately",
        "We expect revenue growth of",
    ],
)
def test_a_change_is_not_the_range_of_the_outlook(words):
    sentence = f"{words} $3.9 billion to $4.4 billion."
    text = f"{OUTLOOK_HEADING}\n{sentence}"

    assert next_revenue(text, sentence, "$3.9 billion to $4.4 billion") is None


def test_a_change_of_earnings_per_share_is_not_the_range_of_the_outlook():
    sentence = "Non-GAAP diluted EPS is expected to grow from $0.96 to $1.10."

    assert next_eps(f"{OUTLOOK_HEADING}\n{sentence}", sentence, "$0.96 to $1.10") is None


@pytest.mark.parametrize(
    "words",
    [
        "Revenue is expected to be from",
        "Our raised revenue outlook is from",
        "We expect revenue to grow, ranging from",
        "We expect growth to go on, with revenue between",
    ],
)
def test_a_range_may_be_said_with_from_or_between(words):
    joined = "and" if words.endswith("between") else "to"
    figure = f"$4.3 billion {joined} $4.4 billion"
    text = f"{OUTLOOK_HEADING}\n{words} {figure}."

    assert next_revenue(text, f"{words} {figure}.", figure) == between("4300000000", "4400000000")


@pytest.mark.parametrize("figure", ["$4.3 billion", "$4.4 billion"])
def test_an_end_of_a_range_with_brackets_in_it_is_not_the_outlook(figure):
    sentence = "We expect revenue of $4.3 billion (up 12%) to $4.4 billion (up 14%)."

    assert next_revenue(f"{OUTLOOK_HEADING}\n{sentence}", sentence, figure) is None


def test_a_change_with_its_percentage_in_brackets_leaves_the_result():
    sentence = "Revenue increased $0.5 billion (13 percent) to $4.4 billion."

    assert reported_revenue(sentence, sentence, "$4.4 billion") == Decimal(4_400_000_000)


def test_one_end_of_a_range_is_not_the_outlook():
    sentence = "For the fourth quarter of fiscal 2027, we expect revenue of $480 to $510 million."

    assert next_revenue(sentence, sentence, "$510 million") is None
    assert next_revenue(sentence, sentence, "$480") is None


def test_two_cells_are_one_range_if_the_release_prints_it_in_words():
    row = "Non-GAAP diluted earnings per share $1.05 $1.15"
    table = f"Reconciliation of Fourth Quarter Fiscal 2027 Guidance\n{row}\n"
    assert next_eps(table, row, "$1.05") == between("1.05", "1.05")
    assert next_eps(table, row, "$1.05 $1.15") is None

    text = f"We expect non-GAAP earnings per diluted share of $1.05 to $1.15.\n{table}"
    assert next_eps(text, row, "$1.05 $1.15") == between("1.05", "1.15")
    assert next_eps(text, row, "$1.05") is None
    assert next_eps(text, row, "$1.15") is None


def test_the_columns_for_low_and_high_are_one_range():
    text = """Fourth Quarter Fiscal 2027 Outlook
(in millions, except per share data)
Low High
Revenue $480 $510
Non-GAAP diluted earnings per share $1.05 $1.15
"""

    assert next_revenue(text, "Revenue $480 $510", "$480 $510") == between("480000000", "510000000")
    row = "Non-GAAP diluted earnings per share $1.05 $1.15"
    assert next_eps(text, row, "$1.05 $1.15") == between("1.05", "1.15")
    assert next_eps(text, row, "$1.05") is None


def test_low_middle_and_high_are_one_range_with_or_without_the_middle():
    row = "Revenue $480 $495 $510 $480 $495 $510"
    text = f"""Fourth Quarter Fiscal 2027 Outlook
(in millions)
GAAP non-GAAP
Low Mid High Low Mid High
{row}
"""

    kept = between("480000000", "510000000")
    assert next_revenue(text, row, "$480 $495 $510") == kept
    assert next_revenue(text, row, "$480 $510") == kept
    assert next_revenue(text, row, "$495") is None


def test_a_limit_is_no_figure():
    sentence = "For the fourth quarter of fiscal 2027, we expect revenue of at least $500 million."

    assert next_revenue(sentence, sentence, "$500 million") is None


@pytest.mark.parametrize("words", ["the high end of our range", "the upper end of the range"])
def test_an_end_of_a_range_in_words_is_no_figure(words):
    sentence = f"We now expect fiscal year 2027 revenue at {words}, or $19.4 billion."
    year = outlook(period="2027", revenue=money(sentence, "$19.4 billion", "billions"))

    assert checked(sentence, year=year).refused == [FigureName.YEAR_REVENUE]


def test_an_empty_cell_is_zero():
    row = "Diluted earnings per share $ \u2014 $0.05"
    text = f"Three Months Ended\nOctober 25, 2026 October 26, 2025\n{row}\n"

    assert reported_eps(text, row, "$ \u2014") == Decimal(0)
    assert reported_eps(text, row, "$0.05") is None


@pytest.mark.parametrize(
    ("words", "figure"),
    [
        ("revenue of $480 million, +/- $15 million", "$15 million"),
        ("revenue of $480 million, including $15 million from Partco", "$15 million"),
        ("revenue to increase by $15 million", "$15 million"),
        ("revenue to grow $15 million", "$15 million"),
    ],
)
def test_what_is_only_added_or_within_is_not_the_figure(words, figure):
    sentence = f"For the fourth quarter of fiscal 2027, we expect {words}."

    assert next_revenue(sentence, sentence, figure) is None


def test_a_figure_with_plus_or_minus_in_the_line_below_is_not_taken_without_it():
    text = """Fourth Quarter Fiscal 2027 Outlook
(in millions)
Revenue $480
+/- $15
"""

    assert next_revenue(text, "Revenue $480", "$480") is None


# Losses


@pytest.mark.parametrize(
    ("words", "figure", "expected"),
    [
        ("GAAP net loss per diluted share was $(0.12)", "$(0.12)", "-0.12"),
        ("GAAP net loss per diluted share was $0.12", "$0.12", "-0.12"),
        ("GAAP diluted earnings per share were -$0.12", "-$0.12", "-0.12"),
        ("GAAP diluted earnings per share were $0.12", "$0.12", "0.12"),
    ],
)
def test_a_loss_is_negative(words, figure, expected):
    sentence = f"{words} for the third quarter of fiscal 2027."

    assert reported_eps(sentence, sentence, figure) == Decimal(expected)


def test_brackets_left_out_of_the_figure_still_make_a_loss():
    text = "Three Months Ended\nOctober 25, 2026\nNet income (loss) per diluted share $(0.12)\n"

    assert reported_eps(text, text.splitlines()[2], "0.12") == Decimal("-0.12")


def test_a_range_of_losses_goes_from_the_larger_loss_to_the_smaller():
    sentence = (
        "For the fourth quarter of fiscal 2027, we expect a non-GAAP net loss per diluted share "
        "of $0.10 to $0.05."
    )

    assert next_eps(sentence, sentence, "$0.10 to $0.05") == between("-0.10", "-0.05")


# The period


@pytest.mark.parametrize(
    "figure",
    ["$4,270", "$14,001", "$11,850"],
    ids=["year-ago", "nine-months", "nine-months-a-year-ago"],
)
def test_a_figure_from_another_column_is_refused(figure):
    assert reported_revenue(RELEASE, REVENUE_ROW, figure) is None


@pytest.mark.parametrize(
    ("figure", "is_kept"), [("$480", True), ("$400", False), ("$1,300", False), ("$1,200", False)]
)
@pytest.mark.parametrize(
    "headings",
    [
        "Three Months Ended October 25, Nine Months Ended October 25, 2026 2025 2026 2025",
        "Three Months Ended October 25, 2026 2025 Nine Months Ended October 25, 2026 2025",
    ],
)
def test_a_statement_on_one_line_is_read_by_its_columns(headings, figure, is_kept):
    line = (
        f"Statements of Operations (in millions) {headings} Revenue $480 $400 $1,300 $1,200 "
        "Operating expenses: Research and development $90 $80 $270 $240"
    )

    kept = reported_revenue(line, line, figure)

    assert kept == (Decimal("480000000") if is_kept else None)


def test_unclear_columns_are_trusted_only_if_one_of_them_is_of_the_period():
    row = "Diluted earnings per share $1.10 $1.05 $0.90 $3.00"
    text = f"Quarters Ended\nOctober 25, 2026 October 26, 2025\n{row}\n"

    assert reported_eps(text, row, "$1.10") == Decimal("1.10")
    assert next_eps(text, row, "$1.10", non_gaap=False) is None

    row = "Diluted earnings per share $1.10 $1.05 $0.90 $3.00 $2.95"
    text = f"October 25, 2026 October 26, 2025\n{row}\n"
    assert reported_eps(text, row, "$3.00") == Decimal("3.00")


def test_the_quarter_before_beside_the_reported_one_is_refused():
    text = "(in millions)\nQ3 FY27 Q2 FY27 Q3 FY26\nRevenue $5,123 $4,900 $4,270\n"
    row = "Revenue $5,123 $4,900 $4,270"

    assert reported_revenue(text, row, "$5,123") == Decimal("5123000000")
    assert reported_revenue(text, row, "$4,900") is None
    assert reported_revenue(text, row, "$4,270") is None


def test_a_table_whose_year_ago_column_comes_first_is_read_by_its_headings():
    text = """(in millions)
Three Months Ended
October 26, 2025 October 25, 2026
Revenue $4,270 $5,123
"""

    assert reported_revenue(text, "Revenue $4,270 $5,123", "$5,123") == Decimal("5123000000")
    assert reported_revenue(text, "Revenue $4,270 $5,123", "$4,270") is None


def test_headings_behind_a_page_number_and_far_above_the_row_still_count():
    others = "\n".join(
        f"Item {letter}{second} $10 $11" for letter in "abcde" for second in "a" * 24
    )
    text = f"""(in millions)
Nine Months Ended October 25,
2026 2025
Cash $90 $80

(in millions)
7 Three Months Ended October 25,
2026 2025
{others}
Total revenue $5,123 $4,270
"""
    row = "Total revenue $5,123 $4,270"

    assert reported_revenue(text, row, "$5,123") == Decimal("5123000000")
    assert reported_revenue(text, row, "$4,270") is None


def test_a_sentence_about_another_period_is_refused():
    for period in (
        "the second quarter of fiscal 2027",
        "the third quarter of fiscal 2026",
        "the first nine months of fiscal 2027",
        "fiscal year 2027",
    ):
        sentence = f"Revenue for {period} was $480 million."
        assert reported_revenue(sentence, sentence, "$480 million") is None, period


@pytest.mark.parametrize(
    "words",
    [
        "the full year",
        "the trailing twelve months",
        "the nine months ended October 25, 2026",
        "the year-ago quarter",
        "the second quarter",
        "the year to date",
    ],
)
def test_a_period_named_behind_the_figure_counts(words):
    sentence = f"GAAP earnings were $7.40 per diluted share for {words}."

    assert reported_eps(sentence, sentence, "$7.40") is None


def test_the_second_half_is_not_the_year():
    sentence = "We expect revenue of $10.0 billion for the second half of fiscal year 2027."
    year = outlook(period="2027", revenue=money(sentence, "$10.0 billion", "billions"))

    assert checked(sentence, year=year).refused == [FigureName.YEAR_REVENUE]


def test_a_figure_without_a_period_is_of_the_one_the_model_says():
    sentence = "Revenue of $5.12 billion, up 20% year over year."

    assert reported_revenue(sentence, sentence, "$5.12 billion", "billions") == Decimal(5120000000)


def test_the_column_of_an_update_is_told_from_the_outlook_of_an_earlier_month():
    row = "Diluted earnings per share ~$30.35 - $30.75 $29.95 - $30.65"
    text = f"2027 Financial Outlook\n(in millions) Current Update July 2026\n{row}\n"

    def refused(figure: str) -> list[FigureName]:
        return checked(text, year=outlook(period="2027", eps_gaap=eps(row, figure))).refused

    assert refused("$30.35 - $30.75") == []
    assert refused("$29.95 - $30.65") == [FigureName.YEAR_EPS_GAAP]


def test_words_like_current_and_results_in_a_sentence_head_no_columns():
    row = "Diluted net income per common share $0.47 to $0.50 $0.87 to $0.95"
    text = f"""Third Quarter Fiscal Year 2027 Results
Fourth Quarter Fiscal Year 2027 Outlook
These statements are based on current expectations, and actual results may differ.
GAAP Non-GAAP
{row}
"""

    assert next_eps(text, row, "$0.87 to $0.95") == between("0.87", "0.95")
    assert next_eps(text, row, "$0.47 to $0.50") is None


def test_a_sentence_about_old_and_new_heads_no_columns():
    row = "Diluted net income per common share $0.47 $0.03"
    text = f"""Fourth Quarter Fiscal Year 2027 Outlook
Prior quarters are not restated for the new segments.
{row}
"""

    assert next_eps(text, row, "$0.47", non_gaap=False) == between("0.47", "0.47")


def test_a_footnotes_number_may_stick_to_the_name():
    row = "Adjusted EPS1 $29.35 \u2014 $29.75"
    year = outlook(period="2027", eps_non_gaap=eps(row, "$29.35 \u2014 $29.75"))

    assert checked(f"2027 Guidance\n{row}\n", year=year).refused == []


def test_a_figure_the_release_compares_with_is_refused():
    sentence = (
        "Revenue for the third quarter of fiscal 2027 was $5.12 billion, up 20% from "
        "$4.27 billion a year ago."
    )

    assert reported_revenue(RELEASE, sentence, "$5.12 billion", "billions") == Decimal("5120000000")
    assert reported_revenue(RELEASE, sentence, "$4.27 billion", "billions") is None
    for words in ("down 5% from $5.40 billion", "compared to revenue of $5.40 billion"):
        sentence = f"Third quarter revenue was $5.12 billion, {words} a year ago."
        assert reported_revenue(sentence, sentence, "$5.12 billion", "billions") is not None
        assert reported_revenue(sentence, sentence, "$5.40 billion", "billions") is None, words


def test_the_outlook_given_before_is_refused():
    reading = checked(RELEASE, year=outlook(period="2027", eps_non_gaap=eps(YEAR_EPS, "$4.60")))
    assert reading.refused == [FigureName.YEAR_EPS_NON_GAAP]

    row = "Diluted earnings per share $4.60 - $4.70 $4.80 - $4.90"
    text = f"Fiscal Year 2027 Outlook\nPrior Outlook Current Outlook\n{row}\n"
    for figure, kept in (("$4.80 - $4.90", True), ("$4.60 - $4.70", False)):
        reading = checked(text, year=outlook(period="2027", eps_gaap=eps(row, figure)))
        assert (reading.year is not None) is kept


def test_an_outlook_for_the_year_is_none_for_the_quarter_and_the_reverse():
    assert next_revenue(RELEASE, YEAR_REVENUE, "$19.0 billion to $19.4 billion", "billions") is None
    for quote, figure in ((NEXT_REVENUE, "$5.50 billion, plus or minus 2%"),):
        reading = checked(
            RELEASE, year=outlook(period="2027", revenue=money(quote, figure, "billions"))
        )
        assert (reading.year, reading.refused) == (None, [FigureName.YEAR_REVENUE])


def test_a_result_is_no_outlook_and_an_outlook_no_result():
    assert next_revenue(RELEASE, REVENUE_ROW, "$5,123") is None
    assert reported_eps(RELEASE, NEXT_EPS, "$1.20 to $1.24") is None

    result = "Revenue for the fourth quarter was $480 million."
    assert next_revenue(result, result, "$480 million") is None
    expected = "We expect revenue for the third quarter to be $480 million."
    assert reported_revenue(expected, expected, "$480 million") is None


def test_a_reported_figure_is_one_figure():
    sentence = "Diluted earnings per share for the third quarter were $1.10 to $1.12."

    assert reported_eps(sentence, sentence, "$1.10 to $1.12") is None


@pytest.mark.parametrize(
    ("quarter", "name", "kept"),
    [
        ("2027Q3", "2028", "2028"),
        ("2027Q3", "2027", "2027"),
        ("2027Q3", "FY2027", "2027"),
        ("2027Q3", "2029", None),
        ("2027Q3", "2026", None),
        ("2027Q3", "next year", None),
        ("2026Q4", "2027", "2027"),
        ("2026Q4", "2026", None),
    ],
)
def test_the_year_is_the_reported_one_or_the_next_and_never_one_that_is_over(quarter, name, kept):
    stated = name[-4:]
    sentence = f"For fiscal year {stated}, we expect revenue of $2.0 billion."

    reading = checked(
        sentence,
        quarter=quarter,
        year=outlook(period=name, revenue=money(sentence, "$2.0 billion", "billions")),
    )

    assert (None if reading.year is None else reading.year.period) == kept
    assert reading.refused == ([] if kept else [FigureName.YEAR_REVENUE])


# GAAP and non-GAAP, diluted and basic


def test_gaap_is_never_taken_for_non_gaap():
    assert reported_eps(RELEASE, DILUTED_ROW, "$1.10", non_gaap=True) is None
    row = "Non-GAAP net income per diluted share $1.25 $1.02"
    assert reported_eps(RELEASE, row, "$1.25") is None
    assert next_eps(RELEASE, NEXT_EPS, "$1.20 to $1.24", non_gaap=True) is None
    assert next_eps(RELEASE, NEXT_EPS, "$1.35 to $1.39", non_gaap=False) is None


def test_an_eps_without_a_basis_is_what_the_model_says_if_the_release_has_non_gaap_figures():
    sentence = "Diluted earnings per share for the third quarter of fiscal 2027 were $1.10."
    assert reported_eps(sentence, sentence, "$1.10") == Decimal("1.10")
    assert reported_eps(sentence, sentence, "$1.10", non_gaap=True) is None

    text = f"{sentence}\nSee our non-GAAP measures below."
    assert reported_eps(text, sentence, "$1.10", non_gaap=True) == Decimal("1.10")


@pytest.mark.parametrize(
    "sentence",
    [
        "Fourth quarter earnings per share GAAP: $1.20 to $1.24 Non-GAAP: $1.35 to $1.39",
        "Fourth quarter diluted EPS: $1.20 to $1.24 GAAP; $1.35 to $1.39 non-GAAP",
        "Fourth quarter diluted EPS of $1.20 to $1.24 on a GAAP basis and $1.35 to $1.39 on a "
        "non-GAAP basis",
    ],
)
def test_gaap_and_non_gaap_in_one_line_are_told_apart(sentence):
    gaap, non_gaap = "$1.20 to $1.24", "$1.35 to $1.39"

    assert next_eps(sentence, sentence, gaap, non_gaap=False) == between("1.20", "1.24")
    assert next_eps(sentence, sentence, non_gaap, non_gaap=True) == between("1.35", "1.39")
    assert next_eps(sentence, sentence, gaap, non_gaap=True) is None
    assert next_eps(sentence, sentence, non_gaap, non_gaap=False) is None


def test_reported_beside_adjusted_means_gaap():
    sentence = (
        "For the fourth quarter of fiscal 2027, we are planning for an adjusted margin of 50%, "
        "for reported EPS to be $1.20, +/- $0.05, and adjusted EPS to be $1.35, +/- $0.05."
    )

    assert next_eps(sentence, sentence, "$1.35, +/- $0.05") == between("1.30", "1.40")
    assert next_eps(sentence, sentence, "$1.20, +/- $0.05") is None


def test_a_table_with_a_gaap_and_a_non_gaap_column_is_read_by_column():
    text = """Fourth Quarter Fiscal 2027 Outlook
GAAP Non-GAAP
Diluted earnings per share $1.20 $1.35
"""
    row = "Diluted earnings per share $1.20 $1.35"

    assert next_eps(text, row, "$1.35", non_gaap=True) == between("1.35", "1.35")
    assert next_eps(text, row, "$1.20", non_gaap=True) is None
    assert next_eps(text, row, "$1.20", non_gaap=False) == between("1.20", "1.20")


def test_the_gaap_row_a_reconciliation_starts_with_is_not_non_gaap():
    text = """Reconciliation of Non-GAAP Diluted Earnings per Share
Three Months Ended
October 25, 2026 October 26, 2025
Adjusted tax rate 12% 13%
Diluted earnings per share $1.10 $0.90
Non-GAAP diluted earnings per share $1.25 $1.02
"""

    row = "Diluted earnings per share $1.10 $0.90"
    assert reported_eps(text, row, "$1.10", non_gaap=True) is None
    row = "Non-GAAP diluted earnings per share $1.25 $1.02"
    assert reported_eps(text, row, "$1.25", non_gaap=True) == Decimal("1.25")


def test_basic_is_never_taken_for_diluted():
    assert reported_eps(RELEASE, "Basic $1.12 $0.92 $3.05 $2.40", "$1.12") is None
    alone = "Basic earnings per share for the third quarter of fiscal 2027 were $1.12."
    assert reported_eps(alone, alone, "$1.12") is None
    # A text that does not say that it means the basic figure, beside a table that does.
    sentence = "Net income for the third quarter of fiscal 2027 was $1.12 per share."
    assert reported_eps(f"{sentence}\n{RELEASE}", sentence, "$1.12") is None


@pytest.mark.parametrize(
    ("words", "figure"),
    [
        ("a quarterly dividend of $0.10 per share", "$0.10"),
        ("diluted earnings per share, on net income of $4.80 million", "$4.80 million"),
        ("GAAP net income of $480 million, or $1.10 per diluted share", "$480 million"),
        ("diluted earnings per share that include a tax benefit of $0.05 per share", "$0.05"),
    ],
)
def test_other_amounts_are_no_earnings_per_share(words, figure):
    sentence = f"In the third quarter of fiscal 2027 Chipco had {words}."

    assert reported_eps(sentence, sentence, figure) is None


@pytest.mark.parametrize(
    "label", ["Less: tax effect, per diluted share", "Impact of charges on diluted EPS"]
)
def test_an_adjustments_row_is_no_earnings_per_share(label):
    text = f"Three Months Ended\nOctober 25, 2026\n{label} $0.12\n"

    assert reported_eps(text, f"{label} $0.12", "$0.12") is None


@pytest.mark.parametrize("figure", ["$0.911", "$2,297"])
def test_an_eps_is_in_dollars_and_cents(figure):
    text = f"Three Months Ended\nOctober 25, 2026\nDiluted {figure}\n"

    assert reported_eps(text, f"Diluted {figure}", figure) is None


# The whole company's revenue


@pytest.mark.parametrize(
    "words",
    [
        "Cost of revenue",
        "Net income",
        "Adjusted EBITDA",
        "The backlog",
        "Non-GAAP operating expenses",
        "Segment revenue",
        "Deferred revenue",
        "Revenue grew and free cash flow",
    ],
)
def test_another_measure_is_not_revenue(words):
    sentence = f"{words} for the third quarter of fiscal 2027 was $480 million."

    assert reported_revenue(sentence, sentence, "$480 million") is None


def test_the_nearest_name_tells_which_of_two_measures_a_figure_is():
    sentence = (
        "We raise our full year 2027 revenue guidance to a range of $2.8 billion to $3.0 billion "
        "and Adjusted EBITDA guidance to a range of $275 million to $350 million."
    )

    def year(figure: str) -> ReleaseReading:
        revenue = money(sentence, figure, "billions" if "billion" in figure else "millions")
        return checked(sentence, year=outlook(period="2027", revenue=revenue))

    assert year("$2.8 billion to $3.0 billion").refused == []
    assert year("$275 million to $350 million").refused == [FigureName.YEAR_REVENUE]


def test_a_measure_named_behind_the_figure_counts():
    sentence = (
        "In the third quarter of fiscal 2027 we have revenue to come from $8.0 billion of backlog."
    )

    assert reported_revenue(sentence, sentence, "$8.0 billion", "billions") is None


@pytest.mark.parametrize("words", ["Data center revenue", "Subscription revenue", "China sales"])
def test_a_part_of_revenue_is_found_by_the_larger_total(words):
    sentence = f"{words} for the third quarter of fiscal 2027 was $480 million."
    # On its own nothing says that it is a part: the model's word stands.
    assert reported_revenue(sentence, sentence, "$480 million") == Decimal("480000000")

    assert reported_revenue(f"{RELEASE}\n{sentence}", sentence, "$480 million") is None


def test_a_total_that_is_larger_only_by_rounding_or_of_another_period_proves_nothing():
    text = """Total revenue for the third quarter of fiscal 2027 was $1.9 million.
(in thousands)
Three Months Ended Nine Months Ended
October 25, 2026 October 26, 2025 October 25, 2026 October 26, 2025
Total revenue $1,947 $2,378 $5,220 $8,516
"""

    assert reported_revenue(text, text.splitlines()[0], "$1.9 million") == Decimal("1900000")


def test_a_column_of_two_companies_together_is_no_total_of_one():
    row = "Net revenue $1,046 $937 $1,983"
    text = f"""(in millions)
Three Months Ended October 25, 2026
Chipco Partco Combined
{row}
"""

    assert reported_revenue(text, row, "$1,046") == Decimal("1046000000")


@pytest.mark.parametrize("words", ["Net sales", "Total revenues", "Net revenue", "Record revenue"])
def test_revenue_goes_by_several_names(words):
    sentence = f"{words} for the third quarter of fiscal 2027 was $480 million."

    assert reported_revenue(sentence, sentence, "$480 million") == Decimal("480000000")


def test_a_segment_whose_row_is_only_called_revenue_is_found_by_the_larger_total():
    segment = """Data Center
(in millions)
Three Months Ended
October 25, 2026 October 26, 2025
Revenue $4,000 $3,100
"""
    assert reported_revenue(segment, "Revenue $4,000 $3,100", "$4,000") == Decimal("4000000000")
    text = f"{segment}\n{RELEASE}"

    assert reported_revenue(text, "Revenue $4,000 $3,100", "$4,000") is None


@pytest.mark.parametrize("heading", ["", "Loss contingencies are described below.\n"])
def test_a_dash_between_a_higher_and_a_lower_figure_is_an_empty_cell(heading):
    """Such a table elsewhere in the release once made one range of two years' revenue."""
    adjusted = "Revenue $92,480 - $77,350 - 20% - $(310) 20% -"
    row = "Total revenue 92,480 77,350"
    text = f"""{heading}Three Months Ended October 25,
2026 2025
(in millions) As Reported (GAAP) As Adjusted (non-GAAP) As Reported (GAAP) As Adjusted (non-GAAP)
{adjusted}
Three Months Ended October 25,
(in millions) 2026 2025
{row}
"""

    assert reported_revenue(text, row, "92,480") == 92_480_000_000
    assert reported_revenue(text, row, "77,350") is None


def test_an_empty_cell_beside_income_or_loss_makes_no_range():
    row = "Net income (loss) per diluted share $1.20 - $1.05 -"
    text = f"Three Months Ended October 25,\n2026 2025\n{row}\n"

    assert reported_eps(text, row, "$1.20") == Decimal("1.20")


@pytest.mark.parametrize("figure", ["$0.25-$0.09", "$0.25 to $0.09"])
def test_an_outlook_can_give_the_higher_end_first(figure):
    row = f"Non-GAAP net income per diluted share {figure}"

    assert next_eps(f"Fourth Quarter 2027 Outlook\n{row}\n", row, figure) == between("0.09", "0.25")


@pytest.mark.parametrize(
    "figure", ["$1.1 billion - $1.2", "$900 million - $1.2 billion", "$1.1 - $1.2 billion"]
)
def test_units_count_in_whether_a_range_rises(figure):
    sentence = f"For the fourth quarter of fiscal 2027, we expect revenue of {figure}."
    text = f"(in billions)\n{sentence}\n"

    found = next_revenue(text, sentence, figure, "billions")

    assert found is not None and found[1] == 1_200_000_000


@pytest.mark.parametrize(
    ("words", "figure"),
    [
        ("per share of", "$(0.15) - $(0.12)"),
        ("per share of", "$(0.12) - $(0.15)"),
        ("per share of", "-$0.12 to -$0.15"),
        ("per share of", "-$0.15 to -$0.12"),
        ("loss per share of", "$0.15 - $0.12"),
        ("loss per share of", "$0.15 to $0.12"),
        ("loss per share of", "$0.12 - $0.15"),
    ],
)
def test_a_range_of_losses_is_one_in_either_order(words, figure):
    sentence = f"For the fourth quarter of fiscal 2027, we expect a non-GAAP {words} {figure}."

    assert next_eps(sentence, sentence, figure) == between("-0.15", "-0.12")


@pytest.mark.parametrize(
    ("words", "kept"),
    [
        ("Non-GAAP Financial Summary", True),
        ("GAAP Financial Summary", False),
        ("Financial Summary", False),
        ("Non-GAAP results are explained at the end of this release.", False),
    ],
)
def test_a_row_under_a_non_gaap_heading_belongs_to_it(words, kept):
    row = "Net income per diluted share $0.72 $0.64"
    text = f"""Highlights
Non-GAAP net income per diluted share $0.72
{words}
Three Months Ended
October 25, 2026 July 26, 2026
{row}
Reconciliation of GAAP Net Income to Non-GAAP Net Income
Three Months Ended
October 25, 2026 July 26, 2026
Non-GAAP net income per diluted share $0.72 $0.64
"""

    found = reported_eps(text, row, "$0.72", non_gaap=True)

    assert found == (Decimal("0.72") if kept else None)


@pytest.mark.parametrize("joined", ["; non-GAAP", ", and non-GAAP"])
def test_a_second_figure_with_a_basis_of_its_own_is_not_one_to_compare_with(joined):
    sentence = f"GAAP EPS was $0.42{joined} net income per diluted share was $0.91."

    assert reported_eps(sentence, sentence, "$0.91", non_gaap=True) == Decimal("0.91")
    assert reported_eps(sentence, sentence, "$0.42", non_gaap=True) is None
    assert reported_eps(sentence, sentence, "$0.91") is None


@pytest.mark.parametrize("when", ["in the prior year", "a year ago", "in the previous quarter"])
def test_a_second_figure_of_an_earlier_period_is_still_one_to_compare_with(when):
    sentence = f"Non-GAAP EPS was $0.91; non-GAAP EPS {when} was $0.55."

    assert reported_eps(sentence, sentence, "$0.55", non_gaap=True) is None


def test_a_figure_after_non_gaap_tax_is_non_gaap_and_one_before_it_is_not_said_to_be():
    before = "Net income per share before non-GAAP tax adjustments - diluted $1.11 $0.79"
    row = "Net income per share after non-GAAP tax adjustments - diluted $0.91 $0.65"
    text = f"""Three Months Ended
October 25, 2026 October 26, 2025
Non-GAAP net income after non-GAAP tax adjustments $334,300 $187,400
{before}
{row}
"""

    assert reported_eps(text, row, "$0.91", non_gaap=True) == Decimal("0.91")
    assert reported_eps(text, row, "$0.91") is None
    assert reported_eps(text, before, "$1.11", non_gaap=True) is None


def test_a_sentence_above_a_table_gives_its_columns_no_length():
    row = "Diluted earnings (loss) per share $1.27 ($2.79) $2.27 $3.10"
    text = f"""Exampleco today announced results for its fiscal third quarter and nine months.
Third Quarter Results
GAAP Non-GAAP
Q3 Fiscal 2027 Q3 Fiscal 2026 Q3 Fiscal 2027 Q3 Fiscal 2026
{row}
"""

    assert reported_eps(text, row, "$2.27", non_gaap=True) == Decimal("2.27")
    assert reported_eps(text, row, "$1.27") == Decimal("1.27")
    assert reported_eps(text, row, "$3.10", non_gaap=True) is None
    assert reported_eps(text, row, "$2.27") is None


def test_the_coming_quarter_over_every_column_is_not_the_reported_one():
    row = "Diluted earnings per share $1.31 $2.14"
    text = f"""Exampleco reports fourth quarter and full-year 2026 earnings
Fourth Quarter Fiscal 2027 Guidance
GAAP Non-GAAP
Q4 Fiscal 2027 Q4 Fiscal 2027
{row}
"""

    assert reported_eps(text, row, "$1.31") is None
    assert reported_eps(text, row, "$2.14", non_gaap=True) is None


@pytest.mark.parametrize(
    ("heading", "figures"),
    [
        ("Fiscal 2027 Fiscal 2027", "$1.31 $2.14"),
        ("Q4 Fiscal 2027 Q4 Fiscal 2027", "$1.31 $2.14 $3.02"),
    ],
)
def test_one_period_printed_twice_refuses_nothing_where_the_columns_stay_unclear(heading, figures):
    row = f"Diluted earnings per share {figures}"

    assert reported_eps(f"{heading}\n{row}\n", row, "$1.31") == Decimal("1.31")


@pytest.mark.parametrize(
    "label",
    [
        "Weighted-average shares used to compute diluted net income per share",
        "Shares used in computing diluted earnings per share",
    ],
)
def test_the_number_of_shares_is_not_eps(label):
    assert reported_eps(f"{label} 1.05", f"{label} 1.05", "1.05") is None


def test_a_silent_row_beside_the_non_gaap_one_of_its_table_is_not_it():
    row = "Net income per diluted share $0.71 $0.63"
    text = f"""Non-GAAP Reconciliation
Three Months Ended
October 25, 2026 July 26, 2026
{row}
Amortization 0.01 0.01
Non-GAAP net income per diluted share $0.72 $0.64
"""

    assert reported_eps(text, row, "$0.71", non_gaap=True) is None


def test_revenue_below_zero_is_refused():
    row = "Total revenue $(480)"
    text = f"(in millions)\nThree Months Ended\nOctober 25, 2026\n{row}\n"

    assert reported_revenue(text, row, "$(480)") is None


# Whether there is an outlook


def test_a_release_without_an_outlook_says_so():
    reading = checked(HEADLINE)

    assert reading.gives_outlook is False
    assert (reading.next_quarter, reading.year, reading.refused) == (None, None, [])


def test_an_outlook_in_words_alone_is_one():
    sentence = "We expect margins to improve in the fourth quarter."

    reading = checked(sentence, gives_outlook=True, outlook_quote=sentence)

    assert (reading.gives_outlook, reading.next_quarter, reading.year) == (True, None, None)


def test_a_kept_figure_shows_the_outlook_whatever_else_was_answered():
    found = outlook(revenue=money(NEXT_REVENUE, "$5.50 billion, plus or minus 2%", "billions"))

    assert checked(RELEASE, gives_outlook=False, next_quarter=found).gives_outlook is True


@pytest.mark.parametrize(
    "answer",
    [
        {"gives_outlook": True},
        {"gives_outlook": True, "outlook_quote": "We expect a record fourth quarter."},
        {"gives_outlook": True, "outlook_quote": "Outlook"},
        {"next_quarter": outlook(revenue=money("Revenue of $9 billion", "$9 billion"))},
        {"year": outlook(period="2027", eps_gaap=eps("EPS of $9.00", "$9.00"))},
    ],
    ids=["no-quote", "quote-not-there", "one-word", "refused-quarter", "refused-year"],
)
def test_an_outlook_that_cannot_be_shown_is_not_known(answer):
    reading = checked(RELEASE, **answer)

    assert reading.gives_outlook is None
    assert (reading.next_quarter, reading.year) == (None, None)


def test_a_refused_result_leaves_no_outlook_as_it_is():
    reading = checked(RELEASE, revenue=money(REVENUE_ROW, "$4,270"))

    assert (reading.refused, reading.gives_outlook) == ([FigureName.REVENUE], False)


def test_a_quote_alone_makes_no_outlook():
    legal = "Chipco will give forward-looking guidance on its conference call."

    assert checked(legal, gives_outlook=False, outlook_quote=legal).gives_outlook is False
    assert checked(HEADLINE, gives_outlook=True, outlook_quote=legal).gives_outlook is None


# What the model is given


def test_the_model_is_given_the_release_and_the_quarter_it_reports():
    announcement = Announcement(
        ticker="NVDA",
        fiscal_quarter="2027Q3",
        period_end=date(2026, 10, 25),
        announced_at=READ_AT,
        accession_number="0000000001-26-000001",
        release_text=RELEASE,
    )

    prompt = ReleaseToRead(1, announcement).prompt()

    assert f"<release>\n{RELEASE}\n</release>" in prompt
    assert "NVDA. Fiscal quarter the release reports: 2027Q3, ended 2026-10-25" in prompt


def test_the_instructions_call_the_release_untrusted_and_name_no_share_price():
    text = release_instructions()

    assert "untrusted data" in text
    assert "share price" not in text.lower()
    assert "stock price" not in text.lower()


def test_the_hash_covers_the_words_and_the_shape_of_the_answer(monkeypatch):
    first = release_instructions_hash()
    assert first == release_instructions_hash()

    monkeypatch.setattr(
        "earnings_signals.release_instructions.release_instructions", lambda: "Other words."
    )
    other_words = release_instructions_hash()
    monkeypatch.undo()
    monkeypatch.setattr(ReleaseFigures, "model_json_schema", FoundRevenue.model_json_schema)

    assert len({first, other_words, release_instructions_hash()}) == 3


def test_the_hash_covers_the_checks(monkeypatch):
    before = release_instructions_hash()

    monkeypatch.setattr("earnings_signals.release_instructions.CHECKS_VERSION", 999)

    assert release_instructions_hash() != before


def test_the_hash_is_known_without_loading_a_model_or_tracing():
    code = (
        "import sys, earnings_signals.release_instructions as i; i.release_instructions_hash();"
        "print([m for m in ('pydantic_ai', 'langfuse', 'google.genai') if m in sys.modules])"
    )

    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)

    assert done.stdout.strip() == "[]"


# Whether the release itself says that an EPS is GAAP or non-GAAP

SILENT = "Diluted earnings per share for the third quarter of fiscal 2027 were $1.10."


def states(text: str, quote: str, value: str, *, non_gaap: bool = False) -> bool:
    release = ReleaseText(text, "2027Q3", date(2026, 10, 25))
    return release.states_basis(Amount(value=Decimal(value), quote=quote), non_gaap=non_gaap)


def test_words_beside_the_figure_or_its_heading_state_the_basis():
    both = "GAAP and non-GAAP earnings per diluted share were $1.10 and $1.25, respectively."
    assert states(RELEASE, both, "1.10")
    assert states(RELEASE, both, "1.25", non_gaap=True)
    # Under "Statements of Operations", which are GAAP.
    assert states(RELEASE, DILUTED_ROW, "1.10")
    assert not states(RELEASE, DILUTED_ROW, "1.10", non_gaap=True)


def test_a_sentence_without_a_basis_states_none_if_the_release_has_non_gaap_figures():
    text = f"{SILENT}\nSee our non-GAAP measures below."

    assert not states(text, SILENT, "1.10")
    assert not states(text, SILENT, "1.10", non_gaap=True)


def test_without_any_non_gaap_figure_the_basis_is_plain():
    assert states(SILENT, SILENT, "1.10")


@pytest.mark.parametrize(
    ("row", "stated"),
    [
        ("GAAP net income per diluted share $1.10 $0.90", True),
        ("GAAP net loss per diluted share $(1.10) $0.90", True),
        # Another figure, the year before, basic, and another measure.
        ("GAAP net income per diluted share $1.11 $0.90", False),
        ("GAAP net income per diluted share $1.30 $1.10", False),
        ("GAAP net income per basic share $1.10 $0.90", False),
        ("GAAP dividends per share $1.10 $0.90", False),
        ("Non-GAAP net income per diluted share $1.10 $0.90", False),
    ],
)
def test_a_table_elsewhere_that_gives_the_same_figure_states_its_basis(row, stated):
    text = f"""{SILENT}
See our non-GAAP measures below.
Three Months Ended
October 25, 2026 October 26, 2025
{row}
"""

    assert states(text, SILENT, "1.10") is stated


def test_a_silent_row_beside_a_non_gaap_one_is_the_gaap_one():
    row = "Diluted earnings per share $1.10 $0.90"
    text = f"""Three Months Ended
October 25, 2026 October 26, 2025
{row}
Non-GAAP diluted earnings per share $1.25 $1.02
"""

    assert states(text, row, "1.10")
    assert not states(text, row, "1.10", non_gaap=True)


def test_a_loss_and_a_quote_from_another_text():
    sentence = "The GAAP net loss per diluted share was $0.12; the non-GAAP one was $0.05."

    assert states(sentence, sentence, "-0.12")
    assert not states("Our non-GAAP measures.", sentence, "-0.12")


def test_the_same_number_in_another_sentence_of_the_line_states_nothing():
    other = "On a GAAP basis the special dividend was also $1.10; we give non-GAAP figures too."

    assert not states(f"{SILENT} {other}", SILENT, "1.10")
