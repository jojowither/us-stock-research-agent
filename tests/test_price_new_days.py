"""Seam: price Ingestion of a Company with stored prices: which days it asks Tiingo for, and what is
stored when the source restated, corrected or lost something. Every price is made up."""

import threading
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise

import httpx
import pytest
from conftest import tiingo_day

from stock_agent import db, price_ingestion
from stock_agent.db import DailyPrice
from stock_agent.market_calendar import is_market_closed

# Thursday 2026-12-24, 20:00 in New York.
NOW = datetime(2026, 12, 25, 1, 0, tzinfo=UTC)
NEWEST = date(2026, 12, 23)


def trading_days(count: int, until: date) -> list[date]:
    days: list[date] = []
    while len(days) < count:
        if not is_market_closed(until):
            days.insert(0, until)
        until -= timedelta(days=1)
    return days


def history(count: int = 40, until: date = NEWEST) -> list[dict]:
    """Closes of 100, 101 and so on, with an Adjusted Close a tenth lower."""
    return [
        tiingo_day(str(day), 100.0 + n, 90.0 + n)
        for n, day in enumerate(trading_days(count, until))
    ]


def on(days: list[dict], day: str) -> dict:
    [found] = [one for one in days if one["date"].startswith(day)]
    return found


CHRISTMAS_EVE = tiingo_day("2026-12-24", 140.0, 140.0)


@pytest.fixture
def source(ingest, tiingo, tiingo_prices) -> list[dict]:
    """Tiingo's days of AAPL, whose 40 days up to 23 December are stored."""
    assert ingest("AAPL") == 0
    tiingo_prices["AAPL"] = history()
    price_ingestion.ingest_company("AAPL", transport=tiingo, clock=lambda: NOW - timedelta(days=1))
    tiingo.requests.clear()
    return tiingo_prices["AAPL"]


@pytest.fixture
def run(tiingo):
    def run(now: datetime = NOW) -> str:
        return price_ingestion.ingest_company("AAPL", transport=tiingo, clock=lambda: now)

    return run


def starts(tiingo) -> list[str]:
    """The first day of each request since the last call."""
    asked = [request.url.params["startDate"] for request in tiingo.requests]
    tiingo.requests.clear()
    return asked


def stored(database: str) -> list[DailyPrice]:
    with db.connect(database) as conn:
        company = db.find_company(conn, "AAPL")
        assert company is not None
        return db.prices_since(conn, company.cik, date(1900, 1, 1))


def as_stored(days: list[dict]) -> list[DailyPrice]:
    return [
        DailyPrice(
            date.fromisoformat(day["date"][:10]),
            Decimal(str(day["close"])),
            Decimal(str(day["adjClose"])),
            Decimal(str(day["adjOpen"])),
            day["volume"],
            None if day["splitFactor"] == 1 else Decimal(str(day["splitFactor"])),
        )
        for day in days
    ]


WHOLE = "1900-01-01"
# The 15th Trading Day back from 23 December, over Thanksgiving's week.
OVERLAP = "2026-12-03"


def test_only_the_days_from_the_overlap_on_are_asked_for_and_the_new_ones_added(
    source, run, tiingo, empty_database
):
    source.append(dict(CHRISTMAS_EVE))

    assert run() == "AAPL: added 1 new Trading Day, up to 2026-12-24"

    assert starts(tiingo) == [OVERLAP]
    assert stored(empty_database) == as_stored(source)


def test_without_a_newer_day_nothing_changes(source, run, tiingo, empty_database):
    assert run() == "AAPL: no newer prices than those of 2026-12-23"

    assert starts(tiingo) == [OVERLAP]
    assert stored(empty_database) == as_stored(source)


def _dividend(days: list[dict]) -> None:
    """Every day before it is restated by the same share."""
    for day in days:
        day["adjClose"], day["adjOpen"] = day["adjClose"] * 0.9995, day["adjOpen"] * 0.9995
    days.append(dict(CHRISTMAS_EVE))


