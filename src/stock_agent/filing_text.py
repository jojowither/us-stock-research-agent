"""The Passage: the shared contract for a Filing's text, as the Financial Fact is for its
numbers (ADR 0001). The data server returns Passages; the agent's answer cites them."""

from pydantic import BaseModel, Field

from stock_agent.facts import Filing, Ticker


class Passage(BaseModel):
    """A few consecutive paragraphs of one Filing Section of a Company's 10-K."""

    id: str = Field(description="Cite the Passage by this id.")
    ticker: Ticker
    accession_number: str = Field(description="The SEC's identifier of the Filing.")
    filing: Filing
    section: str = Field(description='The 10-K Item it comes from, e.g. "1A" (Risk Factors).')
    position: int = Field(description="Its order within the Filing Section, from 0.")
    text: str
