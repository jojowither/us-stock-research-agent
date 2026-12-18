from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import cache
from typing import Annotated

import psycopg
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field
from pydantic_ai import Embedder

from stock_agent import answering, db, passages
from stock_agent.facts import GET_FINANCIAL_FACT_TOOL, FinancialFact, FinancialMetric, Ticker
from stock_agent.filing_text import SEARCH_FILINGS_TOOL, Passage
from stock_agent.prices import GET_PRICE_CHANGE_TOOL, GET_SHARE_PRICE_TOOL, PriceChange, SharePrice
from stock_agent.settings import DatabaseSettings, ModelSettings

mcp = FastMCP("stock-data")


@mcp.tool(name=GET_FINANCIAL_FACT_TOOL)
def get_financial_fact(
    ticker: Annotated[Ticker, Field(description="Company ticker, e.g. AAPL or MSFT.")],
    metric: Annotated[FinancialMetric, Field(description="Which Financial Metric to look up.")],
    fiscal_year: Annotated[
        int | None,
        Field(
            description=(
                "The Company's own Fiscal Year, e.g. 2026. Omit it to get the latest "
                "available Fiscal Year."
            )
        ),
    ] = None,
) -> FinancialFact:
    """Look up one Financial Fact a Company reported in its 10-K.

    Returns the exact reported value with its Fiscal Year, period end and the
    Filing it came from. Use the returned value as-is; never estimate a value the
    tool did not return. When nothing matches, the error says what is missing: the
    Company, the Financial Metric, or the Fiscal Year (then it lists the Fiscal
    Years that exist).
    """
    with db.connect(DatabaseSettings().database_url) as conn:
        if not db.has_company(conn, ticker):
            raise ToolError(
                f"No Financial Facts for {ticker}: no Company with this ticker has been ingested."
            )
        facts = db.find_facts(conn, metric, ticker)
    if not facts:
        raise ToolError(
            f"No {metric} Financial Facts for {ticker}: {metric} is not available for this Company."
        )
    if fiscal_year is None:
        return max(facts, key=lambda fact: fact.fiscal_year)
    for fact in facts:
        if fact.fiscal_year == fiscal_year:
            return fact
    years = ", ".join(str(fact.fiscal_year) for fact in facts)
    raise ToolError(
        f"No {metric} Financial Fact for {ticker} in fiscal year {fiscal_year}. "
        f"{ticker} has {metric} for fiscal years {years}."
    )


SEARCH_RESULTS = 5


@cache
def query_embedder() -> Embedder:
    """Embeds search queries with the model and credentials the agent passed in."""
    return passages.embedder(passages.build_embedding_model(ModelSettings()))


@mcp.tool(name=SEARCH_FILINGS_TOOL)
async def search_filings(
    ticker: Annotated[Ticker, Field(description="Company ticker, e.g. AAPL or MSFT.")],
    query: Annotated[
        str,
        Field(
            description=(
                "What to look for, in English even when the question is in another language, "
                "e.g. 'supply chain risks'."
            )
        ),
    ],
) -> list[Passage]:
    """Search the Item 1A Risk Factors of a Company's latest 10-K.

    Returns the Passages that best match the query, by meaning and by words. Cite each
    Passage the answer relies on by its id. When the Company has no 10-K text, the error
    says why.
    """
    with db.connect(DatabaseSettings().database_url) as conn:
        if not db.has_company(conn, ticker):
            raise ToolError(
                f"No 10-K text for {ticker}: no Company with this ticker has been ingested."
            )
        if not db.find_passages(conn, ticker):
            raise ToolError(
                f"No 10-K text for {ticker}: its 10-K has not been ingested, so only its "
                "Financial Facts are available."
            )
    try:
        embedded = await query_embedder().embed_query(query)
    except answering.MODEL_FAILURES as error:
        raise ToolError(
            f"Searching {ticker}'s 10-K text failed: {answering.describe_model_failure(error)} "
            "Its Financial Facts can still be looked up."
        ) from error
    with db.connect(DatabaseSettings().database_url) as conn:
        return db.search_passages(
            conn, ticker, query, list(embedded.embeddings[0]), limit=SEARCH_RESULTS
        )


