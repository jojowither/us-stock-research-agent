"""Finding a Company's latest 10-K in the SEC's submissions listing."""

from dataclasses import dataclass
from datetime import date

from pydantic import BaseModel, ValidationError, field_validator

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
FILING_DOCUMENT_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{folder}/{document}"
TEN_K = "10-K"


@dataclass(frozen=True)
class TenK:
    """One 10-K Filing and where its primary document is."""

    cik: int
    accession_number: str
    primary_document: str
    filed_on: date
    period_end: date

    @property
    def url(self) -> str:
        return FILING_DOCUMENT_URL.format(
            cik=self.cik,
            folder=self.accession_number.replace("-", ""),
            document=self.primary_document,
        )


class RecentFilings(BaseModel):
    """The SEC lists recent Filings column by column: one list per field."""

    accessionNumber: list[str]
    form: list[str]
    primaryDocument: list[str]
    filingDate: list[date]
    reportDate: list[date | None]

    @field_validator("reportDate", mode="before")
    @classmethod
    def blank_is_none(cls, value: object) -> object:
        # The SEC writes "" for a Filing without a reporting period.
        if isinstance(value, list):
            return [None if item == "" else item for item in value]
        return value


class _FilingsSection(BaseModel):
    recent: RecentFilings


class Submissions(BaseModel):
    """The parts of the SEC's submissions listing Ingestion reads."""

    filings: _FilingsSection


class UnreadableSubmissions(Exception):
    """The submissions listing does not have the shape Ingestion reads."""


def latest_ten_k(cik: int, submissions: object) -> TenK | None:
    """The Company's most recently filed 10-K (not an amendment), or None when it has none.
    Raises UnreadableSubmissions for a listing Ingestion cannot read."""
    try:
        recent = Submissions.model_validate(submissions).filings.recent
        rows = list(
            zip(
                recent.accessionNumber,
                recent.form,
                recent.primaryDocument,
                recent.filingDate,
                recent.reportDate,
                strict=True,
            )
        )
    except (ValidationError, ValueError) as error:  # ValueError: columns of unequal length.
        raise UnreadableSubmissions() from error
    ten_ks = [
        TenK(cik, accession, document, filed, period_end)
        for accession, form, document, filed, period_end in rows
        if form == TEN_K and period_end is not None
    ]
    return max(ten_ks, key=lambda ten_k: ten_k.filed_on, default=None)