def _split(days: list[dict]) -> None:
    for day in days:
        day["adjClose"], day["adjOpen"] = day["adjClose"] / 2, day["adjOpen"] / 2
    days.append(tiingo_day("2026-12-24", 70.0, 70.0) | {"splitFactor": 2.0})


def _corrected(field: str):
    def correct(days: list[dict]) -> None:
        on(days, "2026-12-15")[field] += 0.5 if field != "volume" else 7

    correct.__name__ = f"corrected_{field}"
    return correct


def _split_named_late(days: list[dict]) -> None:
    on(days, "2026-12-15")["splitFactor"] = 2.0


@pytest.mark.parametrize(
    "change",
    [
        _dividend,
        _split,
        _split_named_late,
        *map(_corrected, ["close", "adjClose", "adjOpen", "volume"]),
    ],
    ids=lambda change: change.__name__,
)
def test_an_overlap_that_differs_replaces_the_whole_history(
    source, run, tiingo, empty_database, change
):
    change(source)

    assert run().splitlines()[0] == f"AAPL: stored the prices of {len(source)} Trading Days"

    assert starts(tiingo) == [OVERLAP, WHOLE]
    assert stored(empty_database) == as_stored(source)


def test_a_later_volume_of_the_newest_stored_day_is_taken_over_without_the_whole_history(
    source, run, tiingo, empty_database
):
    on(source, "2026-12-23")["volume"] = 1234
    source.append(dict(CHRISTMAS_EVE))

    run()

    assert starts(tiingo) == [OVERLAP]
    assert stored(empty_database) == as_stored(source)


def test_a_volume_the_source_no_longer_has_is_not_erased(source, run, tiingo, empty_database):
    on(source, "2026-12-23")["volume"] = None

    run()

    assert stored(empty_database)[-1].volume == 1000


def test_rounding_in_the_adjusted_figures_is_no_change(source, run, tiingo):
    for day in source:
        day["adjClose"] += 1e-9
        day["adjOpen"] -= 1e-9

    run()

    assert starts(tiingo) == [OVERLAP]


def test_a_day_the_source_lost_in_the_overlap_keeps_everything_as_it_was(
    source, run, tiingo, empty_database
):
    before = as_stored(source)
    source.remove(on(source, "2026-12-15"))
    source.append(dict(CHRISTMAS_EVE))

    with pytest.raises(price_ingestion.PriceIngestionFailure, match="lacks 1 of the 40"):
        run()

    assert starts(tiingo) == [OVERLAP, WHOLE]
    assert stored(empty_database) == before


def test_an_answer_that_is_cut_short_does_not_pass_for_an_equal_overlap(source, tiingo):
    def cut_short(request: httpx.Request) -> httpx.Response:
        answer = tiingo.handle_request(request).json()
        is_whole = request.url.params["startDate"] == WHOLE
        return httpx.Response(200, json=answer if is_whole else [*answer[3:], CHRISTMAS_EVE])

    price_ingestion.ingest_company(
        "AAPL", transport=httpx.MockTransport(cut_short), clock=lambda: NOW
    )

    assert starts(tiingo) == [OVERLAP, WHOLE]


def test_a_stored_history_shorter_than_the_overlap_is_asked_for_whole(
    ingest, tiingo, tiingo_prices, run
):
    assert ingest("AAPL") == 0
    tiingo_prices["AAPL"] = history(14)
    run()
    tiingo_prices["AAPL"] = history(15)

    run()
    run()

    assert starts(tiingo) == [WHOLE, WHOLE, OVERLAP]


def test_the_row_of_a_closed_day_neither_counts_nor_differs(source, run, tiingo, empty_database):
    # As on 2026-12-25: Tiingo sent a row for it, and took some of them back later.
    source += [CHRISTMAS_EVE, tiingo_day("2026-12-25", 140.0, 140.0) | {"volume": 0}]
    assert run(NOW + timedelta(days=1)) == "AAPL: added 1 new Trading Day, up to 2026-12-24"
    source[-1] = tiingo_day("2026-12-28", 141.0, 141.0)

    assert run(NOW + timedelta(days=4)) == "AAPL: added 1 new Trading Day, up to 2026-12-28"

    assert starts(tiingo) == [OVERLAP, "2026-12-04"]
    assert stored(empty_database) == as_stored(source)


