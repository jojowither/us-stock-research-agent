"""Refresh the trimmed SEC samples the tests serve instead of calling the SEC, or with
--snapshot the SEC data snapshot stock-eval loads.

Run from the repository root: uv run python scripts/fetch_sec_samples.py [--snapshot] AAPL
With --filings, write only each Company's submissions listing (its 10-K rows) and its latest
10-K's primary document into the snapshot, leaving the Financial Facts files as they are.
Needs SEC_USER_AGENT in .env. Keeps only what Ingestion reads, so the files stay
small while every entry in them is real. The snapshot names each file after the SEC URL
it answers, as stock-eval serves it; update the golden dataset's expected values in the
same PR.
"""

import argparse
import gzip
import json
import time
from pathlib import Path

import httpx

from stock_agent.evaluation import snapshot_file
from stock_agent.filings import SUBMISSIONS_URL, TEN_K, latest_ten_k
from stock_agent.ingestion import COMPANY_FACTS_URL, COMPANY_TICKERS_URL, CONCEPTS, DEFAULT_TICKERS
from stock_agent.settings import IngestSettings

SAMPLES = Path("tests/samples")
SNAPSHOT = Path("evals/snapshot")
# The default Ingestion list, as the SEC writes it (BRK-B), so tests for any of them
# can resolve it.
TICKERS_KEPT = {ticker.replace(".", "-") for ticker in DEFAULT_TICKERS}


def main(tickers: list[str], snapshot: bool, filings: bool) -> None:
    out = SNAPSHOT if snapshot or filings else SAMPLES
    headers = {"User-Agent": IngestSettings().sec_user_agent}
    with httpx.Client(headers=headers, timeout=30) as sec:
        index = sec.get(COMPANY_TICKERS_URL).raise_for_status().json()
        if filings:
            ciks = {row["ticker"]: row["cik_str"] for row in index.values()}
            for ticker in tickers:
                _fetch_filings(sec, ciks[ticker])
            return
        kept = {k: row for k, row in index.items() if row["ticker"] in TICKERS_KEPT}
        _write(_name(out, snapshot, COMPANY_TICKERS_URL, Path(COMPANY_TICKERS_URL).name), kept)
        ciks = {row["ticker"]: row["cik_str"] for row in index.values()}
        concepts = {concept for names in CONCEPTS.values() for concept in names}
        for ticker in tickers:
            time.sleep(0.2)
            url = COMPANY_FACTS_URL.format(cik=ciks[ticker])
            facts = sec.get(url).raise_for_status().json()
            us_gaap = facts["facts"]["us-gaap"]
            facts["facts"] = {"us-gaap": {c: us_gaap[c] for c in sorted(concepts) if c in us_gaap}}
            _write(_name(out, snapshot, url, f"companyfacts-{ticker}.json"), facts)


def _name(out: Path, snapshot: bool, url: str, sample_name: str) -> Path:
    return snapshot_file(out, url) if snapshot else out / sample_name


def _fetch_filings(sec: httpx.Client, cik: int) -> None:
    """The Company's 10-K rows of its submissions listing, and its latest 10-K."""
    time.sleep(0.2)
    url = SUBMISSIONS_URL.format(cik=cik)
    submissions = sec.get(url).raise_for_status().json()
    recent = submissions["filings"]["recent"]
    columns = ["accessionNumber", "form", "primaryDocument", "filingDate", "reportDate"]
    rows = [i for i, form in enumerate(recent["form"]) if form == TEN_K]
    trimmed = {"filings": {"recent": {c: [recent[c][i] for i in rows] for c in columns}}}
    _write(snapshot_file(SNAPSHOT, url), trimmed)
    ten_k = latest_ten_k(cik, trimmed)
    if ten_k is None:
        raise SystemExit(f"CIK {cik} has no 10-K in its submissions listing")
    time.sleep(0.2)
    document = sec.get(ten_k.url).raise_for_status()
    path = snapshot_file(SNAPSHOT, ten_k.url)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(document.content, mtime=0))
    print(f"wrote {path} ({path.stat().st_size // 1024} KB), filed {ten_k.filed_on}")


def _write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1) + "\n")
    print(f"wrote {path} ({path.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", action="store_true", help="write evals/snapshot instead")
    parser.add_argument(
        "--filings", action="store_true", help="write only submissions and the latest 10-K"
    )
    parser.add_argument("tickers", nargs="+", metavar="TICKER")
    args = parser.parse_args()
    main(args.tickers, args.snapshot, args.filings)
