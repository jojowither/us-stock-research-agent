"""signals-catch-up: prices, announcements, transcripts, readings and the validation in one command
by hand, without Airflow. It ends with the time by which it has to be run again."""

import argparse
import asyncio
import math
import sys
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from datetime import time as clock_time

import httpx
import psycopg
from pydantic import ValidationError

from earnings_signals import call_ingestion, next_run, update, validation
from earnings_signals.call_ingestion import count_argument
from earnings_signals.calls import EASTERN
from earnings_signals.freshness import clocks, prices_due_until
from earnings_signals.next_run import Capacity
from earnings_signals.reading import Clock, Sleep
from earnings_signals.trading_calendar import is_trading_day
from earnings_signals.update import DEFAULT_READINGS, UpdateSettings
from stock_agent import answering, db, price_ingestion
from stock_agent.error_text import first_line
from stock_agent.ingestion import SEC_REQUEST_GAP
from stock_agent.passing import Failure
from stock_agent.price_ingestion import PricePlan, PriceRun
from stock_agent.settings import PriceIngestSettings, explain

COMMAND = "signals-catch-up"
# When Tiingo has published most closes of a day.
PRICES_PUBLISHED = clock_time(17, 30)
# Unpacked, estimated from the 98 histories stored on 2026-12-29: 240 bytes a Trading Day, about
# 5,000 of them in a whole history and 16 otherwise.
WHOLE_HISTORY_MB = 1.2
NEW_DAYS_MB = 0.004
# The clock is looked at again this often: a sleeping computer stops the wait, not the hour.
LOOK_EVERY_SECONDS = 60


class CatchUpSettings(UpdateSettings, PriceIngestSettings):
    """What all steps need together, so that all of it is checked before any of them."""


def main(
    argv: list[str] | None = None,
    *,
    prices_transport: httpx.BaseTransport | None = None,
    sec_transport: httpx.BaseTransport | None = None,
    sec_gap: float = SEC_REQUEST_GAP,
    calls_transport: httpx.BaseTransport | None = None,
    calls_gap: float = call_ingestion.REQUEST_GAP,
    sleep: Sleep = asyncio.sleep,
    wait: Callable[[float], None] = time.sleep,
    clock: Clock = lambda: datetime.now(UTC),
) -> int:
    """Run every step. Tests replace the outside services and the clock."""
    parser = argparse.ArgumentParser(
        prog=COMMAND,
        description="Bring the earnings signals up to date without Airflow: the daily backup, "
        "share prices, earnings announcements, transcripts and EPS results, readings, and the "
        "validation. It goes on where the last run stopped, a step that fails does not stop the "
        "others, and the last line says by when to run it again.",
    )
    parser.add_argument(
        "--limit",
        type=count_argument,
        default=DEFAULT_READINGS,
        metavar="N",
        help="read at most N calls, each with its release, which costs money; as in "
        "signals-update (default: %(default)s)",
    )
    parser.add_argument(
        "--wait",
        action="store_true",
        help="when Tiingo's hourly limit is reached, wait after the other steps until every "
        "Company has its prices; without it the output says how many are left",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="say what would be asked for, how long it would wait and what it would cost; asks no "
        "source and no model",
    )
    args = parser.parse_args(argv)
    dry_run: bool = args.dry_run
    started = clock()

    try:
        settings = CatchUpSettings()
        # Reads the service account's key file, if that is how the model is reached.
        answering.google_provider(settings)
    except ValidationError as error:
        for problem in error.errors():
            _complain(explain(problem))
        return 2
    except ValueError as error:
        _complain(error)
        return 2
    prepared, is_ready = update.prepare(settings, started, dry_run=dry_run, command=COMMAND)
    if not is_ready:
        return prepared

    def ingest_prices() -> PriceRun:
        return price_ingestion.ingest_prices(
            settings=settings, command=COMMAND, transport=prices_transport, clock=clock
        )

    codes = [prepared]
    prices = PriceRun(0)
    if dry_run:
        codes.append(_plan_prices(settings, clock(), will_wait=args.wait))
    elif _stored_tickers(settings):
        # On a first run there are none before the announcements.
        prices = ingest_prices()
    codes.append(
        update.run_steps(
            settings,
            started,
            limit=args.limit,
            dry_run=dry_run,
            command=COMMAND,
            sec_transport=sec_transport,
            sec_gap=sec_gap,
            calls_transport=calls_transport,
            calls_gap=calls_gap,
            sleep=sleep,
            clock=clock,
        )
    )
    if dry_run:
        print("Would validate the stored calls.")
    else:
        prices = _go_on_with_prices(settings, prices, ingest_prices, clock)
        validated = validation.main([])
        if args.wait and prices.again_at is not None:
            # The report is there already, should somebody break the wait off.
            prices, has_more = _wait_for_prices(prices, ingest_prices, clock, wait)
            if has_more:
                validated = validation.main([])
        codes += [validated, prices.exit_code]
        if prices.again_at is not None:
            _complain(
                f"{len(prices.left)} Companies may still lack prices, as Tiingo's hourly limit is "
                f"reached; run again after {clocks(prices.again_at)}, or with --wait"
            )
    codes.append(
        _say_when_to_run_again(
            settings, clock(), limit=args.limit, looked_since=None if dry_run else started
        )
    )
    # 2, a setup problem, wins over 1, a failed run.
    return max(codes)


