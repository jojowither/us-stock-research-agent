"""The Passage: the shared contract for a Filing's text, as the Financial Fact is for its
numbers (ADR 0001). The data server returns Passages; the agent's answer cites them."""

from pydantic import BaseModel, Field

from stock_agent.facts import Filing, Ticker

SEARCH_FILINGS_TOOL = "search_filings"
SECTION_TITLES = {"1A": "Risk Factors"}


class Passage(BaseModel):
    """A few consecutive paragraphs of one Filing Section of a Company's 10-K."""

    id: str = Field(description="Cite the Passage by this id.")
    ticker: Ticker
    accession_number: str = Field(description="The SEC's identifier of the Filing.")
    filing: Filing
    section: str = Field(description='The 10-K Item it comes from, e.g. "1A" (Risk Factors).')
    position: int = Field(description="Its order within the Filing Section, from 0.")
    text: str


class Citation(BaseModel):
    """A Passage the answer relies on, named by its id with where it comes from."""

    passage_id: str = Field(description="The id of a Passage search_filings returned.")
    ticker: Ticker
    filing: Filing
    section: str = Field(description='The 10-K Item of the Passage, e.g. "1A".')

    @classmethod
    def of(cls, passage: Passage) -> Citation:
        return cls(
            passage_id=passage.id,
            ticker=passage.ticker,
            filing=passage.filing,
            section=passage.section,
        )