def test_a_missing_older_day_has_the_whole_history_asked_for_weekly_until_it_comes(
    source, run, tiingo, empty_database
):
    lacking = on(source, "2026-11-02")
    source.remove(lacking)
    with db.connect(empty_database) as conn:
        conn.execute("DELETE FROM share_prices WHERE trading_day = '2026-11-02'")
    warning = "AAPL: warning: Tiingo has no price for 2026-11-02"

    assert run(NOW + timedelta(days=7)).splitlines()[1:] == [warning]
    assert starts(tiingo) == [WHOLE]
    # Said again on every run, also when only new days were asked for.
    assert run(NOW + timedelta(days=8)).splitlines()[1:] == [warning]
    assert starts(tiingo) == [OVERLAP]

    source.insert(5, lacking)
    source.sort(key=lambda day: day["date"])
    assert run(NOW + timedelta(days=14)) == "AAPL: stored the prices of 40 Trading Days"


def test_a_named_company_is_asked_for_whole(source, tiingo):
    assert price_ingestion.main(["AAPL"], transport=tiingo, clock=lambda: NOW) == 0

    assert starts(tiingo) == [WHOLE]


def test_every_history_is_replaced_within_90_days_and_never_many_on_one_day(
    empty_database, tiingo, tiingo_prices
):
    """An old correction, which no overlap shows, is found then."""
    ciks = {f"{a}{b}": 1000 + 7 * n for n, (a, b) in enumerate(zip("ABCD", "ABCD", strict=True))}
    first = date(2026, 6, 1)
    with db.connect(empty_database) as conn:
        db.apply_schema(conn)
        for ticker, cik in ciks.items():
            db.add_company(conn, db.Company(cik, ticker, "Made up"))
            tiingo_prices[ticker] = history(16, first)
            # Stored before requests were logged, so nobody knows when.
            db.save_share_prices(conn, cik, as_stored(tiingo_prices[ticker]))
    whole: dict[date, list[str]] = {}
    day = first
    while day < first + timedelta(days=180):
        day += timedelta(days=1)
        if is_market_closed(day):
            continue
        now = datetime(day.year, day.month, day.day, 23, tzinfo=UTC)
        for ticker in ciks:
            tiingo_prices[ticker].append(tiingo_day(str(day), 100.0, 100.0))
            price_ingestion.ingest_company(ticker, transport=tiingo, clock=lambda now=now: now)
            if WHOLE in starts(tiingo):
                whole.setdefault(day, []).append(ticker)

    assert max(map(len, whole.values())) <= 2
    for ticker in ciks:
        days = [first, *(day for day, tickers in whole.items() if ticker in tickers)]
        assert len(days) >= 3
        gaps = [(b - a).days for a, b in pairwise(days)]
        assert max(gaps) <= 90


def _during_the_request(tiingo, nth: int, other) -> httpx.MockTransport:
    """Tiingo, whose `nth` answer is on its way while `other` runs."""
    seen = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal seen
        answer = tiingo.handle_request(request)
        seen += 1
        if seen == nth:
            other()
        return answer

    return httpx.MockTransport(respond)


def test_two_runs_at_once_store_a_new_day_once(source, run, tiingo, empty_database):
    source.append(dict(CHRISTMAS_EVE))

    result = price_ingestion.ingest_company(
        "AAPL", transport=_during_the_request(tiingo, 1, run), clock=lambda: NOW
    )

    assert result == "AAPL: no newer prices than those of 2026-12-24"
    assert starts(tiingo) == [OVERLAP, OVERLAP]
    assert stored(empty_database) == as_stored(source)


def test_a_run_never_adds_days_to_a_history_another_run_restated_meanwhile(
    source, run, tiingo, empty_database
):
    source.append(dict(CHRISTMAS_EVE))

    def restated() -> None:
        for day in source:
            day["adjClose"] /= 2
            day["adjOpen"] /= 2
        run()

    price_ingestion.ingest_company(
        "AAPL", transport=_during_the_request(tiingo, 1, restated), clock=lambda: NOW
    )

    assert starts(tiingo) == [OVERLAP, OVERLAP, WHOLE, WHOLE]
    assert stored(empty_database) == as_stored(source)


