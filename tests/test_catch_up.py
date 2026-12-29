"""Seam: signals-catch-up against a fake Tiingo, SEC, Alpha Vantage and Gemini. Every Company's
prices, words and numbers are made up."""

# The imported fixtures are used by name only.
# ruff: noqa: F401, F811

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

import httpx
import psycopg
import pytest
from conftest import tiingo_day
from psycopg.types.json import Jsonb
from pydantic_ai.models.function import FunctionModel
from test_announcement_ingestion import AMD, NVDA, sec
from test_call_ingestion import source
from test_update import NOW, _rows, backup_name, backups, gemini, reading_times, release_gemini

from earnings_signals import catch_up, next_run, store, update, validation
from earnings_signals.checks import increment_of
from earnings_signals.reading import reader
from earnings_signals.release_reader import release_reader
from stock_agent import db
from stock_agent.ingestion import COMPANY_TICKERS_URL
from stock_agent.price_ingestion import HOURLY_REQUESTS

# NOW is Tuesday 2026-11-17, 21:20 in New York.
DAYS = ["2026-11-13", "2026-11-16", "2026-11-17"]


class Clock:
    """Stands still but for `wait`, and for `after_wait`, which then runs once."""

    def __init__(self) -> None:
        self.now = NOW
        self.waited = 0.0
        self.after_wait: Callable[[], None] = lambda: None

    def __call__(self) -> datetime:
        return self.now

    def wait(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)
        self.waited += seconds
        if self.waited > 24 * 3600:
            raise AssertionError("it waits for ever")
        self.after_wait()


@pytest.fixture
def clock() -> Clock:
    return Clock()


class Tiingo:
    """The tests' Tiingo with a number of requests it still answers; None is any number."""

    def __init__(self, served: httpx.MockTransport) -> None:
        self.served = served
        self.left: int | None = None
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.left == 0:
            return httpx.Response(429)
        if self.left is not None:
            self.left -= 1
        self.asked.append(request.url.path.split("/")[3])
        return self.served.handle_request(request)


@pytest.fixture
def prices(tiingo, tiingo_prices) -> Tiingo:
    for ticker in ("NVDA", "AMD"):
        tiingo_prices[ticker] = [tiingo_day(day, 100.0, 100.0) for day in DAYS]
    return Tiingo(tiingo)


@pytest.fixture
def groups() -> dict[str, list[str]]:
    return {"validation": ["NVDA", "AMD"], "watch": []}


@pytest.fixture
def run(
    empty_database, prices, sec, source, gemini, release_gemini, backups, clock, groups, monkeypatch
):
    """Run the command with only the Companies of `groups`."""
    listed = groups
    for module in ("announcement_ingestion", "call_ingestion", "freshness", "update", "next_run"):
        monkeypatch.setattr(f"earnings_signals.{module}.companies", listed.__getitem__)
    monkeypatch.setattr(validation, "_now", clock)
    sec.add_company(AMD, "AMD")
    sec.add_filing(AMD, "10-Q", "2026-08-05", report="2026-06-30")

    async def sleep(seconds: float) -> None: ...

    def run(*argv: str) -> int:
        (backups / backup_name(clock.now)).write_bytes(b"old")
        source.new_run()
        with (
            reader.override(model=FunctionModel(gemini.respond)),
            release_reader.override(model=FunctionModel(release_gemini.respond)),
        ):
            return catch_up.main(
                list(argv),
                prices_transport=httpx.MockTransport(prices),
                sec_transport=httpx.MockTransport(sec),
                sec_gap=0,
                calls_transport=source,
                calls_gap=0,
                sleep=sleep,
                wait=clock.wait,
                clock=clock,
            )

    return run


@pytest.fixture
def stored(run, prices, capsys):
    """A first run is done, and a day has passed."""
    assert run() == 0
    prices.asked.clear()
    capsys.readouterr()


def reports(database: str) -> int:
    with psycopg.connect(database) as conn:
        rows = conn.execute("SELECT count(*) FROM earnings.validation_reports").fetchall()
    return rows[0][0]


def a_day_later(clock: Clock, tiingo_prices: dict[str, list[dict]]) -> None:
    clock.now += timedelta(days=1)
    for days in tiingo_prices.values():
        days.append(tiingo_day("2026-11-18", 101.0, 101.0))


LAST_LINE = (
    # AMD's last quarter is dated 5 August, so the next call can come at any moment, and none is
    # known that the Stopping Rule counts.
    "Run again by 2026-11-18 16:00 US Eastern (2026-11-19 05:00 Taiwan): then AMD 2026Q3 (not "
    "announced yet) is no longer In Time. For the Stopping Rule, run again by 2026-11-24 21:20 US "
    "Eastern (2026-11-25 10:20 Taiwan): calls are expected, and one can come earlier than "
    "estimated. "
)


