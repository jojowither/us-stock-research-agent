"""The Passage: the shared contract for a Filing's text, as the Financial Fact is for its
numbers (ADR 0001). The data server returns Passages; the agent's answer cites them."""

from pydantic import BaseModel, Field

from stock_agent.facts import Filing, Ticker

SEARCH_FILINGS_TOOL = "search_filings"
SECTION_TITLES = {"1A": "Risk Factors"}


class Passage(BaseModel):
    """A few consecutive paragraphs of one Filing Section of a Company's 10-K."""

    id: str = Field(description="Cite the Passage by this id.")
    ticker: Ticker = Field(description="The Company whose 10-K it comes from, e.g. AAPL.")
    accession_number: str = Field(description="The SEC's identifier of the Filing.")
    filing: Filing = Field(description="The 10-K it comes from.")
    section: str = Field(description='The Filing Section it comes from, e.g. "1A" (Risk Factors).')
    position: int = Field(description="Its order within the Filing Section, from 0.")
    text: str = Field(description="The 10-K's own words.")

    def describe(self) -> str:
        return describe_source(self.ticker, self.filing, self.section, self.id)


class Citation(BaseModel):
    """A Passage the answer relies on, named by its id with where it comes from."""

    passage_id: str = Field(description="The id of a Passage search_filings returned.")
    ticker: Ticker = Field(description="The Passage's Company, as search_filings returned it.")
    filing: Filing = Field(description="The Passage's Filing, as search_filings returned it.")
    section: str = Field(description='The Passage\'s Filing Section, e.g. "1A".')

    def describe(self) -> str:
        return describe_source(self.ticker, self.filing, self.section, self.passage_id)

    @classmethod
    def of(cls, passage: Passage) -> Citation:
        return cls(
            passage_id=passage.id,
            ticker=passage.ticker,
            filing=passage.filing,
            section=passage.section,
        )


def describe_source(ticker: str, filing: Filing, section: str, passage_id: str) -> str:
    """Where a Passage comes from, e.g. "AAPL 10-K filed 2026-11-03, Item 1A Risk Factors
    (Passage 0000320193-26-000026-1A-0)"."""
    item = " ".join(filter(None, ["Item", section, SECTION_TITLES.get(section)]))
    return f"{ticker} {filing.form} filed {filing.filed_on}, {item} (Passage {passage_id})"
