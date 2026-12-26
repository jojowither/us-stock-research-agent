"""Invented releases that copy the shapes real ones failed with, one or more for each check, and
the outcomes stored of them. Every Company and number is made up.

    uv run python tests/release_cases.py   # stores the outcomes again
"""

import json
import sys
from collections.abc import Mapping
from pathlib import Path

from test_release_reader import (
    DILUTED_ROW,
    NEXT_EPS,
    NEXT_REVENUE,
    RELEASE,
    REVENUE_ROW,
    YEAR_EPS,
    YEAR_REVENUE,
    checked,
    eps,
    money,
    outlook,
)

from earnings_signals.release_instructions import CHECKS_VERSION
from earnings_signals.release_replay import outcomes

STORED = Path(__file__).with_name("release_outcomes.json")
OUTLOOK = "Fourth Quarter of Fiscal 2027 Outlook\n"
TABLE = "(in millions, except per share data)\nThree Months Ended October 25, 2026\n"


def _revenue(sentence: str, figure: str, unit: str = "billions", text: str = "") -> tuple:
    return text or sentence, {"revenue": money(sentence, figure, unit)}


def _gaap(sentence: str, figure: str, text: str = "") -> tuple:
    return text or sentence, {"eps_gaap": eps(sentence, figure)}


def _non_gaap(sentence: str, figure: str, text: str = "") -> tuple:
    return text or sentence, {"eps_non_gaap": eps(sentence, figure)}


def _next_revenue(sentence: str, figure: str, unit: str = "billions", above: str = "") -> tuple:
    found = outlook(revenue=money(sentence, figure, unit))
    return f"{OUTLOOK}{above}{sentence}", {"next_quarter": found}


def _next_eps(sentence: str, figure: str) -> tuple:
    return f"{OUTLOOK}{sentence}", {"next_quarter": outlook(eps_non_gaap=eps(sentence, figure))}


# By name: the release's text, and what the model answered beside "nothing".
CASES: dict[str, tuple[str, dict]] = {
    "a whole release": (
        RELEASE,
        {
            "revenue": money(REVENUE_ROW, "$5,123"),
            "eps_gaap": eps(DILUTED_ROW, "$1.10"),
            "eps_non_gaap": eps(
                "GAAP and non-GAAP earnings per diluted share were $1.10 and $1.25, respectively.",
                "$1.25",
            ),
            "next_quarter": outlook(
                revenue=money(NEXT_REVENUE, "$5.50 billion, plus or minus 2%", "billions"),
                eps_gaap=eps(NEXT_EPS, "$1.20 to $1.24"),
                eps_non_gaap=eps(NEXT_EPS, "$1.35 to $1.39"),
            ),
            "year": outlook(
                revenue=money(YEAR_REVENUE, "$19.0 billion to $19.4 billion", "billions"),
                eps_non_gaap=eps(YEAR_EPS, "$4.80 to $4.90"),
            )
            | {"period": "2027"},
        },
    ),
    # A percentage beside an amount, and changes that look like ranges.
    "14 percent to an amount": _revenue("Revenue grew 14 percent to $4.4 billion.", "$4.4 billion"),
    "14 percent to an EPS": _gaap(
        "GAAP diluted earnings per share grew 14 percent to $1.10.", "$1.10"
    ),
    "basis points to an amount": _revenue(
        "Revenue grew 150 basis points to $4.4 billion.", "$4.4 billion"
    ),
    "14 percent to a range": _next_revenue(
        "Revenue is expected to grow 14 percent to $4.4 billion to $4.6 billion.",
        "$4.4 billion to $4.6 billion",
    ),
    "percent said once for a range": _next_revenue(
        "Total revenue growth 12 - 14%", "12 - 14%", "millions", "(in millions)\n"
    ),
    "a small range of percent as an EPS": _next_eps(
        "Growth of non-GAAP diluted EPS is expected to be 0.10 to 0.14 percent.", "0.10 to 0.14"
    ),
    "a change from one amount to another": _next_revenue(
        "Revenue is expected to grow from $3.9 billion to $4.4 billion.",
        "$3.9 billion to $4.4 billion",
    ),
    "an EPS that changes from one to another": _next_eps(
        "Non-GAAP diluted EPS is expected to grow from $0.96 to $1.10.", "$0.96 to $1.10"
    ),
    "a change by about": _next_revenue(
        "Revenue is expected to grow by about $0.3 billion to $0.4 billion.",
        "$0.3 billion to $0.4 billion",
    ),
    "a range said with from": _next_revenue(
        "Revenue is expected to be from $4.3 billion to $4.4 billion.",
        "$4.3 billion to $4.4 billion",
    ),
    "an end of a range with brackets": _next_revenue(
        "We expect revenue of $4.3 billion (up 12%) to $4.4 billion (up 14%).", "$4.3 billion"
    ),
    # What a figure is.
    "words that are not in the release": _revenue(
        "Revenue was $5 billion.", "$5 billion", text="No."
    ),
    "another figure than quoted": _revenue("Revenue was $5.1 billion.", "$5.2 billion"),
    "a limit": _next_revenue("Revenue is expected to exceed $4.4 billion.", "$4.4 billion"),
    "a part": _revenue("Revenue, including $0.3 billion of licenses, grew.", "$0.3 billion"),
    "a comparison": _revenue("Revenue was $5.1 billion, compared to $4.2 billion.", "$4.2 billion"),
    "a range as a result": _revenue(
        "Revenue was $5.1 billion to $5.2 billion.", "$5.1 billion to $5.2 billion"
    ),
    "cost of revenue": _revenue("Cost of revenue was $2.1 billion.", "$2.1 billion"),
    "a segment": _revenue(
        "Data center $4,000 $3,100 $11,000 $8,000", "$4,000", "millions", text=RELEASE
    ),
    "a part called revenue": _revenue(
        "Revenue from chips was $4.0 billion.",
        "$4.0 billion",
        text=f"{RELEASE}\nRevenue from chips was $4.0 billion.",
    ),
    "the unit read wrongly": _revenue(REVENUE_ROW, "$5,123", "thousands", text=RELEASE),
    "no unit at all": _revenue("Revenue was $5,123.", "$5,123", "millions"),
    "a loss in words": _gaap("GAAP diluted loss per share was $0.12.", "$0.12"),
    "a loss in brackets": _gaap("GAAP diluted EPS was $(0.12).", "(0.12)"),
    "an EPS that is not in cents": _gaap("GAAP diluted EPS was $1.105.", "$1.105"),
    "a dividend": _gaap("We pay a dividend per share of $0.25.", "$0.25"),
    "a basic EPS": _gaap("Basic $1.12 $0.92 $3.05 $2.40", "$1.12", text=RELEASE),
    # Which basis and period it is of.
    "GAAP given as non-GAAP": _non_gaap(
        "GAAP net income per diluted share $1.10 $0.90", "$1.10", text=RELEASE
    ),
    "non-GAAP given as GAAP": _gaap(
        "Non-GAAP net income per diluted share $1.25 $1.02", "$1.25", text=RELEASE
    ),
    "non-GAAP in a release without it": _non_gaap("Diluted EPS was $1.25.", "$1.25"),
    "a silent row beside the non-GAAP one": _non_gaap(
        "Net income per diluted share $1.10",
        "$1.10",
        text=f"{TABLE}Net income per diluted share $1.10\n"
        "Non-GAAP net income per diluted share $1.25",
    ),
    "the year before": _revenue(REVENUE_ROW, "$4,270", "millions", text=RELEASE),
    "nine months": _gaap(DILUTED_ROW, "$3.00", text=RELEASE),
    "the outlook before": (
        RELEASE,
        {"year": outlook(eps_non_gaap=eps(YEAR_EPS, "$4.60 to $4.70")) | {"period": "2027"}},
    ),
    "a year that no outlook is for": (
        RELEASE,
        {
            "year": outlook(revenue=money(YEAR_REVENUE, "$19.0 billion to $19.4 billion"))
            | {"period": "2030"}
        },
    ),
    "a result as an outlook": (
        "Revenue was $5.1 billion.",
        {"next_quarter": outlook(revenue=money("Revenue was $5.1 billion.", "$5.1 billion"))},
    ),
    "an outlook as a result": _revenue("We expect revenue of $5.5 billion.", "$5.5 billion"),
    # Whether there is an outlook.
    "an outlook in words": (
        "We expect demand to stay strong next year.",
        {"gives_outlook": True, "outlook_quote": "We expect demand to stay strong next year."},
    ),
    "an outlook that is not there": (
        "Demand was strong.",
        {"gives_outlook": True, "outlook_quote": "We expect demand to stay strong next year."},
    ),
}