def _go_on_with_prices(
    settings: CatchUpSettings, run: PriceRun, ingest_prices: Callable[[], PriceRun], clock: Clock
) -> PriceRun:
    """Return to the prices after the other steps, without waiting: when the hour of the limit has
    passed, or for the Companies these steps have stored. Returns the last run."""
    if run.again_at is not None:
        return ingest_prices() if run.again_at <= clock() else run
    return ingest_prices() if _stored_tickers(settings) - set(run.tickers) else run


def _wait_for_prices(
    run: PriceRun,
    ingest_prices: Callable[[], PriceRun],
    clock: Clock,
    wait: Callable[[float], None],
) -> tuple[PriceRun, bool]:
    """Wait at each hourly limit until every Company was served. Returns the last run, and whether
    any of them brought prices."""
    has_more = False
    while run.again_at is not None:
        print(
            f"Waiting until {clocks(run.again_at)} for the prices of {len(run.left)} Companies.",
            flush=True,
        )
        try:
            while (left := (run.again_at - clock()).total_seconds()) > 0:
                wait(min(left, LOOK_EVERY_SECONDS))
        except KeyboardInterrupt:
            break
        run = ingest_prices()
        has_more = has_more or run.served > 0
        if run.again_at is not None and not run.served:
            _complain(
                "Tiingo served no Company after the hour had passed; a month's limit may be "
                "reached, which the usage page of your Tiingo account shows"
            )
            break
    return run, has_more


def _stored_tickers(settings: CatchUpSettings) -> set[str]:
    """Empty when they cannot be read: every step says so itself."""
    try:
        with db.connect(settings.database_url) as conn:
            return {company.ticker for company in db.stored_companies(conn)}
    except db.DatabaseUnreachable, psycopg.Error:
        return set()


def _plan_prices(settings: CatchUpSettings, now: datetime, *, will_wait: bool) -> int:
    """Print what the prices would take. Returns the exit code."""
    try:
        until = _published_until(now)
        with db.connect(settings.database_url) as conn:
            plan = price_ingestion.plan_prices(conn, until, now)
    except (db.DatabaseUnreachable, Failure) as error:
        _complain(error)
        return 1
    except psycopg.Error as error:
        _complain(f"the database could not list the stored prices ({first_line(error)})")
        return 1
    print(_planned_prices(plan, until, will_wait=will_wait))
    return 0


def _planned_prices(plan: PricePlan, until: date, *, will_wait: bool) -> str:
    if not plan.behind:
        return (
            f"Every Company has its prices up to {until}: would ask Tiingo for "
            f"{price_ingestion.NO_NEWER_DAY_SHOWN_BY} of them, to see that there is no newer day."
        )
    size = plan.whole * WHOLE_HISTORY_MB + (plan.behind - plan.whole) * NEW_DAYS_MB
    line = (
        f"Would ask Tiingo for the prices of {plan.behind} Companies up to {until}, {plan.whole} "
        f"of them for the whole history: about {size:.1f} MB, and one more request of "
        f"{WHOLE_HISTORY_MB} MB for each that had a split, a dividend or a correction. "
        f"{plan.answered_now} requests are left this hour"
    )
    if not plan.hours:
        return f"{line}, so there would be no wait."
    hours = "an hour" if plan.hours == 1 else f"{plan.hours} hours"
    if will_wait:
        return f"{line}, so it would wait about {hours}."
    left = plan.behind - plan.answered_now
    return f"{line}, so {left} would be left; with --wait it would wait about {hours}."


def _published_until(now: datetime) -> date:
    """The newest Trading Day whose prices the source should have. Raises Failure outside the listed
    years."""
    eastern = now.astimezone(EASTERN)
    if eastern.time() >= PRICES_PUBLISHED and is_trading_day(eastern.date()):
        return eastern.date()
    return prices_due_until(now)


def _say_when_to_run_again(
    settings: CatchUpSettings, now: datetime, *, limit: int, looked_since: datetime | None
) -> int:
    """Print the last line. Returns the exit code."""
    daily = settings.alpha_vantage_daily_requests
    try:
        with db.connect(settings.database_url) as conn:
            capacity = Capacity(daily, call_ingestion.requests_today(conn, now), limit)
            parts = [next_run.run_again_by(next_run.find_open_calls(conn, now), now, capacity)]
            if left_out := next_run.not_covered(conn, looked_since):
                parts.append(next_run.describe_not_covered(left_out))
            missing = call_ingestion.count_missing(conn, now)
    except (db.DatabaseUnreachable, Failure) as error:
        _complain(f"by when to run again is not known: {error}")
        return 1
    except psycopg.Error as error:
        _complain(f"by when to run again is not known: the database failed ({first_line(error)})")
        return 1
    print(" ".join([*parts, _days_of_requests(missing, daily)]))
    return 0


def _days_of_requests(items: int, daily: int) -> str:
    if not items:
        return "No transcript or EPS result is due now."
    days = math.ceil(items / daily)
    return (
        f"{items} transcripts and EPS results are still to be fetched: {days} "
        f"{'day' if days == 1 else 'days'} of requests at {daily} a day."
    )


def _complain(problem: object) -> None:
    print(f"{COMMAND}: {problem}", file=sys.stderr)
