"""Refresh the trimmed SEC samples the tests serve instead of calling the SEC.

Run from the repository root: uv run python scripts/fetch_sec_samples.py AAPL
Needs SEC_USER_AGENT in .env. Keeps only what Ingestion reads, so the samples stay
small while every entry in them is real.
"""

import json
import sys
import time
from pathlib import Path

import httpx

from stock_agent.ingestion import COMPANY_FACTS_URL, COMPANY_TICKERS_URL, CONCEPTS, DEFAULT_TICKERS
from stock_agent.settings import IngestSettings

SAMPLES = Path("tests/samples")
# The default Ingestion list, as the SEC writes it (BRK-B), so tests for any of them
# can resolve it.
TICKERS_KEPT = {ticker.replace(".", "-") for ticker in DEFAULT_TICKERS}


def main(tickers: list[str]) -> None:
    headers = {"User-Agent": IngestSettings().sec_user_agent}
    with httpx.Client(headers=headers, timeout=30) as sec:
        index = sec.get(COMPANY_TICKERS_URL).raise_for_status().json()
        kept = {k: row for k, row in index.items() if row["ticker"] in TICKERS_KEPT}
        _write("company_tickers.json", kept)
        ciks = {row["ticker"]: row["cik_str"] for row in index.values()}
        concepts = {concept for names in CONCEPTS.values() for concept in names}
        for ticker in tickers:
            time.sleep(0.2)
            facts = sec.get(COMPANY_FACTS_URL.format(cik=ciks[ticker])).raise_for_status().json()
            us_gaap = facts["facts"]["us-gaap"]
            facts["facts"] = {"us-gaap": {c: us_gaap[c] for c in sorted(concepts) if c in us_gaap}}
            _write(f"companyfacts-{ticker}.json", facts)


def _write(name: str, data: object) -> None:
    path = SAMPLES / name
    path.write_text(json.dumps(data, indent=1) + "\n")
    print(f"wrote {path} ({path.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main(sys.argv[1:])