def test_a_first_run_does_everything_and_says_when_to_run_again(
    run, prices, empty_database, capsys
):
    """It also fetches the prices of the Companies its announcements step has just stored."""
    assert run() == 0

    assert sorted(prices.asked) == ["AMD", "NVDA"]
    assert "2027Q3" in reading_times(empty_database)
    captured = capsys.readouterr()
    assert captured.err == ""
    lines = captured.out.splitlines()
    assert "NVDA 2027Q3: read in time; transcript found within 5 hours" in lines
    assert "NVDA: stored the prices of 3 Trading Days" in lines
    assert lines[-1].startswith("Run again by ")


def test_the_steps_come_in_order_and_the_next_run_goes_on(
    run, stored, prices, clock, tiingo_prices, empty_database, capsys
):
    a_day_later(clock, tiingo_prices)
    made = reports(empty_database)

    assert run() == 0

    lines = capsys.readouterr().out.splitlines()
    order = [
        next(i for i, line in enumerate(lines) if text in line)
        for text in ("Tiingo sent ", "NVDA: ", "nothing to fetch", "No calls to read", "Spread:")
    ]
    assert order[0] < order[2] < order[3] < order[4]
    assert reports(empty_database) == made + 1


def test_the_last_line_names_each_deadline_and_what_is_still_to_be_fetched(run, capsys):
    assert run() == 0

    assert capsys.readouterr().out.splitlines()[-1] == (
        LAST_LINE + "No transcript or EPS result is due now."
    )


def test_once_the_score_is_judged_no_call_can_be_lost_for_the_rule(
    run, stored, empty_database, capsys
):
    with psycopg.connect(empty_database) as conn:
        card = {
            "decision": "retire",
            "decided_on": "2026-11-17",
            "decided_by": increment_of([]).model_dump(),
        }
        conn.execute(
            "INSERT INTO earnings.validation_reports VALUES (%s, %s)",
            (NOW + timedelta(hours=1), Jsonb({"card": card})),
        )

    assert run("--dry-run") == 0

    last = capsys.readouterr().out.splitlines()[-1]
    assert "In Time" in last
    assert "Stopping Rule" not in last


def last_line(capsys) -> str:
    return capsys.readouterr().out.splitlines()[-1]


def test_a_coming_call_of_the_watch_group_has_the_first_date_alone(
    run, groups, empty_database, clock, capsys
):
    groups |= {"validation": ["NVDA"], "watch": ["AMD"]}

    assert run() == 0

    said = last_line(capsys)
    assert "2026-11-18 16:00 US Eastern" in said
    assert "then AMD 2026Q3 (not announced yet) is no longer In Time" in said
    with db.connect(empty_database) as conn:
        found = {c.ticker: c.for_the_rule for c in next_run.find_open_calls(conn, clock.now)}
    assert found == {"NVDA": True, "AMD": False}


def test_a_company_without_an_announcement_or_a_look_that_worked_is_named(
    run, stored, sec, clock, groups, capsys
):
    groups["watch"].append("OKLO")
    assert run("--dry-run") == 0
    assert (
        "Not covered, for want of an announcement or of a look at the SEC that worked: OKLO."
    ) in last_line(capsys)

    clock.now += timedelta(days=1)
    sec.serve(COMPANY_TICKERS_URL, "down", status=503)
    assert run() == 1
    assert "that worked: NVDA, AMD, OKLO." in last_line(capsys)


def test_a_coming_call_counts_from_the_last_look_that_worked(run, stored, clock, capsys):
    # The look was on Tuesday evening: a call announced since is In Time only until Wednesday.
    clock.now = datetime(2026, 11, 18, 15, tzinfo=UTC)

    assert run("--dry-run") == 0

    assert "Run again by 2026-11-18 16:00 US Eastern" in last_line(capsys)


def test_what_the_runs_can_still_do_is_taken_from_the_database_and_the_options(
    run, monkeypatch, empty_database, clock, capsys
):
    passed_on = []
    real = next_run.run_again_by
    monkeypatch.setattr(
        next_run, "run_again_by", lambda *given: passed_on.append(given) or real(*given)
    )
    monkeypatch.setenv("ALPHA_VANTAGE_DAILY_REQUESTS", "1")

    assert run("--limit", "7") == 0

    [(calls, now, capacity)] = passed_on
    assert (now, capacity) == (clock.now, next_run.Capacity(daily=1, used_today=1, readings=7))
    # The one request brought NVDA's newest transcript or the one it is read against.
    to_fetch = {(call.ticker, call.fiscal_quarter): call.to_fetch for call in calls}
    with db.connect(empty_database) as conn:
        asked = set(store.transcript_checks(conn, "NVDA"))
    assert len(asked) == 1
    assert set(to_fetch["NVDA", "2027Q3"]) == {"2027Q2", "2027Q3"} - asked


