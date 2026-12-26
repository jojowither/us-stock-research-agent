"""stock-ingest-prices: copy each stored Company's daily prices from Tiingo into Postgres."""

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any

import httpx
import psycopg
from pydantic import (
    BaseModel,
    Field,
    TypeAdapter,
    ValidationError,
    ValidatorFunctionWrapHandler,
    WrapValidator,
)

from earnings_signals.trading_calendar import missing_trading_days
from stock_agent import db
from stock_agent.db import Company, DailyPrice, StoredHistory
from stock_agent.error_text import first_line
from stock_agent.facts import Ticker
from stock_agent.market_calendar import LISTED_FROM, is_market_closed
from stock_agent.passing import Failure, database_passes, status_passes
from stock_agent.price_checks import find_doubts, find_large_moves, find_swings, lost_days
from stock_agent.settings import PriceIngestSettings, explain

PRICES_URL = "https://api.tiingo.com/tiingo/daily/{ticker}/prices"
# Without a start date Tiingo answers only the latest Trading Day; this one predates every
# history it holds, so one request returns all of it.
HISTORY_START = "1900-01-01"
# This many Companies in one run without a newer Trading Day show that there is none, as on a
# weekend or holiday. One could have stopped trading, and would then hide every later day.
NO_NEWER_DAY_SHOWN_BY = 3
# Older errors are known and stay, so a warning about them on every run would hide a new one.
WARN_FROM = LISTED_FROM
# A warning names this many days, and otherwise only the first and the last.
NAMED_DAYS = 5
ACCEPT_LOST_DAYS = "--accept-lost-days"


# The largest a Postgres bigint holds: one figure above it would cost the whole history.
MOST_SHARES = 2**63 - 1


def _none_if_odd(value: Any, validate: ValidatorFunctionWrapHandler) -> Any:
    """None for a figure that cannot be right, so that it does not cost the day its close."""
    try:
        return validate(value)
    except ValidationError:
        return None


class TiingoDay(BaseModel):
    """One Trading Day of Tiingo's end-of-day prices, the fields Ingestion keeps
    (https://www.tiingo.com/documentation/end-of-day)."""

    date: datetime
    close: Decimal
    adj_close: Decimal = Field(alias="adjClose")
    # No share opens at 0, but on a day without trades its volume is 0.
    adj_open: Annotated[Decimal | None, Field(gt=0), WrapValidator(_none_if_odd)] = Field(
        default=None, alias="adjOpen"
    )
    volume: Annotated[int | None, Field(ge=0, le=MOST_SHARES), WrapValidator(_none_if_odd)] = None
    split_factor: Annotated[Decimal | None, Field(gt=0), WrapValidator(_none_if_odd)] = Field(
        default=None, alias="splitFactor"
    )


TIINGO_DAYS = TypeAdapter(list[TiingoDay])
TICKER = TypeAdapter(Ticker)


class PriceIngestionFailure(Failure):
    """One Company's prices could not be ingested; the message says why in one line."""


class HourlyLimitReached(PriceIngestionFailure):
    """Tiingo answers no more requests this hour, whichever Company they are for."""


@dataclass(frozen=True)
class StoredPrices:
    """What ingesting one Company's prices stored."""

    ticker: str
    trading_days: int
    newest: date
    # What looks wrong in them, each in one line that starts with the ticker.
    warnings: tuple[str, ...] = ()

    def __str__(self) -> str:
        return f"{self.ticker}: stored the prices of {self.trading_days} Trading Days"


class _LatestDay:
    """The latest Trading Day known in this run, and whether the source has no later one."""

    def __init__(self, stored: date | None) -> None:
        self.day = stored
        self.seen = 0

    def fetched(self, newest: date) -> None:
        if self.day is None or newest > self.day:
            self.day, self.seen = newest, 1
        elif newest == self.day:
            self.seen += 1

    def is_reached_by(self, stored: StoredHistory) -> bool:
        """Whether a Company with these stored prices needs no request."""
        return (
            self.seen >= NO_NEWER_DAY_SHOWN_BY
            and stored.has_open_and_volume
            and stored.newest == self.day
        )


