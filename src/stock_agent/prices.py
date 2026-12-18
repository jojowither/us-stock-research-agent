"""The Share Price: the shared contract for a Company's prices, as the Financial Fact is for
its reported numbers (ADR 0001). The data server returns them; the agent's answer lists them."""

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

from stock_agent.facts import Ticker

# The agent's source check matches tool results by this name, so the server and the agent
# must share it.
GET_SHARE_PRICE_TOOL = "get_share_price"
GET_PRICE_CHANGE_TOOL = "get_price_change"


class SharePrice(BaseModel):
    """A Company's closing price on one Trading Day, as the share actually traded that day."""

    ticker: Ticker = Field(description="Company ticker in upper case, e.g. AAPL.")
    trading_day: date = Field(description="The Trading Day this closing price is from.")
    share_price: Decimal = Field(description="The closing price that day, as traded.")
    currency: str = Field(description="Currency of `share_price`, e.g. USD.")

    def describe(self) -> str:
        price = f"{self.share_price} {self.currency}"
        return f"{self.ticker} Share Price on {self.trading_day}: {price}"


class PriceChange(BaseModel):
    """The change in a Company's Adjusted Close from one Trading Day to a later one, so it
    counts dividends as reinvested as well as the change in Share Price."""

    ticker: Ticker = Field(description="Company ticker in upper case, e.g. AAPL.")
    start_trading_day: date = Field(description="The Trading Day the change starts from.")
    end_trading_day: date = Field(description="The Trading Day the change ends on.")
    start_adjusted_close: Decimal = Field(description="The Adjusted Close on the start day.")
    end_adjusted_close: Decimal = Field(description="The Adjusted Close on the end day.")
    price_change_percent: Decimal = Field(
        description="The Price Change in percent, rounded to two decimals, e.g. 3.25 or -0.55."
    )

    def describe(self) -> str:
        return (
            f"{self.summary()} (Adjusted Close {self.start_adjusted_close} to "
            f"{self.end_adjusted_close}, dividends reinvested)"
        )

    def summary(self) -> str:
        """The change between its Trading Days, as stock-eval compares it with the expected one."""
        return describe_price_change(
            self.ticker, self.start_trading_day, self.end_trading_day, self.price_change_percent
        )


def describe_price_change(ticker: str, start: date, end: date, percent: Decimal) -> str:
    """One line naming a Price Change, e.g. "AAPL Price Change from 2026-06-26 to 2026-07-06:
    +0.30%"."""
    return f"{ticker} Price Change from {start} to {end}: {percent:+.2f}%"
