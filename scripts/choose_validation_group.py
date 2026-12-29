"""Choose the Companies of the larger Validation Group by the rule of ADR 0008, from the SEC's data
alone: no share price and no return is read, asked for or known here.

    uv run python scripts/choose_validation_group.py            # from the stored input, no network
    uv run python scripts/choose_validation_group.py --fetch CACHE_DIR    # from the SEC again

The input, `sec-fields.json` with `read-in-filings.csv`, and the list with every reason,
`candidates.csv`, are in docs/validation-group/. The choice was made once, on CHOSEN_ON. `--fetch`
asks the SEC what it says today, so it answers another question; it needs SEC_USER_AGENT and keeps
each answer in CACHE_DIR, so that a run that was cut short goes on.
"""

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
import time
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

import httpx

from earnings_signals.groups import FIRST_VALIDATION_GROUP, WATCH_GROUP

FOLDER = Path(__file__).parents[1] / "docs" / "validation-group"
INPUT, OUTPUT = FOLDER / "sec-fields.json", FOLDER / "candidates.csv"
# What a person read in the filings where the SEC's fields cannot be used or do not say it.
READ = FOLDER / "read-in-filings.csv"

# --- The rule, written down on 2026-12-29 before the list was made.

CHOSEN_ON = date(2026, 12, 29)
SIC_CODES = {"3674": "semiconductors", "3559": "semiconductors", "7372": "software"}
EXCHANGES = {"Nasdaq", "NYSE", "CBOE"}
LEAST_FLOAT = {"semiconductors": 500_000_000, "software": 1_000_000_000}
MOST_SEMICONDUCTORS = 75
IN_ALL = 150
# A Company files its 10-K once a year and is given up to 90 days for it.
TEN_K_WITHIN = timedelta(days=460)
# The longest a filer goes without a 10-Q: from the third quarter's to the next year's first one.
TEN_Q_WITHIN = timedelta(days=250)
RESULTS_WITHIN = timedelta(days=183)
FLOAT_TOO_OLD = timedelta(days=548)
CONTRADICTED = 5
# What a float divided by the shares outstanding can plausibly be, in dollars.
PLAUSIBLE_PER_SHARE = (1, 2_000)

# --- What a person read in the filings


class Subject(StrEnum):
    FLOAT = "float"
    SOLAR = "solar"
    DELISTED = "delisted"


@dataclass(frozen=True)
class ReadInFiling:
    accession_number: str
    says: str
    # The public float in dollars and its date; no value when the cover gives none.
    value: float | None = None
    as_of: str = ""


type Found = Mapping[tuple[str, Subject], ReadInFiling]


def read_in_filings(path: Path = READ) -> Found:
    """By ticker and subject."""
    with path.open(encoding="utf-8", newline="") as file:
        return {
            (row["ticker"], Subject(row["subject"])): ReadInFiling(
                accession_number=row["accession_number"],
                says=row["says"],
                value=float(row["value"]) if row["value"] else None,
                as_of=row["as_of"],
            )
            for row in csv.DictReader(file)
        }


# --- The choice


@dataclass(frozen=True)
class Row:
    """One candidate with what was decided and why."""

    industry: str
    ticker: str
    name: str
    sic: str
    exchange: str
    public_float: float | None
    float_as_of: str
    chosen: bool
    reason: str
    notes: str


def choose(candidates: Iterable[Mapping[str, Any]], read: Found) -> list[Row]:
    """Every candidate, by industry, the chosen first and each part by its public float."""
    present = {t: industry for industry, own in FIRST_VALIDATION_GROUP.items() for t in own}
    watched = {ticker for own in WATCH_GROUP.values() for ticker in own}
    passing: dict[str, list[tuple[float, Mapping[str, Any]]]] = {i: [] for i in LEAST_FLOAT}
    rows: list[Row] = []

    def row(of: Mapping[str, Any], industry: str, chosen: bool, reason: str) -> None:
        found, as_of = public_float(of, read)
        rows.append(
            Row(
                industry=industry,
                ticker=of["ticker"],
                name=of["name"],
                sic=of["sic"],
                exchange=of["exchange"] or "",
                public_float=found,
                float_as_of=as_of,
                chosen=chosen,
                reason=reason,
                notes="; ".join(notes(of, read)),
            )
        )

    for of in candidates:
        ticker = of["ticker"]
        industry = present.get(ticker) or SIC_CODES.get(of["sic"], "")
        if ticker in present:
            row(of, industry, True, "in the group since 2026-12-24; stays whatever the rule says")
        elif why := why_not(of, read, watched):
            row(of, industry, False, why)
        else:
            found, _ = public_float(of, read)
            passing[industry].append((found or 0, of))

    room = MOST_SEMICONDUCTORS - len(FIRST_VALIDATION_GROUP["semiconductors"])
    in_all = len(present)
    for industry in ("semiconductors", "software"):
        if industry == "software":
            room = IN_ALL - in_all
        ranked = sorted(passing[industry], key=lambda each: (-each[0], each[1]["ticker"]))
        for place, (_, of) in enumerate(ranked, start=1):
            chosen = place <= room
            row(of, industry, chosen, f"{'place' if chosen else 'no room: place'} {place}")
            in_all += chosen
    return sorted(rows, key=lambda r: (r.industry, not r.chosen, -(r.public_float or 0), r.ticker))