def test_a_history_refused_at_the_hourly_limit_is_asked_for_by_the_next_run(
    source, run, tiingo, empty_database
):
    before = as_stored(source)
    _dividend(source)

    def limited(request: httpx.Request) -> httpx.Response:
        is_whole = request.url.params["startDate"] == WHOLE
        return httpx.Response(429) if is_whole else tiingo.handle_request(request)

    with pytest.raises(price_ingestion.HourlyLimitReached):
        price_ingestion.ingest_company(
            "AAPL", transport=httpx.MockTransport(limited), clock=lambda: NOW
        )
    assert stored(empty_database) == before

    run()

    assert stored(empty_database) == as_stored(source)


def test_a_run_that_is_killed_keeps_what_it_stored(ingest, tiingo, tiingo_prices, empty_database):
    assert ingest("AAPL", "WMT") == 0
    tiingo_prices["AAPL"] = history()

    def killed(request: httpx.Request) -> httpx.Response:
        if "/WMT/" in request.url.path:
            raise KeyboardInterrupt
        return tiingo.handle_request(request)

    with pytest.raises(KeyboardInterrupt):
        price_ingestion.main([], transport=httpx.MockTransport(killed), clock=lambda: NOW)

    assert len(stored(empty_database)) == 40


def test_the_bytes_of_the_last_30_days_and_since_when_are_said_whichever_process_received_them(
    source, tiingo, empty_database, capsys
):
    size = len(httpx.Response(200, json=source).content)
    price_ingestion.ingest_company("AAPL", transport=tiingo, clock=lambda: NOW)
    overlap = len(httpx.Response(200, json=source[-15:]).content)

    def said(now: datetime) -> str:
        assert price_ingestion.main(["AAPL"], transport=tiingo, clock=lambda: now) == 0
        return capsys.readouterr().out.splitlines()[-1]

    capsys.readouterr()
    assert said(NOW) == (
        f"Tiingo sent {size / 1e6:.1f} MB in this run and {(2 * size + overlap) / 1e6:.1f} MB "
        # An evening in New York.
        "since 2026-12-23, when counting began, of 1000 MB a month"
    )
    with db.connect(empty_database) as conn:
        assert db.price_bytes_since(conn, NOW - timedelta(days=30)) == 2 * size + overlap
        # The first request was a day earlier.
        assert db.price_bytes_since(conn, NOW - timedelta(hours=1)) == size + overlap
    # A month after the first request the count is whole.
    assert "MB since 2026-12-23" in said(NOW + timedelta(days=28))
    assert "MB in the last 30 days, of" in said(NOW + timedelta(days=29))


def test_a_run_waits_for_another_that_is_storing_the_same_company(
    source, run, tiingo, empty_database
):
    source.append(dict(CHRISTMAS_EVE))
    results: list[str] = []
    other = threading.Thread(target=lambda: results.append(run()))
    with db.connect(empty_database) as conn:
        company = db.find_company(conn, "AAPL")
        assert company is not None
        db.lock_prices(conn, company.cik)
        db.add_share_prices(conn, company.cik, as_stored([CHRISTMAS_EVE]))
        other.start()
        other.join(timeout=1)
        assert other.is_alive()
    other.join(timeout=10)

    assert results == ["AAPL: no newer prices than those of 2026-12-24"]
    assert stored(empty_database) == as_stored(source)


def test_a_doubtful_older_day_has_the_whole_history_asked_for_until_it_is_corrected(
    source, run, tiingo, empty_database
):
    with db.connect(empty_database) as conn:
        conn.execute(
            "UPDATE share_prices SET adjusted_close = 900 WHERE trading_day = '2026-11-02'"
        )

    assert run(NOW + timedelta(days=7)) == "AAPL: stored the prices of 40 Trading Days"

    assert starts(tiingo) == [WHOLE]
    assert stored(empty_database) == as_stored(source)
