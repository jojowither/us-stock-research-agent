"""The rule that chose the added Companies, on made-up candidates, and what it chose from the
SEC's fields stored in the repository."""

import importlib.util
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from earnings_signals.groups import (
    ADDED_COMPANIES,
    FIRST_VALIDATION_GROUP,
    Group,
    companies,
    counts_from,
    peer_group,
)

SCRIPT = Path(__file__).parents[1] / "scripts" / "choose_validation_group.py"
spec = importlib.util.spec_from_file_location("choose_validation_group", SCRIPT)
assert spec is not None and spec.loader is not None
choosing = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = choosing
spec.loader.exec_module(choosing)

CHIPS = FIRST_VALIDATION_GROUP["semiconductors"]


def candidate(ticker: str = "MADEUP", **fields: Any) -> dict[str, Any]:
    """A chip maker that passes with a public float of USD 600 million."""
    return {
        "cik": 1,
        "ticker": ticker,
        "name": f"{ticker} (made up)",
        "exchange": "Nasdaq",
        "other_tickers": [],
        "sic": "3674",
        "located_abroad": None,
        "annual_report": {"form": "10-K", "filed": "2026-02-20", "accession_number": "1-26-1"},
        "quarterly_report": {"form": "10-Q", "filed": "2026-11-05", "accession_number": "1-26-9"},
        "results_8k": "2026-11-04",
        "listed_since": None,
        "deal_forms": [],
        "public_float": {"value": 600_000_000, "as_of": "2025-06-30"},
        "public_float_before": {"value": 500_000_000, "as_of": "2024-06-30"},
        "shares_outstanding": {"value": 30_000_000, "as_of": "2026-02-13"},
        "shares_outstanding_before": {"value": 29_000_000, "as_of": "2025-02-14"},
    } | fields


def floating(value: float, as_of: str = "2025-06-30") -> dict[str, Any]:
    return {"public_float": {"value": value, "as_of": as_of}, "public_float_before": None}


def decided(of: dict[str, Any], read: Any = None) -> tuple[bool, str]:
    [row] = choosing.choose([of], read or {})
    return row.chosen, row.reason


def test_the_added_companies_are_what_the_rule_gives_from_the_stored_fields():
    rows = choosing.choose(json.loads(choosing.INPUT.read_text()), choosing.read_in_filings())

    chosen = {
        industry: tuple(
            row.ticker
            for row in rows
            if row.industry == industry
            and row.chosen
            and row.ticker not in FIRST_VALIDATION_GROUP[industry]
        )
        for industry in FIRST_VALIDATION_GROUP
    }
    assert chosen == ADDED_COMPANIES
    assert choosing.OUTPUT.read_text() == choosing.as_csv(rows)
    everyone = [ticker for group in Group for ticker in companies(group)]
    assert len(companies(Group.VALIDATION)) == 150
    assert len(set(everyone)) == len(everyone)


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        (floating(500_000_000), "place 1"),
        (floating(499_999_999), "public float under USD 0.5 billion"),
        ({"sic": "7372", **floating(1_000_000_000)}, "place 1"),
        ({"sic": "7372", **floating(999_999_999)}, "public float under USD 1 billion"),
        ({"sic": "3571"}, "SIC 3571"),
        ({"sic": "3559"}, "place 1"),
        ({"exchange": "OTC"}, "not listed on Nasdaq, NYSE or Cboe (OTC)"),
        ({"exchange": None}, "not listed on Nasdaq, NYSE or Cboe (no exchange)"),
        ({"ticker": "OKLO"}, "in the Watch Group"),
        ({"annual_report": None}, "files no 10-K (no annual report found)"),
        (
            {"annual_report": {"form": "20-F", "filed": "2026-02-20", "accession_number": "1"}},
            "files no 10-K (20-F)",
        ),
        (
            {"annual_report": {"form": "10-K", "filed": "2025-02-20", "accession_number": "1"}},
            "stopped filing: the newest 10-K is of 2025-02-20",
        ),
        ({"quarterly_report": None}, "stopped filing: the newest 10-Q is of -"),
        ({"results_8k": "2026-06-29"}, "place 1"),
        ({"results_8k": "2026-06-28"}, "no results release in an 8-K in two quarters"),
        ({"results_8k": None}, "no results release in an 8-K in two quarters (last: none)"),
    ],
)
def test_the_first_part_of_the_rule_a_company_fails_is_its_reason(fields, reason):
    chosen, why = decided(candidate(**fields))

    assert why.startswith(reason)
    assert chosen is why.startswith("place")