def why_not(of: Mapping[str, Any], read: Found, watched: Iterable[str] = ()) -> str | None:
    """The first part of the rule a Company fails, or None."""
    if of["ticker"] in watched:
        return "in the Watch Group"
    if of["sic"] not in SIC_CODES:
        return f"SIC {of['sic'] or 'none'}"
    if of["exchange"] not in EXCHANGES:
        return f"not listed on Nasdaq, NYSE or Cboe ({of['exchange'] or 'no exchange'})"
    if (gone := read.get((of["ticker"], Subject.DELISTED))) is not None:
        return f"no longer listed since {gone.as_of}: {gone.says} ({gone.accession_number})"
    annual, quarterly = of["annual_report"], of["quarterly_report"]
    if annual is None or annual["form"] != "10-K":
        return f"files no 10-K ({annual['form'] if annual else 'no annual report found'})"
    if CHOSEN_ON - date.fromisoformat(annual["filed"]) > TEN_K_WITHIN:
        return f"stopped filing: the newest 10-K is of {annual['filed']}"
    if quarterly is None or CHOSEN_ON - date.fromisoformat(quarterly["filed"]) > TEN_Q_WITHIN:
        return f"stopped filing: the newest 10-Q is of {quarterly['filed'] if quarterly else '-'}"
    least = LEAST_FLOAT[SIC_CODES[of["sic"]]]
    checked = read.get((of["ticker"], Subject.FLOAT))
    if checked is None and (doubt := float_doubt(of)):
        return f"public float not checked in the filing: {doubt}"
    if checked is not None and checked.value is None:
        return f"no public float to rank by: {checked.says}"
    found, _ = public_float(of, read)
    if found is None or found < least:
        return f"public float under USD {least / 1e9:g} billion"
    if (solar := read.get((of["ticker"], Subject.SOLAR))) is not None:
        return f"solar maker, by its 10-K ({solar.accession_number}): {solar.says}"
    if not of["results_8k"] or CHOSEN_ON - date.fromisoformat(of["results_8k"]) > RESULTS_WITHIN:
        return f"no results release in an 8-K in two quarters (last: {of['results_8k'] or 'none'})"
    return None


def public_float(of: Mapping[str, Any], read: Found) -> tuple[float | None, str]:
    """The public float on the cover of the newest 10-K and its date: as read there by a person, or
    else the SEC's field."""
    stored = of["public_float"]
    if (checked := read.get((of["ticker"], Subject.FLOAT))) is not None:
        return checked.value, checked.as_of
    return (stored["value"], stored["as_of"]) if stored else (None, "")


def float_doubt(of: Mapping[str, Any]) -> str | None:
    """Why the SEC's field has to be checked against the filing, or None."""
    found = of["public_float"]
    if found is None:
        return "the SEC has none for the newest 10-K"
    if CHOSEN_ON - date.fromisoformat(found["as_of"]) > FLOAT_TOO_OLD:
        return f"it is of {found['as_of']}"
    value, shares = found["value"], of["shares_outstanding"]
    if value == 0:
        return "it is 0"
    if shares:
        low, high = PLAUSIBLE_PER_SHARE
        if not low <= value / shares["value"] <= high:
            return f"{value:,} for {shares['value']:,} shares"
    before, shares_before = of["public_float_before"], of["shares_outstanding_before"]
    if before and before["value"]:
        grown = value / before["value"]
        if shares and shares_before and shares_before["value"]:
            grown /= shares["value"] / shares_before["value"]
        if not 1 / CONTRADICTED <= grown <= CONTRADICTED:
            return f"{grown:.2g} times the one before, for each share"
    return None