def main(
    argv: list[str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    settings: PriceIngestSettings | None = None,
) -> int:
    """Ingest the given Companies' prices. Tests and `stock-eval` serve Tiingo's answers
    through `transport`; `stock-eval` passes its own `settings`."""
    parser = argparse.ArgumentParser(
        prog="stock-ingest-prices",
        description="Copy the daily prices of already ingested Companies from Tiingo.",
    )
    parser.add_argument(
        "tickers",
        nargs="*",
        metavar="TICKER",
        help="Companies to ingest, already ingested by stock-ingest (default: all of them)",
    )
    parser.add_argument(
        ACCEPT_LOST_DAYS,
        action="store_true",
        help="replace the prices of the given Companies even when Tiingo's new history lacks days "
        "that are stored; without it they are kept and the Company fails",
    )
    args = parser.parse_args(argv)
    if args.accept_lost_days and not args.tickers:
        parser.error(f"{ACCEPT_LOST_DAYS} needs the tickers it is meant for")

    try:
        settings = settings or PriceIngestSettings()
    except ValidationError as error:
        for problem in error.errors():
            print(f"stock-ingest-prices: {explain(problem)}", file=sys.stderr)
        return 2
    try:
        conn = db.connect(settings.database_url)
    except db.DatabaseUnreachable as error:
        print(f"stock-ingest-prices: {error}", file=sys.stderr)
        return 2

    headers = {"Authorization": f"Token {settings.tiingo_api_key.get_secret_value()}"}
    with conn, httpx.Client(headers=headers, transport=transport, timeout=30) as tiingo:
        try:
            db.apply_schema(conn)
        except psycopg.Error as error:
            print(
                f"stock-ingest-prices: the database refused the schema ({first_line(error)})",
                file=sys.stderr,
            )
            return 2
        try:
            # In the order to ask: at the hourly limit, the next run starts with the rest.
            histories = [] if args.tickers else db.newest_trading_days(conn)
        except psycopg.Error as error:
            print(
                "stock-ingest-prices: the database could not list the stored Companies "
                f"({first_line(error)})",
                file=sys.stderr,
            )
            return 2
        stored = {history.ticker: history for history in histories}
        tickers = args.tickers or list(stored)
        if not tickers:
            print(
                "stock-ingest-prices: no Companies are stored yet; ingest them with "
                "`uv run stock-ingest` first",
                file=sys.stderr,
            )
            return 1
        latest = _LatestDay(
            max((history.newest for history in histories if history.newest), default=None)
        )
        failed = False
        up_to_date = 0
        for index, ticker in enumerate(tickers):
            if not args.tickers and latest.is_reached_by(stored[ticker]):
                up_to_date += 1
                continue
            try:
                prices = _ingest_ticker(
                    tiingo, conn, ticker, accept_lost_days=args.accept_lost_days
                )
                print(prices)
                for warning in prices.warnings:
                    print(f"stock-ingest-prices: {warning}", file=sys.stderr)
                latest.fetched(prices.newest)
            except HourlyLimitReached:
                left = tickers[index:]
                command = " ".join(["stock-ingest-prices", *(left if args.tickers else [])])
                print(
                    f"stock-ingest-prices: Tiingo's hourly limit is reached with {len(left)} "
                    f"Companies left; run `uv run {command}` again in an hour",
                    file=sys.stderr,
                )
                return 1
            except PriceIngestionFailure as error:
                print(f"stock-ingest-prices: {error}", file=sys.stderr)
                failed = True
        if up_to_date:
            print(f"{up_to_date} Companies already had the prices up to {latest.day}")
    return 1 if failed else 0


def ingest_company(
    ticker: str,
    *,
    transport: httpx.BaseTransport | None = None,
    settings: PriceIngestSettings | None = None,
) -> str:
    """Ingest one Company's prices, as an Airflow task does: set up, then ingest. Returns
    what was stored and a line for each warning; raises PriceIngestionFailure, whose message
    starts with the ticker."""
    try:
        settings = settings or PriceIngestSettings()
    except ValidationError as error:
        problems = "; ".join(explain(problem) for problem in error.errors())
        raise PriceIngestionFailure(f"{ticker}: {problems}", setup=True) from None
    try:
        conn = db.connect(settings.database_url)
    except db.DatabaseUnreachable as error:
        # The database may be starting, as when Airflow and Postgres come up together.
        raise PriceIngestionFailure(f"{ticker}: {error}", passing=True, setup=True) from error
    headers = {"Authorization": f"Token {settings.tiingo_api_key.get_secret_value()}"}
    with conn, httpx.Client(headers=headers, transport=transport, timeout=30) as tiingo:
        prices = _ingest_ticker(tiingo, conn, ticker)
        return "\n".join([str(prices), *prices.warnings])


def _ingest_ticker(
    tiingo: httpx.Client, conn: psycopg.Connection, ticker: str, *, accept_lost_days: bool = False
) -> StoredPrices:
    """Ingest one Company's prices. Raises PriceIngestionFailure, whose message starts with the
    ticker."""
    try:
        valid = TICKER.validate_python(ticker)
    except ValidationError:
        raise PriceIngestionFailure(f"{ticker}: not a ticker") from None
    try:
        company = _stored_company(conn, valid)
        if company is not None:
            return _ingest(tiingo, conn, company, accept_lost_days=accept_lost_days)
    except PriceIngestionFailure as error:
        raise type(error)(
            f"{valid}: {error}, so its previous prices were kept", passing=error.passing
        ) from error
    raise PriceIngestionFailure(
        f"{ticker}: not ingested yet; run `uv run stock-ingest {ticker}` first"
    )


def _stored_company(conn: psycopg.Connection, ticker: str) -> Company | None:
    """The stored Company under `ticker`, or None; raises PriceIngestionFailure."""
    try:
        # In a savepoint of its own, so a failed read leaves the other Companies' work intact.
        with conn.transaction():
            return db.find_company(conn, ticker)
    except psycopg.Error as error:
        raise PriceIngestionFailure(
            f"the database could not look it up ({first_line(error)})",
            passing=database_passes(error),
        ) from error


def _ingest(
    tiingo: httpx.Client, conn: psycopg.Connection, company: Company, *, accept_lost_days: bool
) -> StoredPrices:
    """Replace the Company's stored prices with Tiingo's full history. Raises
    PriceIngestionFailure, also when that would lose stored days: a full history never gets
    shorter, so the answer is cut short or has a gap."""
    days = _history(tiingo, company.ticker)
    prices = [
        DailyPrice(
            day.date.date(),
            day.close,
            day.adj_close,
            day.adj_open,
            day.volume,
            None if day.split_factor == 1 else day.split_factor,
        )
        for day in days
        if not is_market_closed(day.date.date())
    ]
    if not prices:
        raise PriceIngestionFailure("Tiingo has no prices for it")
    try:
        # In a savepoint of its own, as every Company's work is.
        with conn.transaction():
            stored = db.price_days(conn, company.cik)
        lost = lost_days(stored, [price.trading_day for price in prices])
        if lost is not None and not accept_lost_days:
            raise PriceIngestionFailure(
                f"Tiingo's new history lacks {lost} (to store it anyway, run `uv run "
                f"stock-ingest-prices {company.ticker} {ACCEPT_LOST_DAYS}`)"
            )
        db.save_share_prices(conn, company.cik, prices)
    except psycopg.Error as error:
        raise PriceIngestionFailure(
            f"the database refused its prices ({first_line(error)})",
            passing=database_passes(error),
        ) from error
    newest = max(price.trading_day for price in prices)
    return StoredPrices(company.ticker, len(prices), newest, _warnings(company.ticker, prices))


def _warnings(ticker: str, prices: list[DailyPrice]) -> tuple[str, ...]:
    """What looks wrong in the prices since WARN_FROM. They are stored all the same: a real price
    can look odd, and whatever uses one checks it again."""
    prices = sorted(prices, key=lambda price: price.trading_day)
    doubts = find_doubts(prices)
    doubtful = sorted(day for day in doubts.days | doubts.breaks if day >= WARN_FROM)
    swings = sorted(day for day in find_swings(prices) if day >= WARN_FROM and day not in doubtful)
    large = sorted(
        day
        for day in find_large_moves(prices)
        if day >= WARN_FROM and day not in {*doubtful, *swings}
    )
    # A price of zero counts as none.
    priced = [price.trading_day for price in prices if price.adjusted_close > 0]
    missing = missing_trading_days(priced, prices[-1].trading_day)
    lines = []
    if doubtful:
        lines.append(
            f"{ticker}: warning: check the adjusted close of {_days(doubtful)}: it jumps where the "
            "close does not, jumps back the next day, or was not restated for a split; "
            "returns that need it are not shown"
        )
    if swings:
        lines.append(
            f"{ticker}: warning: check the closes of {_days(swings)}: they moved by a quarter or "
            "more and back the next day, which a real share can do; nothing is left out"
        )
    if large:
        lines.append(
            f"{ticker}: warning: check the closes of {_days(large)}: both moved by more than a "
            "factor of 2, as in a split that the source names nowhere or in a real crash; nothing "
            "is left out"
        )
    if missing:
        lines.append(f"{ticker}: warning: Tiingo has no price for {_days(missing)}")
    return tuple(lines)


def _days(days: list[date]) -> str:
    if len(days) <= NAMED_DAYS:
        return ", ".join(map(str, days))
    return f"{len(days)} Trading Days from {days[0]} to {days[-1]}"


def _history(tiingo: httpx.Client, ticker: str) -> list[TiingoDay]:
    # Tiingo writes a share class with a hyphen (BRK-B), since a dot would read as a file
    # extension in its URLs.
    url = PRICES_URL.format(ticker=ticker.replace(".", "-"))
    try:
        response = tiingo.get(url, params={"startDate": HISTORY_START}).raise_for_status()
    except httpx.HTTPStatusError as error:
        response = error.response
        limited = response.status_code == httpx.codes.TOO_MANY_REQUESTS
        failure = HourlyLimitReached if limited else PriceIngestionFailure
        raise failure(
            f"Tiingo answered {response.status_code} {response.reason_phrase}",
            passing=status_passes(response.status_code),
        ) from error
    except httpx.TransportError as error:
        raise PriceIngestionFailure(f"could not reach Tiingo ({error})", passing=True) from error
    try:
        # Decimal, so a price is stored exactly as Tiingo wrote it.
        body = json.loads(response.content, parse_float=Decimal)
    except ValueError as error:  # json.JSONDecodeError, e.g. an HTML error page.
        raise PriceIngestionFailure("Tiingo answered with something other than JSON") from error
    try:
        return TIINGO_DAYS.validate_python(body)
    except ValidationError as error:
        raise PriceIngestionFailure("Tiingo sent a Trading Day Ingestion cannot read") from error