def outcomes_now() -> dict[str, dict[str, str]]:
    return {name: outcomes(checked(text, **found)) for name, (text, found) in CASES.items()}


def problem(stored: Mapping, version: int, now: Mapping[str, Mapping[str, str]]) -> str | None:
    """What to do when the checks or the cases are not those the outcomes were stored of."""
    before = stored["outcomes"]
    changed = [name for name in before if name in now and now[name] != before[name]]
    if changed and version <= stored["checks_version"]:
        lines = "\n".join(f"  {name}: {before[name]} -> {now[name]}" for name in changed)
        return (
            f"The checks of a release give other outcomes than before:\n{lines}\n"
            "If you did not mean this, the change is a mistake: correct it.\n"
            "If you did, readings made before are outdated:\n"
            "  1. raise CHECKS_VERSION in src/earnings_signals/release_instructions.py by one;\n"
            "  2. run `uv run python tests/release_cases.py` and commit release_outcomes.json;\n"
            "  3. run `uv run signals-replay-releases` on the real releases;\n"
            "  4. say in the pull request that `signals-update` will read them again, for money."
        )
    if version != stored["checks_version"] or before != now:
        return (
            "tests/release_outcomes.json is not of these cases and this CHECKS_VERSION, and no "
            "stored outcome changed without raising it: run `uv run python "
            "tests/release_cases.py` and commit the file."
        )
    return None


def main() -> int:
    now = outcomes_now()
    if STORED.exists():
        found = problem(json.loads(STORED.read_text("utf-8")), CHECKS_VERSION, now)
        if found and "raise CHECKS_VERSION" in found:
            print(f"Nothing was stored.\n{found}", file=sys.stderr)
            return 1
    stored = {"checks_version": CHECKS_VERSION, "outcomes": now}
    STORED.write_text(json.dumps(stored, indent=2) + "\n", encoding="utf-8")
    print(f"Stored the outcomes of {len(now)} cases for version {CHECKS_VERSION}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
