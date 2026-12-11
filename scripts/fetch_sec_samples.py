"""Refresh the trimmed SEC samples the tests serve instead of calling the SEC, or with
--snapshot the SEC data snapshot stock-eval loads.

Run from the repository root: uv run python scripts/fetch_sec_samples.py [--snapshot] AAPL
Needs SEC_USER_AGENT in .env. Keeps only what Ingestion reads, so the files stay
small while every entry in them is real. The snapshot names each file after the SEC URL
it answers, as stock-eval serves it; update the golden dataset's expected values in the
same PR.
"""

import argparse
import json
import time
from pathlib import Path

import httpx

from stock_agent.ingestion import COMPANY_FACTS_URL, COMPANY_TICKERS_URL, CONCEPTS, DEFAULT_TICKERS
from stock_agent.settings import IngestSettings

SAMPLES = Path("tests/samples")
SNAPSHOT = Path("evals/snapshot")
# The default Ingestion list, as the SEC writes it (BRK-B), so tests for any of them
# can resolve it.
TICKERS_KEPT = {ticker.replace(".", "-") for ticker in DEFAULT_TICKERS}


def main(tickers: list[str], snapshot: bool) -> None:
    out = SNAPSHOT if snapshot else SAMPLES
    headers = {"User-Agent": IngestSettings().sec_user_agent}
    with httpx.Client(headers=headers, timeout=30) as sec:
        index = sec.get(COMPANY_TICKERS_URL).raise_for_status().json()
        kept = {k: row for k, row in index.items() if row["ticker"] in TICKERS_KEPT}
        _write(out / Path(COMPANY_TICKERS_URL).name, kept)
        ciks = {row["ticker"]: row["cik_str"] for row in index.values()}
        concepts = {concept for names in CONCEPTS.values() for concept in names}
        for ticker in tickers:
            time.sleep(0.2)
            url = COMPANY_FACTS_URL.format(cik=ciks[ticker])
            facts = sec.get(url).raise_for_status().json()
            us_gaap = facts["facts"]["us-gaap"]
            facts["facts"] = {"us-gaap": {c: us_gaap[c] for c in sorted(concepts) if c in us_gaap}}
            name = Path(url).name if snapshot else f"companyfacts-{ticker}.json"
            _write(out / name, facts)


def _write(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, indent=1) + "\n")
    print(f"wrote {path} ({path.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", action="store_true", help="write evals/snapshot instead")
    parser.add_argument("tickers", nargs="+", metavar="TICKER")
    args = parser.parse_args()
    main(args.tickers, args.snapshot)
