"""Write the synthetic Share Prices stock-eval ingests in place of Tiingo's (ADR 0006).

Run from the repository root: uv run python scripts/make_synthetic_prices.py
Every price is made up by the formula below, never copied from Tiingo, whose licence forbids
sharing real prices. Each file is shaped like Tiingo's end-of-day answer for one Company, so
stock-eval ingests it through stock-ingest-prices. Update the golden dataset's expected prices
in the same PR.
"""

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

SYNTHETIC_PRICES = Path("evals/synthetic_prices")
FIRST_DAY = date(2026, 1, 2)
LAST_DAY = date(2026, 7, 6)
# Weekdays without trading in this period (NYSE holidays), so the history has real gaps.
HOLIDAYS = {
    date(2026, 1, 19),
    date(2026, 2, 16),
    date(2026, 4, 3),
    date(2026, 5, 25),
    date(2026, 6, 19),
    date(2026, 7, 3),
}
# A made-up dividend: Adjusted Closes before its ex-date are restated down by this factor,
# so a Price Change across it differs from the change in Share Price.
EX_DIVIDEND_DAY = date(2026, 5, 8)
DIVIDEND_FACTOR = Decimal("0.99")
# Starting price and daily step per Company, in US dollars.
COMPANIES = {
    "AAPL": (Decimal("190.00"), Decimal("0.125")),
    "NVDA": (Decimal("120.00"), Decimal("0.25")),
}


def trading_days() -> list[date]:
    days, day = [], FIRST_DAY
    while day <= LAST_DAY:
        if day.weekday() < 5 and day not in HOLIDAYS:
            days.append(day)
        day += timedelta(days=1)
    return days


def history(start: Decimal, step: Decimal) -> list[dict]:
    rows = []
    for n, day in enumerate(trading_days()):
        close = start + step * n
        adjusted = close * DIVIDEND_FACTOR if day < EX_DIVIDEND_DAY else close
        rows.append(
            {
                "date": f"{day}T00:00:00.000Z",
                "close": float(close),
                "adjClose": float(adjusted.quantize(Decimal("0.0001"))),
                "divCash": 0.5 if day == EX_DIVIDEND_DAY else 0.0,
                "splitFactor": 1.0,
            }
        )
    return rows


def main() -> None:
    SYNTHETIC_PRICES.mkdir(parents=True, exist_ok=True)
    for ticker, (start, step) in COMPANIES.items():
        rows = history(start, step)
        (SYNTHETIC_PRICES / f"{ticker}.json").write_text(json.dumps(rows, indent=1) + "\n")
        print(f"{ticker}: {len(rows)} synthetic Trading Days")


if __name__ == "__main__":
    main()