def notes(of: Mapping[str, Any], read: Found) -> list[str]:
    """What a reader should know of a Company, which decides nothing."""
    found = []
    if (checked := read.get((of["ticker"], Subject.FLOAT))) is not None:
        found.append(f"float checked in {checked.accession_number}: {checked.says}")
    if of["other_tickers"]:
        found.append(f"other listed securities: {' '.join(of['other_tickers'])}")
    if of["located_abroad"]:
        found.append(f"located abroad: {of['located_abroad']}")
    if of["listed_since"]:
        found.append(f"recent listing: first annual or quarterly report {of['listed_since']}")
    found += [f"{each['form']} filed {each['filed']}" for each in of["deal_forms"]]
    return found


def as_csv(rows: Iterable[Row]) -> str:
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(Row.__dataclass_fields__)
    for row in rows:
        shown = asdict(row) | {
            "chosen": "yes" if row.chosen else "no",
            "public_float": "" if row.public_float is None else f"{row.public_float:.0f}",
        }
        writer.writerow(shown.values())
    return text.getvalue()


# --- The SEC

LIST_URL = (
    "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&SIC={sic}&owner=include"
    "&count=100&start={start}&output=atom"
)
TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
CONCEPT_URL = "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/dei/{concept}.json"
# Under the 5 a second this project keeps to; the SEC allows 10.
GAP_SECONDS = 0.25
# Proxies and tender offers that ask a Company's own holders about its sale, and what ends a
# listing or the duty to report.
DEAL_FORMS = {"PREM14A", "DEFM14A", "PREM14C", "DEFM14C", "SC 14D9", "SC 13E3", "25", "25-NSE"}
DEAL_FORMS |= {"15-12B", "15-12G", "15-15D"}
ANNUAL_FORMS = {"10-K", "10-KT", "20-F", "40-F"}
RECENT_LISTING = timedelta(days=730)


class Sec:
    """The SEC's answers, each asked for once and kept."""

    def __init__(self, http: httpx.Client, cache: Path) -> None:
        self.http, self.cache = http, cache
        self.requests = 0

    def text(self, url: str) -> str | None:
        """The answer, or None when the SEC has no such page."""
        kept = self.cache / hashlib.sha256(url.encode()).hexdigest()
        if not kept.exists():
            self.requests += 1
            answer = self.http.get(url)
            if answer.status_code != 404:
                answer.raise_for_status()
            kept.write_text("" if answer.status_code == 404 else answer.text, encoding="utf-8")
        return kept.read_text(encoding="utf-8") or None

    def json(self, url: str) -> Any:
        text = self.text(url)
        return None if text is None else json.loads(text)


def fetch(sec: Sec) -> list[dict[str, Any]]:
    """The fields the rule needs, of the present Validation Group and of every Company the SEC lists
    under one of the codes that has a ticker."""
    listed: dict[int, list[tuple[str, str | None]]] = {}
    for cik, _, ticker, exchange in sec.json(TICKERS_URL)["data"]:
        listed.setdefault(cik, []).append((ticker, exchange))
    present = {ticker for own in FIRST_VALIDATION_GROUP.values() for ticker in own}
    ciks = {cik for cik, own in listed.items() if own[0][0] in present}
    for sic in SIC_CODES:
        start = 0
        while found := re.findall(r"<cik>(\d+)</cik>", sec.text(_list(sic, start)) or ""):
            ciks |= {int(cik) for cik in found} & listed.keys()
            start += 100
    return sorted((_fields(sec, cik, listed[cik]) for cik in ciks), key=lambda of: of["ticker"])


def _list(sic: str, start: int) -> str:
    return LIST_URL.format(sic=sic, start=start)


