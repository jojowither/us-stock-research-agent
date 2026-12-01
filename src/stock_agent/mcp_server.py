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
    tool did not return.
    """
    with db.connect(DatabaseSettings().database_url) as conn:
        facts = db.find_facts(conn, metric)
    matches = [fact for fact in facts if fact.ticker == ticker]
    if fiscal_year is not None:
        matches = [fact for fact in matches if fact.fiscal_year == fiscal_year]
    if not matches:
        period = f"fiscal year {fiscal_year}" if fiscal_year is not None else "any fiscal year"
        raise ToolError(
            f"No {metric} Financial Fact for {ticker} in {period}. "
            f"Available {metric}: {_available(facts, ticker)}."
        )
    return max(matches, key=lambda fact: fact.fiscal_year)


def _available(facts: list[FinancialFact], ticker: str) -> str:
    """Fiscal years per ticker, narrowed to `ticker` when it has any."""
    years: dict[str, list[int]] = {}
    for fact in facts:
        years.setdefault(fact.ticker, []).append(fact.fiscal_year)
    if ticker in years:
        years = {ticker: years[ticker]}
    return ", ".join(f"{t} (fiscal years {', '.join(map(str, fys))})" for t, fys in years.items())


if __name__ == "__main__":
    mcp.run(show_banner=False)