@pytest.mark.parametrize(
    ("fields", "doubt"),
    [
        ({"public_float": None}, "the SEC has none for the newest 10-K"),
        # 18 months before the choice, and a day more.
        (floating(600_000_000, "2025-06-29"), None),
        (floating(600_000_000, "2025-06-28"), "it is of 2025-06-28"),
        (floating(0), "it is 0"),
        # Less than a dollar a share, or more than 2,000.
        ({"shares_outstanding": {"value": 600_000_001, "as_of": ""}}, "600,000,000 for "),
        ({"shares_outstanding": {"value": 299_999, "as_of": ""}}, "600,000,000 for "),
        # More than five times as much a share as the year before.
        ({"public_float_before": {"value": 100_000_000, "as_of": ""}}, "5.8 times the one before"),
        ({"public_float_before": {"value": 120_000_000, "as_of": ""}}, None),
    ],
)
def test_a_doubtful_float_counts_only_as_read_in_the_filing(fields, doubt):
    of = candidate(**fields)
    chosen, why = decided(of)
    assert chosen is (doubt is None)
    if doubt is not None:
        assert why.startswith(f"public float not checked in the filing: {doubt}")

    subject = ("MADEUP", choosing.Subject.FLOAT)
    read = choosing.ReadInFiling("1-26-1", "the cover says so", 700_000_000, "2025-06-30")
    [row] = choosing.choose([of], {subject: read})
    assert (row.chosen, row.public_float) == (True, 700_000_000)
    assert "float checked in 1-26-1: the cover says so" in row.notes

    none = choosing.ReadInFiling("1-26-1", "listed later")
    assert decided(of, {subject: none}) == (False, "no public float to rank by: listed later")


@pytest.mark.parametrize(
    ("subject", "reason"),
    [
        ("SOLAR", "solar maker, by its 10-K (1-26-1): panels"),
        ("DELISTED", "no longer listed since 2026-12-28: panels (1-26-1)"),
    ],
)
def test_what_the_filings_say_leaves_a_company_out(subject, reason):
    read = choosing.ReadInFiling("1-26-1", "panels", as_of="2026-12-28")

    assert decided(candidate(), {("MADEUP", choosing.Subject[subject]): read}) == (False, reason)


def test_the_largest_come_first_and_software_fills_what_semiconductors_leave():
    chips = [candidate(f"C{n:03}", **floating(10**9 + n)) for n in range(51)]
    software = [candidate(f"S{n:03}", sic="7372", **floating(10**10 + n)) for n in range(101)]
    present = [
        candidate(ticker, **floating(1))
        for own in FIRST_VALIDATION_GROUP.values()
        for ticker in own
    ]

    rows = {row.ticker: row for row in choosing.choose([*chips, *software, *present], {})}

    # 25 stay in each industry, whatever their float; 50 chip makers are added, so 50 others.
    assert sum(row.chosen for row in rows.values()) == 150
    assert (rows["C050"].reason, rows["C001"].reason) == ("place 1", "place 50")
    assert (rows["C000"].chosen, rows["C000"].reason) == (False, "no room: place 51")
    assert (rows["S051"].chosen, rows["S050"].chosen) == (True, False)
    assert rows["NVDA"].chosen


@pytest.mark.parametrize(
    ("ticker", "announced_on", "size"),
    [
        ("NVDA", date(2026, 12, 31), 25),
        ("NVDA", date(2027, 1, 1), 56),
        ("MSFT", date(2026, 12, 31), 25),
        ("MSFT", date(2027, 1, 1), 94),
        ("OKLO", date(2026, 12, 31), 5),
        ("OKLO", date(2027, 1, 1), 5),
        # Shown only, never counted.
        ("MTSI", date(2026, 12, 31), 56),
        ("NOBODY", date(2027, 1, 1), 0),
    ],
)
def test_the_peers_go_by_the_day_of_the_announcement(ticker, announced_on, size):
    peers = peer_group(ticker, announced_on)

    assert len(peers) == size
    assert (ticker in peers) is (size > 0)


def test_an_added_companys_calls_count_from_2027_on():
    assert counts_from("NVDA") == counts_from("OKLO") == date(2026, 4, 1)
    assert counts_from("MTSI") == counts_from("SHOP") == date(2027, 1, 1)