def _fields(sec: Sec, cik: int, listed: list[tuple[str, str | None]]) -> dict[str, Any]:
    ticker, exchange = listed[0]
    about = sec.json(SUBMISSIONS_URL.format(cik=cik))
    recent = about["filings"]["recent"]
    columns = ("form", "filingDate", "accessionNumber", "primaryDocument", "items")
    # The newest first, as the SEC lists them; nothing filed after the choice.
    filings = [
        dict(zip(columns, each, strict=True))
        for each in zip(*(recent[column] for column in columns), strict=True)
        if each[1] <= CHOSEN_ON.isoformat()
    ]

    def newest(forms: set[str]) -> dict[str, str] | None:
        found = next((f for f in filings if f["form"] in forms), None)
        if found is None:
            return None
        return {
            "form": found["form"],
            "filed": found["filingDate"],
            "accession_number": found["accessionNumber"],
            "document": found["primaryDocument"],
        }

    annual = newest(ANNUAL_FORMS)
    since = (CHOSEN_ON - timedelta(days=365)).isoformat()
    business = about["addresses"]["business"]
    periodic = [f["filingDate"] for f in filings if f["form"] in ANNUAL_FORMS | {"10-Q"}]
    is_whole = not about["filings"]["files"]
    fields: dict[str, Any] = {
        "cik": cik,
        "ticker": ticker,
        "name": about["name"],
        "exchange": exchange,
        "other_tickers": [other for other, _ in listed[1:]],
        "sic": about["sic"],
        "located_abroad": business["stateOrCountryDescription"]
        if business.get("isForeignLocation")
        else None,
        "annual_report": annual,
        "quarterly_report": newest({"10-Q"}),
        "results_8k": next(
            (
                f["filingDate"]
                for f in filings
                if f["form"] == "8-K" and "2.02" in f["items"].split(",")
            ),
            None,
        ),
        "listed_since": min(periodic)
        if is_whole and periodic and CHOSEN_ON - date.fromisoformat(min(periodic)) <= RECENT_LISTING
        else None,
        "deal_forms": [
            {"form": f["form"], "filed": f["filingDate"]}
            for f in filings
            if f["form"] in DEAL_FORMS and f["filingDate"] >= since
        ],
        "public_float": None,
        "public_float_before": None,
        "shares_outstanding": None,
        "shares_outstanding_before": None,
    }
    may_pass = ticker in {t for own in FIRST_VALIDATION_GROUP.values() for t in own} or (
        about["sic"] in SIC_CODES
        and exchange in EXCHANGES
        and annual is not None
        and annual["form"] == "10-K"
    )
    if may_pass and annual is not None:
        for name, concept, unit in (
            ("public_float", "EntityPublicFloat", "USD"),
            ("shares_outstanding", "EntityCommonStockSharesOutstanding", "shares"),
        ):
            now, before = _of_10k(sec, cik, concept, unit, annual["accession_number"])
            fields[name], fields[f"{name}_before"] = now, before
    return fields


def _of_10k(
    sec: Sec, cik: int, concept: str, unit: str, accession_number: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The figure on the cover of the 10-K under that number and that of the 10-K before."""
    answer = sec.json(CONCEPT_URL.format(cik=cik, concept=concept))
    facts = [] if answer is None else answer["units"].get(unit, [])
    by_filing: dict[str, dict[str, Any]] = {}
    for fact in sorted(facts, key=lambda fact: (fact["filed"], fact["end"])):
        if fact["form"] == "10-K":
            by_filing[fact["accn"]] = {"value": fact["val"], "as_of": fact["end"]}
    now = by_filing.pop(accession_number, None)
    return now, next(reversed(by_filing.values()), None)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Choose the larger Validation Group from the SEC's data alone, and write every "
        f"candidate with its reason to {OUTPUT.name}."
    )
    parser.add_argument(
        "--fetch",
        type=Path,
        metavar="CACHE_DIR",
        help="ask the SEC for the input again and keep its answers there; about 1,000 requests",
    )
    cache: Path | None = parser.parse_args().fetch
    if cache is not None:
        if not (user_agent := os.environ.get("SEC_USER_AGENT", "").strip()):
            print("choose_validation_group.py: SEC_USER_AGENT is not set", file=sys.stderr)
            return 2
        cache.mkdir(parents=True, exist_ok=True)
        transport = httpx.HTTPTransport(retries=2)
        headers = {"User-Agent": user_agent}
        with httpx.Client(headers=headers, timeout=60, transport=transport) as http:
            sec = Sec(http, cache)
            http.event_hooks = {"request": [lambda _: time.sleep(GAP_SECONDS)]}
            fields = fetch(sec)
        INPUT.write_text(json.dumps(fields, indent=1) + "\n", encoding="utf-8")
        print(f"{len(fields)} candidates from {sec.requests} requests.")
    rows = choose(json.loads(INPUT.read_text(encoding="utf-8")), read_in_filings())
    OUTPUT.write_text(as_csv(rows), encoding="utf-8")
    for industry in LEAST_FLOAT:
        own = [row.ticker for row in rows if row.chosen and row.industry == industry]
        print(f"{industry}: {len(own)}\n{' '.join(own)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