def test_the_days_of_requests_go_by_the_daily_limit_that_is_set(run, monkeypatch, source, capsys):
    monkeypatch.setenv("ALPHA_VANTAGE_DAILY_REQUESTS", "2")

    assert run() == 0

    assert len(source.asked) == 2
    captured = capsys.readouterr().out
    assert "3 requests remain, about 2 days at 2 a day" in captured
    assert captured.splitlines()[-1].endswith(
        "3 transcripts and EPS results are still to be fetched: 2 days of requests at 2 a day."
    )


def test_at_the_hourly_limit_the_other_steps_run_and_it_says_who_is_left(
    run, stored, prices, clock, tiingo_prices, empty_database, capsys
):
    a_day_later(clock, tiingo_prices)
    prices.left = 1
    made = reports(empty_database)

    assert run() == 1

    captured = capsys.readouterr()
    assert captured.err == (
        "signals-catch-up: 1 Companies may still lack prices, as Tiingo's hourly limit is reached; "
        "run again after 2026-11-18 22:20 US Eastern (2026-11-19 11:20 Taiwan), or with --wait\n"
    )
    assert "No calls to read." in captured.out
    assert reports(empty_database) == made + 1
    assert captured.out.splitlines()[-1].startswith("Run again by ")
    assert clock.waited == 0


def test_it_returns_to_the_prices_when_the_hour_passed_during_the_other_steps(
    run, stored, prices, clock, tiingo_prices, monkeypatch, capsys
):
    a_day_later(clock, tiingo_prices)
    prices.left = 1
    steps = update.run_steps

    def slow_steps(*args, **options) -> int:
        code = steps(*args, **options)
        clock.now += timedelta(hours=1)
        prices.left = None
        return code

    monkeypatch.setattr(update, "run_steps", slow_steps)

    assert run() == 0

    assert capsys.readouterr().err == ""
    assert clock.waited == 0


def test_with_wait_it_stays_until_every_company_has_its_prices(
    run, stored, prices, clock, tiingo_prices, empty_database, capsys
):
    a_day_later(clock, tiingo_prices)
    prices.left = 1
    clock.after_wait = lambda: setattr(prices, "left", 1 if clock.waited >= 3600 else 0)
    made = reports(empty_database)

    assert run("--wait") == 0

    assert clock.waited == 3600
    captured = capsys.readouterr()
    assert captured.err == ""
    assert (
        "Waiting until 2026-11-18 22:20 US Eastern (2026-11-19 11:20 Taiwan) for the prices of 1 "
        "Companies."
    ) in captured.out
    with db.connect(empty_database) as conn:
        assert {h.newest for h in db.newest_trading_days(conn)} == {date(2026, 11, 18)}
    # Once before the wait and once with the prices it brought.
    assert reports(empty_database) == made + 2


def test_the_wait_goes_by_the_requests_of_every_process(
    run, stored, prices, clock, tiingo_prices, empty_database, capsys
):
    a_day_later(clock, tiingo_prices)
    prices.left = 1
    with db.connect(empty_database) as conn:
        # As a scheduled run made them, spread over the last 50 minutes; one was refused.
        for minutes in range(1, HOURLY_REQUESTS):
            asked_at = clock.now - timedelta(minutes=minutes + 1)
            db.log_price_request(conn, NVDA, asked_at, refused=False, size=1)
        db.log_price_request(conn, NVDA, clock.now, refused=True, size=1)

    assert run() == 1

    # With this run's own request 50 are known: the oldest is an hour old in ten minutes.
    assert "run again after 2026-11-18 21:30 US Eastern" in capsys.readouterr().err


def test_a_source_that_refuses_after_the_hour_too_ends_the_wait(
    run, stored, prices, clock, tiingo_prices, capsys
):
    """As it would for the rest of a month whose limit is reached."""
    a_day_later(clock, tiingo_prices)
    prices.left = 0

    assert run("--wait") == 1

    assert clock.waited == 3600
    assert "a month's limit may be reached" in capsys.readouterr().err


