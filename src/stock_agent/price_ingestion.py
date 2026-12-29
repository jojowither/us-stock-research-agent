"""stock-ingest-prices: copy each stored Company's daily prices from Tiingo into Postgres. A Company
with stored prices is asked only for its newest days, and for the whole history when those no longer
agree with the stored ones."""

import argparse
import json
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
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

from earnings_signals.calls import eastern_date
from earnings_signals.trading_calendar import missing_trading_days
from stock_agent import db
from stock_agent.db import Company, DailyPrice, StoredHistory
from stock_agent.error_text import first_line
from stock_agent.facts import Ticker
from stock_agent.market_calendar import LISTED_FROM, is_market_closed
from stock_agent.passing import Failure, database_passes, status_passes
from stock_agent.price_checks import find_doubts, find_large_moves, find_swings, lost_days
from stock_agent.settings import PriceIngestSettings, explain

COMMAND = "stock-ingest-prices"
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

# The free plan's limits (ADR 0007). The source enforces them; these only say how long
# to wait and how near the month's limit is.
HOURLY_REQUESTS = 50
MONTHLY_BYTES = 1_000_000_000
AN_HOUR = timedelta(hours=1)
A_MONTH = timedelta(days=30)

# So many stored Trading Days are asked for again with the new ones. A split or a dividend restates
# all of them, and the source may do so some days late.
OVERLAP_DAYS = 15
# A correction older than the overlap shows only in the whole history. 84 days and not 90, since a
# weekend, holidays or a day at the hourly limit can come in between.
WHOLE_EVERY_DAYS = 84
# How soon a history with a missing or doubtful day is asked for whole again.
LOOK_AGAIN = timedelta(days=7)
# The source computes adjusted figures in floating point and rounds them. The smallest dividend,
# a cent on a share of 1,000 dollars, changes them a hundred times as much.
SAME_ADJUSTED = Decimal("1e-7")
# A warning about a day needs the days beside it.
WARN_CONTEXT = timedelta(days=15)

type Clock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(UTC)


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
    # Of the whole history, or only those added when `is_whole` is not set.
    trading_days: int
    newest: date
    is_whole: bool = True
    # What looks wrong in them, each in one line that starts with the ticker.
    warnings: tuple[str, ...] = ()

    def __str__(self) -> str:
        if self.is_whole:
            return f"{self.ticker}: stored the prices of {self.trading_days} Trading Days"
        if not self.trading_days:
            return f"{self.ticker}: no newer prices than those of {self.newest}"
        days = "Trading Day" if self.trading_days == 1 else "Trading Days"
        return f"{self.ticker}: added {self.trading_days} new {days}, up to {self.newest}"


@dataclass(frozen=True)
class PriceRun:
    """What one run over several Companies did."""

    exit_code: int
    # The Companies it was to go through.
    tickers: tuple[str, ...] = ()
    # How many of them were served.
    served: int = 0
    # Those the hourly limit left without an answer although they may lack a newer day...
    left: tuple[str, ...] = ()
    # ...and when the source should answer again. None when it refused nothing.
    again_at: datetime | None = None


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
        return self.seen >= NO_NEWER_DAY_SHOWN_BY and self._is_at_the_day(stored)

    def is_likely_reached_by(self, stored: StoredHistory) -> bool:
        """The same after a single Company without a later day: enough at the hourly limit, where
        being sure would cost another hour."""
        return self.seen > 0 and self._is_at_the_day(stored)

    def _is_at_the_day(self, stored: StoredHistory) -> bool:
        return stored.has_open_and_volume and stored.newest == self.day