# A day without trading takes the last Trading Day before it, but no further back than this:
# enough for a weekend beside a holiday and for the four-day closure after September 11, 2001,
# while a day before a Company listed, or after its stored prices end, gets no price.
TRADING_DAY_LOOKBACK = timedelta(days=7)


@mcp.tool(name=GET_SHARE_PRICE_TOOL)
def get_share_price(
    ticker: Annotated[Ticker, Field(description="Company ticker, e.g. AAPL or MSFT.")],
    date: Annotated[
        date | None,
        Field(
            description=(
                "The day to get the closing price of, e.g. 2026-06-30. Omit it to get the "
                "latest stored Trading Day's."
            )
        ),
    ] = None,
) -> SharePrice:
    """Look up a Company's Share Price: its closing price on one Trading Day, as the share
    actually traded that day.

    For a day without trading (a weekend or holiday) it returns the last Trading Day before
    it, never a later one. Without a date it returns the latest stored Trading Day, which
    is not a live quote. The result always names the Trading Day the price is from; use the
    value as-is and never estimate a price the tool did not return. When there is no price,
    the error says why and which Trading Days are stored.
    """
    with db.connect(DatabaseSettings().database_url) as conn:
        price = _trading_day_price(conn, ticker, date)
    return SharePrice(
        ticker=ticker, trading_day=price.trading_day, share_price=price.share_price, currency="USD"
    )


@mcp.tool(name=GET_PRICE_CHANGE_TOOL)
def get_price_change(
    ticker: Annotated[Ticker, Field(description="Company ticker, e.g. AAPL or MSFT.")],
    start: Annotated[date, Field(description="The first day of the period, e.g. 2025-06-30.")],
    end: Annotated[date, Field(description="The last day of the period, e.g. 2026-06-30.")],
) -> PriceChange:
    """Look up a Company's Price Change over a period: the percentage change in its
    Adjusted Close, so it counts dividends as reinvested, not only the Share Price's move.

    Each day without trading takes the last Trading Day before it, as get_share_price does;
    the result names both Trading Days used. Use the percentage as-is; never compute one
    yourself. When there is no price for either day, or both days fall on one Trading Day,
    the error says why.
    """
    if start > end:
        raise ToolError(
            f"No Price Change for {ticker}: the start, {start}, is after the end, {end}."
        )
    with db.connect(DatabaseSettings().database_url) as conn:
        first = _trading_day_price(conn, ticker, start)
        last = _trading_day_price(conn, ticker, end)
    period = f"No Price Change for {ticker} from {start} to {end}"
    if first.trading_day == last.trading_day:
        raise ToolError(
            f"{period}: both days take the close of the same Trading Day, {first.trading_day}. "
            "Use get_share_price for one day's price."
        )
    if first.adjusted_close == 0:
        raise ToolError(f"{period}: its Adjusted Close on {first.trading_day} is 0.")
    change = (last.adjusted_close / first.adjusted_close - 1) * 100
    return PriceChange(
        ticker=ticker,
        start_trading_day=first.trading_day,
        end_trading_day=last.trading_day,
        start_adjusted_close=first.adjusted_close,
        end_adjusted_close=last.adjusted_close,
        # Half up, as people round by hand: +0.125% reads +0.13%, not the half-even +0.12%.
        price_change_percent=change.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
    )


def _trading_day_price(conn: psycopg.Connection, ticker: str, day: date | None) -> db.DailyPrice:
    """The prices of the last Trading Day on or before `day`, within the lookback; the latest
    stored one when `day` is None. Raises a ToolError saying what is missing."""
    if not db.has_company(conn, ticker):
        raise ToolError(
            f"No Share Price for {ticker}: no Company with this ticker has been ingested."
        )
    stored = db.stored_trading_days(conn, ticker)
    if stored is None:
        raise ToolError(
            f"No Share Price for {ticker}: its prices have not been ingested, so only its "
            "Financial Facts and 10-K text are available."
        )
    price = db.last_price_on_or_before(conn, ticker, day)
    if price is None or (day is not None and day - price.trading_day > TRADING_DAY_LOOKBACK):
        first, last = stored
        raise ToolError(
            f"No Share Price for {ticker} on {day}: no Trading Day in the "
            f"{TRADING_DAY_LOOKBACK.days} days up to it. "
            f"{ticker} has Share Prices from {first} to {last}."
        )
    return price


if __name__ == "__main__":
    mcp.run(show_banner=False)
