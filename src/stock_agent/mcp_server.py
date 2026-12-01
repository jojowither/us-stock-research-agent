from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from stock_agent import db
from stock_agent.facts import GET_FINANCIAL_FACT_TOOL, FinancialFact, FinancialMetric, Ticker
from stock_agent.settings import DatabaseSettings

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


if __name__ == "__main__":
    mcp.run(show_banner=False)