def main(
    argv: list[str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    settings: PriceIngestSettings | None = None,
    clock: Clock = _utc_now,
) -> int:
    """Ingest the given Companies' prices. Tests and `stock-eval` serve Tiingo's answers
    through `transport`; `stock-eval` passes its own `settings`."""
    parser = argparse.ArgumentParser(
        prog=COMMAND,
        description="Copy the daily prices of already ingested Companies from Tiingo: the days "
        "since the newest stored one, or the whole history when the source restated it.",
    )
    parser.add_argument(
        "tickers",
        nargs="*",
        metavar="TICKER",
        help="Companies to ingest, already ingested by stock-ingest, each with its whole history "
        "(default: what all of them lack)",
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
            print(f"{COMMAND}: {explain(problem)}", file=sys.stderr)
        return 2
    run = ingest_prices(
        args.tickers,
        settings=settings,
        accept_lost_days=args.accept_lost_days,
        transport=transport,
        clock=clock,
    )
    if run.again_at is not None:
        command = " ".join([COMMAND, *(run.left if args.tickers else [])])
        print(
            f"{COMMAND}: Tiingo's hourly limit is reached with {len(run.left)} "
            f"Companies left; run `uv run {command}` again in an hour",
            file=sys.stderr,
        )
    return run.exit_code


def ingest_prices(
    named: Sequence[str] = (),
    *,
    settings: PriceIngestSettings,
    accept_lost_days: bool = False,
    command: str = COMMAND,
    transport: httpx.BaseTransport | None = None,
    clock: Clock = _utc_now,
) -> PriceRun:
    """Ingest the `named` Companies' whole histories, or without any what every stored Company
    lacks, until the source refuses more this hour. Prints what it did, failures under `command`'s
    name; the caller tells of the limit."""

    def complain(problem: object) -> None:
        print(f"{command}: {problem}", file=sys.stderr)

    try:
        conn = db.connect(settings.database_url)
    except db.DatabaseUnreachable as error:
        complain(error)
        return PriceRun(2)
    with conn, _tiingo(settings, transport, clock) as tiingo:
        try:
            db.apply_schema(conn)
        except psycopg.Error as error:
            complain(f"the database refused the schema ({first_line(error)})")
            return PriceRun(2)
        # Each Company is then committed as it is stored: a run can take hours to come back.
        conn.autocommit = True
        try:
            # In the order to ask: at the hourly limit, the next run starts with the rest.
            histories = [] if named else db.newest_trading_days(conn)
        except psycopg.Error as error:
            complain(f"the database could not list the stored Companies ({first_line(error)})")
            return PriceRun(2)
        stored = {history.ticker: history for history in histories}
        tickers = tuple(named or stored)
        if not tickers:
            complain(
                "no Companies are stored yet; ingest them with `uv run stock-ingest` first",
            )
            return PriceRun(1)
        latest = _LatestDay(
            max((history.newest for history in histories if history.newest), default=None)
        )
        failed = False
        served = up_to_date = 0
        left: tuple[str, ...] = ()
        again_at = None
        for index, ticker in enumerate(tickers):
            if not named and latest.is_reached_by(stored[ticker]):
                up_to_date += 1
                continue
            try:
                prices = _ingest_ticker(
                    tiingo, conn, ticker, whole=bool(named), accept_lost_days=accept_lost_days
                )
                print(prices)
                for warning in prices.warnings:
                    complain(warning)
                latest.fetched(prices.newest)
                served += 1
            except HourlyLimitReached:
                left = tuple(
                    other
                    for other in tickers[index:]
                    if named or not latest.is_likely_reached_by(stored[other])
                )
                break
            except PriceIngestionFailure as error:
                complain(error)
                failed = True
        try:
            if left:
                again_at = _served_again_at(conn, clock())
            a_month_ago = clock() - A_MONTH
            in_a_month = db.price_bytes_since(conn, a_month_ago)
            first = db.first_price_request(conn)
        except psycopg.Error as error:
            complain(f"the database could not sum up the requests ({first_line(error)})")
            failed = True
            again_at = clock() + AN_HOUR if left else None
        else:
            print(
                f"Tiingo sent {_megabytes(tiingo.received)} MB in this run and "
                f"{_megabytes(in_a_month)} MB {_since(first, a_month_ago)}, of "
                f"{MONTHLY_BYTES // 10**6} MB a month"
            )
        if up_to_date:
            print(f"{up_to_date} Companies already had the prices up to {latest.day}")
    return PriceRun(1 if failed or left else 0, tickers, served, left, again_at)


def _since(first: datetime | None, a_month_ago: datetime) -> str:
    if first is None or first <= a_month_ago:
        return "in the last 30 days"
    return f"since {eastern_date(first)}, when counting began"


def _megabytes(count: int) -> str:
    return f"{count / 10**6:.1f}"


def _served_again_at(conn: psycopg.Connection, now: datetime) -> datetime:
    """When a source that refuses requests at `now` answers again: once the oldest of the last
    HOURLY_REQUESTS is an hour old, whichever process made them. When fewer are known, others
    were made elsewhere, so only a whole hour is certain to be enough."""
    made = db.price_requests_since(conn, now - AN_HOUR)
    return (made[HOURLY_REQUESTS - 1] if len(made) >= HOURLY_REQUESTS else now) + AN_HOUR


@dataclass(frozen=True)
class PricePlan:
    """What a run would ask for."""

    # Companies without the prices of the day asked about.
    behind: int
    # Those of them whose whole history is due.
    whole: int
    # Requests the source still answers this hour, by those logged.
    answered_now: int

    @property
    def hours(self) -> int:
        """How many times the run has to wait for an hour."""
        return max(0, -(-(self.behind - self.answered_now) // HOURLY_REQUESTS))


def plan_prices(conn: psycopg.Connection, until: date, now: datetime) -> PricePlan:
    """What is missing up to `until`, from what is stored alone. Raises psycopg.Error."""
    if not (logged := db.has_price_requests(conn)):
        made = []
    else:
        made = db.price_requests_since(conn, now - AN_HOUR)
    behind = whole = 0
    ciks = {company.ticker: company.cik for company in db.stored_companies(conn)}
    for history in db.newest_trading_days(conn):
        if history.newest is not None and history.newest >= until:
            continue
        behind += 1
        cik = ciks[history.ticker]
        known = db.whole_history(conn, cik) if logged else db.WholeHistory(None, None)
        whole += _overlap_start(conn, cik, known, now) is None
    return PricePlan(behind, whole, max(0, HOURLY_REQUESTS - len(made)))


def ingest_company(
    ticker: str,
    *,
    transport: httpx.BaseTransport | None = None,
    settings: PriceIngestSettings | None = None,
    clock: Clock = _utc_now,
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
    with conn, _tiingo(settings, transport, clock) as tiingo:
        # A request stays logged when what follows it fails.
        conn.autocommit = True
        prices = _ingest_ticker(tiingo, conn, ticker)
        return "\n".join([str(prices), *prices.warnings])


def _ingest_ticker(
    tiingo: _Tiingo,
    conn: psycopg.Connection,
    ticker: str,
    *,
    whole: bool = False,
    accept_lost_days: bool = False,
) -> StoredPrices:
    """Ingest one Company's prices, with `whole` its whole history whatever is stored. Raises
    PriceIngestionFailure, whose message starts with the ticker."""
    try:
        valid = TICKER.validate_python(ticker)
    except ValidationError:
        raise PriceIngestionFailure(f"{ticker}: not a ticker") from None
    try:
        company = _stored_company(conn, valid)
        if company is not None:
            added = None if whole else _ingest_new_days(tiingo, conn, company)
            return added or _ingest_history(
                tiingo, conn, company, accept_lost_days=accept_lost_days
            )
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


@contextmanager
def _database(what: str) -> Iterator[None]:
    """Turn a database error into a PriceIngestionFailure that says what was refused."""
    try:
        yield
    except psycopg.Error as error:
        raise PriceIngestionFailure(
            f"the database {what} ({first_line(error)})", passing=database_passes(error)
        ) from error


def _ingest_new_days(
    tiingo: _Tiingo, conn: psycopg.Connection, company: Company
) -> StoredPrices | None:
    """Add the days since the newest stored one. None, with nothing changed, when the whole history
    is needed. Raises PriceIngestionFailure."""
    with _database("could not read its prices"):
        known = db.whole_history(conn, company.cik)
        start = _overlap_start(conn, company.cik, known, tiingo.clock())
    if start is None:
        return None
    _, sent = tiingo.ask(conn, company, start)
    with _database("refused its prices"), conn.transaction():
        # Compared only now: another process may have stored other prices since the request.
        db.lock_prices(conn, company.cik)
        stored = db.prices_since(conn, company.cik, start)
        overlap, new = sent[: len(stored)], sent[len(stored) :]
        if not stored or not _agree(stored, overlap):
            return None
        newest = overlap[-1]
        if newest.volume is not None and newest.volume != stored[-1].volume:
            db.correct_volume(conn, company.cik, newest)
        db.add_share_prices(conn, company.cik, new)
        prices = db.prices_since(conn, company.cik, WARN_FROM - WARN_CONTEXT)
    return StoredPrices(
        company.ticker,
        len(new),
        sent[-1].trading_day,
        is_whole=False,
        warnings=_warnings(company.ticker, prices),
    )


def _overlap_start(
    conn: psycopg.Connection, cik: int, known: db.WholeHistory, now: datetime
) -> date | None:
    """The day to ask from, or None when the whole history is due."""
    overlap = db.newest_prices(conn, cik, OVERLAP_DAYS)
    # A history so short costs little, and may itself have been cut short.
    if len(overlap) < OVERLAP_DAYS or _is_reload_due(cik, known, now.date()):
        return None
    if known.stored_at is None or now - known.stored_at >= LOOK_AGAIN:
        prices = db.prices_since(conn, cik, WARN_FROM - WARN_CONTEXT)
        if _doubtful(prices) or _missing(prices):
            return None
    return overlap[0].trading_day


def _is_reload_due(cik: int, known: db.WholeHistory, today: date) -> bool:
    """Whether a reload day has come since the whole history was stored. Each Company has days of
    its own by its CIK, so that reloads never gather on one, also after many were stored at once."""
    since = known.stored_at or known.first_request_at
    if since is None:
        return False
    reload_day = today - timedelta(days=(today.toordinal() + cik) % WHOLE_EVERY_DAYS)
    return since.date() < reload_day


def _agree(stored: Sequence[DailyPrice], sent: Sequence[DailyPrice]) -> bool:
    """Whether the source still gives the stored prices, all but the volume of the newest day: it is
    counted for hours after the close, and says nothing about the days before."""
    if len(stored) != len(sent):
        return False
    newest = stored[-1].trading_day
    return all(
        (ours.trading_day, ours.share_price, ours.split_factor)
        == (theirs.trading_day, theirs.share_price, theirs.split_factor)
        and _is_same_adjusted(ours.adjusted_close, theirs.adjusted_close)
        and _is_same_adjusted(ours.adjusted_open, theirs.adjusted_open)
        and (ours.volume == theirs.volume or ours.trading_day == newest)
        for ours, theirs in zip(stored, sent, strict=True)
    )


def _is_same_adjusted(ours: Decimal | None, theirs: Decimal | None) -> bool:
    if ours is None or theirs is None:
        return ours is theirs
    return abs(ours - theirs) <= SAME_ADJUSTED * abs(ours)


def _ingest_history(
    tiingo: _Tiingo, conn: psycopg.Connection, company: Company, *, accept_lost_days: bool
) -> StoredPrices:
    """Replace the Company's stored prices with Tiingo's full history. Raises
    PriceIngestionFailure, also when that would lose stored days: a full history never gets
    shorter, so the answer is cut short or has a gap."""
    request, prices = tiingo.ask(conn, company, None)
    if not prices:
        raise PriceIngestionFailure("Tiingo has no prices for it")
    with _database("refused its prices"), conn.transaction():
        db.lock_prices(conn, company.cik)
        stored = db.price_days(conn, company.cik)
        lost = lost_days(stored, [price.trading_day for price in prices])
        if lost is not None and not accept_lost_days:
            raise PriceIngestionFailure(
                f"Tiingo's new history lacks {lost} (to store it anyway, run `uv run "
                f"stock-ingest-prices {company.ticker} {ACCEPT_LOST_DAYS}`)"
            )
        db.save_share_prices(conn, company.cik, prices)
        db.mark_history_replaced(conn, request)
    return StoredPrices(
        company.ticker,
        len(prices),
        prices[-1].trading_day,
        warnings=_warnings(company.ticker, prices),
    )


def _doubtful(prices: Sequence[DailyPrice]) -> list[date]:
    """The days since WARN_FROM whose Adjusted Close looks wrong."""
    doubts = find_doubts(prices)
    return sorted(day for day in doubts.days | doubts.breaks if day >= WARN_FROM)


def _missing(prices: Sequence[DailyPrice]) -> list[date]:
    """The listed Trading Days up to the newest price that have none."""
    # A price of zero counts as none.
    priced = [price.trading_day for price in prices if price.adjusted_close > 0]
    return missing_trading_days(priced, prices[-1].trading_day) if prices else []


def _warnings(ticker: str, prices: list[DailyPrice]) -> tuple[str, ...]:
    """What looks wrong in the prices since WARN_FROM. They are stored all the same: a real price
    can look odd, and whatever uses one checks it again. `prices` are oldest first."""
    doubtful, missing = _doubtful(prices), _missing(prices)
    swings = sorted(day for day in find_swings(prices) if day >= WARN_FROM and day not in doubtful)
    large = sorted(
        day
        for day in find_large_moves(prices)
        if day >= WARN_FROM and day not in {*doubtful, *swings}
    )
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


class _Tiingo:
    """Tiingo's end-of-day prices, with a log of what was asked of it."""

    def __init__(self, http: httpx.Client, clock: Clock) -> None:
        self.http = http
        self.clock = clock
        # In bytes, by this object alone.
        self.received = 0

    def ask(
        self, conn: psycopg.Connection, company: Company, start: date | None
    ) -> tuple[int, list[DailyPrice]]:
        """The id of the logged request, and the Company's Trading Days from `start` on, or all of
        them; oldest first. Raises PriceIngestionFailure."""
        asked_at = self.clock()
        # Tiingo writes a share class with a hyphen (BRK-B), since a dot would read as a file
        # extension in its URLs.
        url = PRICES_URL.format(ticker=company.ticker.replace(".", "-"))
        try:
            response = self.http.get(
                url, params={"startDate": HISTORY_START if start is None else str(start)}
            )
        except httpx.TransportError as error:
            raise PriceIngestionFailure(
                f"could not reach Tiingo ({error})", passing=True
            ) from error
        limited = response.status_code == httpx.codes.TOO_MANY_REQUESTS
        # Unpacked, so at least what the source counts.
        size = len(response.content)
        self.received += size
        with _database("could not log a request"):
            request = db.log_price_request(conn, company.cik, asked_at, refused=limited, size=size)
        if not response.is_success:
            failure = HourlyLimitReached if limited else PriceIngestionFailure
            raise failure(
                f"Tiingo answered {response.status_code} {response.reason_phrase}",
                passing=status_passes(response.status_code),
            )
        return request, _daily_prices(response.content)


@contextmanager
def _tiingo(
    settings: PriceIngestSettings, transport: httpx.BaseTransport | None, clock: Clock
) -> Iterator[_Tiingo]:
    headers = {"Authorization": f"Token {settings.tiingo_api_key.get_secret_value()}"}
    with httpx.Client(headers=headers, transport=transport, timeout=30) as http:
        yield _Tiingo(http, clock)


def _daily_prices(content: bytes) -> list[DailyPrice]:
    """The Trading Days in one of Tiingo's answers, oldest first."""
    try:
        # Decimal, so a price is stored exactly as Tiingo wrote it.
        body = json.loads(content, parse_float=Decimal)
    except ValueError as error:  # json.JSONDecodeError, e.g. an HTML error page.
        raise PriceIngestionFailure("Tiingo answered with something other than JSON") from error
    try:
        days = TIINGO_DAYS.validate_python(body)
    except ValidationError as error:
        raise PriceIngestionFailure("Tiingo sent a Trading Day Ingestion cannot read") from error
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
    return sorted(prices, key=lambda price: price.trading_day)
