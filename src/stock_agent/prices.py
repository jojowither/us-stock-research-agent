"""The Share Price: the shared contract for a Company's prices, as the Financial Fact is for
its reported numbers (ADR 0001). The data server returns them; the agent's answer lists them."""

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field

from stock_agent.facts import Ticker

# The agent's source check matches tool results by this name, so the server and the agent
# must share it.
GET_SHARE_PRICE_TOOL = "get_share_price"


class SharePrice(BaseModel):
    """A Company's closing price on one Trading Day, as the share actually traded that day."""

    ticker: Ticker = Field(description="Company ticker in upper case, e.g. AAPL.")
    trading_day: date = Field(description="The Trading Day this closing price is from.")
    share_price: Decimal = Field(description="The closing price that day, as traded.")
    currency: str = Field(description="Currency of `share_price`, e.g. USD.")

    def describe(self) -> str:
        price = f"{self.share_price} {self.currency}"
        return f"{self.ticker} Share Price on {self.trading_day}: {price}"