def test_a_wait_can_be_broken_off(run, stored, prices, clock, tiingo_prices, capsys):
    a_day_later(clock, tiingo_prices)
    prices.left = 0

    def interrupted() -> None:
        raise KeyboardInterrupt

    clock.after_wait = interrupted

    assert run("--wait") == 1

    captured = capsys.readouterr()
    assert "2 Companies may still lack prices" in captured.err
    assert captured.out.splitlines()[-1].startswith("Run again by ")


def test_a_step_that_fails_does_not_stop_the_others(
    run, stored, prices, sec, clock, tiingo_prices, empty_database, capsys
):
    del tiingo_prices["AMD"]
    a_day_later(clock, tiingo_prices)
    sec.serve(COMPANY_TICKERS_URL, "down", status=503)
    made = reports(empty_database)

    assert run() == 1

    captured = capsys.readouterr()
    assert [line.split(":")[0] for line in captured.err.splitlines()] == ["signals-catch-up"] * 2
    assert "AMD: Tiingo answered 404" in captured.err
    assert "NVDA: stored the prices of 4 Trading Days" in captured.out
    assert reports(empty_database) == made + 1
    assert captured.out.splitlines()[-1].startswith("Run again by ")


def test_while_another_run_reads_calls_only_the_other_steps_are_done(
    run, stored, clock, tiingo_prices, sec, empty_database, capsys
):
    a_day_later(clock, tiingo_prices)
    sec.requests.clear()
    made = reports(empty_database)

    with db.only_one(empty_database, "readings", wait=False):
        assert run() == 1

    assert sec.requests == []
    captured = capsys.readouterr()
    assert captured.err == (
        "signals-catch-up: another run is reading calls now; run again when it is done\n"
    )
    assert "NVDA: stored the prices of 4 Trading Days" in captured.out
    assert reports(empty_database) == made + 1


def test_a_dry_run_asks_nothing_changes_nothing_and_says_what_a_run_would_take(
    run, stored, prices, sec, source, clock, tiingo_prices, empty_database, monkeypatch, capsys
):
    a_day_later(clock, tiingo_prices)
    sec.requests.clear()
    with db.connect(empty_database) as conn:
        for _ in range(HOURLY_REQUESTS - 1):
            db.log_price_request(conn, NVDA, clock.now, refused=False, size=1)
    before = _rows(empty_database)
    read_only = f"{empty_database}?options=-c%20default_transaction_read_only%3Don"
    monkeypatch.setenv("DATABASE_URL", read_only)

    assert run("--dry-run") == 0

    assert (prices.asked, sec.requests, source.asked) == ([], [], [])
    assert _rows(empty_database) == before
    captured = capsys.readouterr()
    assert captured.err == ""
    assert (
        "Would ask Tiingo for the prices of 2 Companies up to 2026-11-18, 2 of them for the whole "
        "history: about 2.4 MB, and one more request of 1.2 MB for each that had a split, a "
        "dividend or a correction. 1 requests are left this hour, so 1 would be left; with --wait "
        "it would wait about an hour."
    ) in captured.out.splitlines()
    assert "Would validate the stored calls." in captured.out
    assert captured.out.splitlines()[-1].startswith("Run again by ")

    assert run("--dry-run", "--wait") == 0
    assert "so it would wait about an hour." in capsys.readouterr().out


def test_a_dry_run_with_every_price_stored_says_so_also_before_this_versions_table(
    run, stored, clock, empty_database, capsys
):
    # The next morning in New York: that day's prices are not there yet.
    clock.now = datetime(2026, 11, 18, 15, tzinfo=UTC)
    with psycopg.connect(empty_database) as conn:
        conn.execute("DROP TABLE price_requests")

    assert run("--dry-run") == 0

    assert (
        "Every Company has its prices up to 2026-11-17: would ask Tiingo for 3 of them, to see "
        "that there is no newer day."
    ) in capsys.readouterr().out.splitlines()


def test_every_setting_is_checked_before_the_first_request(
    run, prices, sec, source, monkeypatch, capsys
):
    monkeypatch.delenv("TIINGO_API_KEY")
    monkeypatch.setenv("ALPHA_VANTAGE_DAILY_REQUESTS", "0")

    assert run() == 2

    lines = capsys.readouterr().err.splitlines()
    assert sorted(line.split()[1].rstrip(":") for line in lines) == [
        "ALPHA_VANTAGE_DAILY_REQUESTS",
        "TIINGO_API_KEY",
    ]
    assert (prices.asked, sec.requests, source.asked) == ([], [], [])


def test_an_unreachable_database_ends_the_run_in_one_line(run, prices, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@localhost:1/stock")

    assert run() == 2

    err = capsys.readouterr().err
    assert "signals-catch-up: cannot connect to the database at localhost:1 (" in err
    assert "secret" not in err
    assert prices.asked == []
