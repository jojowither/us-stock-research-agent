"""Seam: signals-ingest-calls against a fake Alpha Vantage. Every call and number is
made up; the shapes of the answers are the API's."""

import logging
import threading
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import psycopg
import pytest
from signals_fixtures import OTHER_CALL, call

from earnings_signals import call_ingestion, store
from earnings_signals.calls import EASTERN, Announcement, EpsResult, Transcript, previous_quarter
from earnings_signals.groups import Group, companies
from earnings_signals.held_transcript import Doubt, HoldReason, Verdict
from stock_agent import db
from stock_agent.db import Company

KEY = "TESTKEY123"
# 21:00 in New York, when the DAG runs.
NOW = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
NEWEST = datetime(2026, 11, 17, 21, 20, tzinfo=UTC)
LIMIT_MESSAGE = f"Your API key is {KEY}; our standard API rate limit is 25 requests per day."


def quarter_ended(end: str, reported: str, eps: str = "1.10", when: str = "post-market") -> dict:
    return {
        "fiscalDateEnding": end,
        "reportedDate": reported,
        "reportedEPS": eps,
        "estimatedEPS": "1.00",
        "surprise": "0.10",
        "surprisePercentage": "10",
        "reportTime": when,
    }


class FakeAlphaVantage(httpx.MockTransport):
    """Has every transcript unless told otherwise, and EPS results reported on each quarter's
    announcement day. `asked` lists the requests as "NVDA 2027Q3" or "NVDA EPS"."""

    def __init__(self) -> None:
        super().__init__(self.respond)
        self.asked: list[str] = []
        # Answers by request, in place of the usual one.
        self.answers: dict[str, httpx.Response | Exception] = {}
        # Refuse with the daily limit's message after this many answers.
        self.allowed: int | None = None

    def respond(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        assert (request.url.host, request.url.path) == ("www.alphavantage.co", "/query")
        assert params["apikey"] == KEY
        name = f"{params['symbol']} {params.get('quarter', 'EPS')}"
        assert params["function"] == (
            "EARNINGS" if name.endswith("EPS") else "EARNINGS_CALL_TRANSCRIPT"
        )
        self.asked.append(name)
        if self.allowed is not None and len(self.asked) > self.allowed:
            return httpx.Response(200, json={"Information": LIMIT_MESSAGE})
        answer = self.answers.get(name)
        if isinstance(answer, Exception):
            raise answer
        if answer is not None:
            return answer
        if name.endswith("EPS"):
            quarters = [
                quarter_ended("2026-10-31", "2026-11-17"),
                quarter_ended("2026-07-31", "2026-08-18"),
                quarter_ended("2026-04-30", "2026-05-19"),
            ]
            return httpx.Response(
                200, json={"symbol": params["symbol"], "quarterlyEarnings": quarters}
            )
        return transcript_answer(params["symbol"], params["quarter"])

    def new_run(self) -> None:
        self.asked.clear()


def transcript_answer(ticker: str, quarter: str, *lines: str) -> httpx.Response:
    turns = [
        {"speaker": "Pat Example", "title": "CEO", "content": line, "sentiment": "0.1"}
        for line in lines or ("Thank you for joining.",)
    ]
    return httpx.Response(200, json={"symbol": ticker, "quarter": quarter, "transcript": turns})


def no_transcript(ticker: str, quarter: str) -> httpx.Response:
    return httpx.Response(200, json={"symbol": ticker, "quarter": quarter, "transcript": []})


def message(name: str, text: str) -> httpx.Response:
    return httpx.Response(200, json={name: text})


@pytest.fixture
def source(monkeypatch) -> FakeAlphaVantage:
    monkeypatch.setenv("ALPHA_VANTAGE_KEY", KEY)
    return FakeAlphaVantage()


def announce(database: str, ticker: str, cik: int, newest: datetime = NEWEST, count: int = 5):
    """Store the Company with `count` announcements, the newest one 2027Q3, 13 weeks apart."""
    quarter = "2027Q3"
    with psycopg.connect(database) as conn:
        store.add_company(conn, Company(cik=cik, ticker=ticker, name=f"{ticker} (made up)"))
        for index in range(count):
            announced_at = newest - timedelta(weeks=13 * index)
            store.save_announcement(
                conn,
                cik,
                Announcement(
                    ticker=ticker,
                    fiscal_quarter=quarter,
                    period_end=announced_at.date() - timedelta(days=20),
                    announced_at=announced_at,
                    accession_number=f"{cik:010d}-26-{index:06d}",
                    release_text="Results (made up).",
                ),
            )
            quarter = previous_quarter(quarter)


@pytest.fixture
def nvidia(earnings_database) -> str:
    announce(earnings_database, "NVDA", 1)
    return earnings_database


@pytest.fixture
def run(source):
    def run(*argv: str, now: datetime = NOW) -> int:
        source.new_run()
        return call_ingestion.main(list(argv), transport=source, request_gap=0, now=now)

    return run


def test_the_most_useful_work_comes_first(nvidia, run, source, capsys):
    announce(nvidia, "MSFT", 2)
    announce(nvidia, "OKLO", 3)

    assert run() == 0

    assert source.asked == [
        # What the next call of every measured Company is read against.
        *["NVDA 2027Q3", "MSFT 2027Q3"],
        # The Watch Group.
        *["OKLO 2027Q3", "OKLO 2027Q2"],
        # Older quarters, and the EPS results after every transcript.
        *["NVDA 2027Q2", "MSFT 2027Q2"],
        *["NVDA 2027Q1", "MSFT 2027Q1"],
        *["NVDA 2026Q4", "MSFT 2026Q4"],
        *["NVDA EPS", "MSFT EPS"],
    ]
    others = sum(len(companies(group)) for group in Group) - 3
    assert capsys.readouterr().out == (
        "stored 10 transcripts and the EPS results of 2 Companies; 0 transcripts were not "
        "available; 0 requests remain, about 0 days at 25 a day; "
        f"{others} Companies have no "
        "announcement stored\n"
    )


def test_what_was_said_and_the_eps_results_are_stored(nvidia, run, source):
    source.answers["NVDA 2027Q3"] = transcript_answer("NVDA", "2027Q3", "Hello.", "Orders slipped.")
    source.answers["NVDA EPS"] = httpx.Response(
        200,
        json={
            "symbol": "NVDA",
            "quarterlyEarnings": [
                quarter_ended("2026-10-31", "2026-11-17", eps="None", when="unknown"),
                quarter_ended("2026-07-31", "2026-08-18", eps="-"),
                quarter_ended("2026-04-30", "2026-05-19", eps="0.98", when="pre-market"),
                quarter_ended("2027-01-31", "None"),
            ],
        },
    )

    assert run("NVDA") == 0

    with psycopg.connect(nvidia) as conn:
        assert store.find_transcript(conn, "NVDA", "2027Q3") == call(
            "2027Q3", "Hello.", "Orders slipped."
        )
        oldest, middle, newest = store.find_eps_results(conn, "NVDA")
    assert oldest == EpsResult(
        ticker="NVDA",
        period_end=date(2026, 4, 30),
        reported_on=date(2026, 5, 19),
        report_time="pre-market",
        reported_eps=Decimal("0.98"),
        estimated_eps=Decimal("1.00"),
    )
    assert (middle.reported_eps, middle.report_time) == (None, "post-market")
    assert (newest.reported_eps, newest.report_time) == (None, None)


def test_the_limit_is_the_days_total_and_the_next_day_goes_on(nvidia, run, source, capsys):
    assert run("--limit", "2") == 0
    assert source.asked == ["NVDA 2027Q3", "NVDA 2027Q2"]
    assert "; 3 requests remain, about 1 days at 25 a day" in capsys.readouterr().out

    # Seconds before midnight in New York, and then a second after it.
    midnight = datetime(2026, 12, 25, 5, 0, tzinfo=UTC)
    assert run("--limit", "2", now=midnight - timedelta(seconds=1)) == 0
    assert source.asked == []
    captured = capsys.readouterr()
    assert captured.out.startswith("today's requests are already made; stored 0 transcripts")
    assert "; 3 requests remain" in captured.out

    assert run("--limit", "3", now=midnight - timedelta(seconds=1)) == 0
    assert source.asked == ["NVDA 2027Q1"]

    assert run("--limit", "2", now=midnight + timedelta(seconds=1)) == 0
    assert source.asked == ["NVDA 2026Q4", "NVDA EPS"]
    capsys.readouterr()

    assert run("NVDA", now=midnight + timedelta(seconds=1)) == 0
    assert source.asked == []
    assert capsys.readouterr().out.startswith("nothing to fetch: ")


@pytest.mark.parametrize(
    "answer",
    [httpx.Response(503), httpx.Response(200, json={"Error Message": "Invalid API call."})],
    ids=["no-answer", "refused"],
)
def test_failed_requests_count_towards_the_day(nvidia, run, source, answer):
    source.answers["NVDA 2027Q3"] = answer

    assert run("--limit", "2") == 1
    assert source.asked == ["NVDA 2027Q3", "NVDA 2027Q2"]
    assert run("--limit", "2") == 0
    assert source.asked == []


def test_an_item_that_keeps_failing_is_asked_for_less_and_less(nvidia, run, source):
    source.answers["NVDA 2027Q3"] = message("Error Message", "Invalid API call.")
    asked_after = []
    for days in range(41):
        # One request a day: the failing item must not take every one of them.
        run("NVDA", "--limit", "1", now=NOW + timedelta(days=days))
        if "NVDA 2027Q3" in source.asked:
            asked_after.append(days)
    # The waits are 1, 3, 7, 14 and 14 days; the days between went to the other four items.
    assert asked_after == [0, 1, 4, 11, 25, 39]


def test_an_item_that_failed_yields_its_place_only_when_the_item_is_at_fault(nvidia, run, source):
    source.answers["NVDA 2027Q3"] = httpx.Response(503)
    for _ in range(5):
        assert run("NVDA", "--limit", "1", now=NOW) in (0, 1)
        with psycopg.connect(nvidia) as conn:
            # Each on a day of its own, so that one request a day is left.
            conn.execute("UPDATE earnings.source_requests SET asked_at = asked_at - interval '1d'")
        assert source.asked == ["NVDA 2027Q3"]

    # No answer five times over: perhaps it is this request that the source cannot take.
    assert run("NVDA", "--limit", "1", now=NOW) == 0
    assert source.asked == ["NVDA 2027Q2"]


def test_each_item_is_committed_before_the_next_request(nvidia, source):
    committed: list[int] = []

    def respond(request: httpx.Request) -> httpx.Response:
        with psycopg.connect(nvidia) as conn:
            stored = len(store.transcript_checks(conn, "NVDA"))
            assert store.requests_since(conn, NOW) == stored
            committed.append(stored)
        return source.respond(request)

    transport = httpx.MockTransport(respond)
    argv = ["NVDA", "--limit", "2"]
    assert call_ingestion.main(argv, transport=transport, request_gap=0, now=NOW) == 0

    assert committed == [0, 1]


def test_it_waits_for_another_process_that_fetches_transcripts(nvidia, run, source):
    """Beside Airflow or signals-catch-up, both would plan and pay for the same requests."""
    codes: list[int] = []
    command = threading.Thread(target=lambda: codes.append(run("NVDA", "--limit", "2")))

    with db.only_one(nvidia, "transcripts", wait=True):
        command.start()
        command.join(timeout=1)
        assert command.is_alive()
        assert source.asked == []
    command.join(timeout=10)

    assert codes == [0]
    assert source.asked == ["NVDA 2027Q3", "NVDA 2027Q2"]


def test_a_limit_below_one_is_refused(capsys):
    with pytest.raises(SystemExit) as stopped:
        call_ingestion.main(["--limit", "0"])

    assert stopped.value.code == 2
    assert "--limit: must be at least 1" in capsys.readouterr().err


def test_the_daily_limit_is_a_normal_end_that_keeps_what_came_before(nvidia, run, source, capsys):
    source.allowed = 1

    assert run("NVDA") == 0

    captured = capsys.readouterr()
    assert captured.out.startswith(
        "Alpha Vantage's daily limit is reached; stored 1 transcripts and "
    )
    assert "; 4 requests remain" in captured.out
    assert captured.err == ""
    assert KEY not in captured.out
    assert len(source.asked) == 2
    with psycopg.connect(nvidia) as conn:
        assert store.transcript_checks(conn, "NVDA").keys() == {"2027Q3"}


@pytest.mark.parametrize(
    ("days_later", "asked"),
    # The last one is 30 days after the announcement: the first answer came too early to be final.
    [(2, False), (3, True), (27, True)],
)
def test_a_missing_transcript_is_asked_for_again_after_three_days(
    earnings_database, run, source, capsys, days_later, asked
):
    announce(earnings_database, "OKLO", 3, count=1)
    source.answers["OKLO 2027Q3"] = no_transcript("OKLO", "2027Q3")
    first = datetime(2026, 11, 21, 2, 0, tzinfo=UTC)
    assert run("OKLO", now=first) == 0
    assert "; 1 transcripts were not available; 0 requests remain" in capsys.readouterr().out

    # Seconds early, as a daily schedule may be.
    assert run("OKLO", now=first + timedelta(days=days_later, seconds=-5)) == 0

    assert source.asked == (["OKLO 2027Q3"] if asked else [])


def asked_on_days(run, source, item: str, start: datetime, days: int) -> list[int]:
    """The days after `start` on which daily runs ask for `item`."""
    asked = []
    for day in range(days):
        run(item.split()[0], now=start + timedelta(days=day))
        if item in source.asked:
            asked.append(day)
    return asked


def test_a_transcript_first_asked_for_late_is_asked_for_once_more(earnings_database, run, source):
    announce(earnings_database, "OKLO", 3, newest=NOW - timedelta(days=32), count=1)
    source.answers["OKLO 2027Q3"] = no_transcript("OKLO", "2027Q3")

    assert asked_on_days(run, source, "OKLO 2027Q3", NOW, 60) == [0, 3]


@pytest.mark.parametrize(
    ("age", "asked"),
    [
        # The third answer comes 30 days after the announcement to the second, or a second less.
        (timedelta(days=24), [0, 3, 6]),
        (timedelta(days=24, seconds=-1), [0, 3, 6, 9]),
    ],
)
def test_the_last_empty_answer_comes_a_month_after_the_announcement(
    earnings_database, run, source, age, asked
):
    announce(earnings_database, "OKLO", 3, newest=NOW - age, count=1)
    source.answers["OKLO 2027Q3"] = no_transcript("OKLO", "2027Q3")

    assert asked_on_days(run, source, "OKLO 2027Q3", NOW, 40) == asked


@pytest.mark.parametrize(
    "answer",
    [message("Error Message", "Invalid API call."), httpx.Response(503)],
    ids=["refused", "no-answer"],
)
def test_a_failed_request_is_no_empty_answer(earnings_database, run, source, answer):
    announce(earnings_database, "OKLO", 3, newest=NOW - timedelta(days=60), count=1)
    source.answers["OKLO 2027Q3"] = no_transcript("OKLO", "2027Q3")
    assert run("OKLO") == 0
    source.answers["OKLO 2027Q3"] = answer
    assert run("OKLO", now=NOW + timedelta(days=3)) == 1

    source.answers["OKLO 2027Q3"] = no_transcript("OKLO", "2027Q3")
    assert asked_on_days(run, source, "OKLO 2027Q3", NOW + timedelta(days=4), 30) == [0]


def store_no_transcript(database: str, cik: int, quarter: str, *answered: datetime) -> None:
    """Store that the source had no transcript each time."""
    with psycopg.connect(database) as conn:
        for at in answered:
            nothing = Transcript(ticker="MADEUP", fiscal_quarter=quarter, turns=[])
            store.save_transcript(conn, cik, nothing, at)
            store.log_request(conn, cik, quarter, at, answered=True)


# Older calls: the newest announcement first, across Companies


def test_older_calls_are_asked_for_by_announcement_not_by_company(earnings_database, run, source):
    announce(earnings_database, "NVDA", 1, newest=NOW - timedelta(days=60))
    announce(earnings_database, "MSFT", 2, newest=NOW - timedelta(days=40))

    assert run() == 0

    assert source.asked[2:] == [
        *["MSFT 2027Q2", "NVDA 2027Q2"],
        *["MSFT 2027Q1", "NVDA 2027Q1", "MSFT 2026Q4", "NVDA 2026Q4"],
        *["MSFT EPS", "NVDA EPS"],
    ]


def test_a_watch_companys_previous_call_left_over_from_yesterday_comes_first(
    earnings_database, run, source
):
    announce(earnings_database, "SMR", 1, newest=NOW - timedelta(days=20))
    announce(earnings_database, "OKLO", 3, newest=NOW - timedelta(days=60))
    assert run("--limit", "1") == 0
    assert source.asked == ["OKLO 2027Q3"]

    assert run("--limit", "2", now=NOW + timedelta(days=1)) == 0

    assert source.asked == ["OKLO 2027Q2", "SMR 2027Q3"]


# Companies expected to announce soon


def expect(database: str, ticker: str, cik: int, days: int, count: int = 5) -> None:
    """Store a Company whose next announcement is expected `days` after today in New York."""
    # Its newest announcement came 39 weeks after the same quarter's of a year ago.
    newest = NOW + timedelta(days=days) - timedelta(weeks=13)
    announce(database, ticker, cik, newest=newest, count=count)


def test_the_newest_calls_go_by_the_day_the_next_one_is_expected(earnings_database, run, source):
    expect(earnings_database, "OKLO", 1, days=1)
    expect(earnings_database, "INTC", 2, days=40)
    expect(earnings_database, "AMD", 3, days=5)
    expect(earnings_database, "NVDA", 4, days=-3)

    assert run() == 0

    assert source.asked[:8] == [
        # Three days past its day, and not announced yet.
        *["NVDA 2027Q3", "AMD 2027Q3", "INTC 2027Q3"],
        # The Watch Group comes after every measured Company, however soon it announces.
        *["OKLO 2027Q3", "OKLO 2027Q2"],
        # Older quarters by their own announcement again.
        *["INTC 2027Q2", "AMD 2027Q2", "NVDA 2027Q2"],
    ]


@pytest.mark.parametrize(("others_day", "first"), [(12, "NVDA"), (10, "MSFT")])
def test_without_a_call_of_a_year_ago_the_next_is_expected_after_a_quarter(
    earnings_database, run, source, others_day, first
):
    announce(earnings_database, "NVDA", 1, newest=NOW - timedelta(days=80), count=1)
    expect(earnings_database, "MSFT", 2, days=others_day)

    assert run("--limit", "1") == 0

    assert source.asked == [f"{first} 2027Q3"]


def test_a_company_that_announces_unexpectedly_still_gets_the_first_request(
    earnings_database, run, source
):
    now = JUST_ANNOUNCED + timedelta(hours=1)
    announce(earnings_database, "NVDA", 1, newest=now + timedelta(days=1) - timedelta(weeks=13))
    # Without a call of a year ago, so nothing was expected of it.
    announce(earnings_database, "OKLO", 2, newest=JUST_ANNOUNCED, count=2)

    assert run(now=now) == 0

    assert source.asked[:4] == ["OKLO 2027Q3", "OKLO 2027Q2", "NVDA 2027Q3", "NVDA 2027Q2"]


def test_expected_companies_leave_the_requests_kept_for_new_calls(
    earnings_database, run, source, capsys
):
    now = JUST_ANNOUNCED + timedelta(hours=12)
    announce(earnings_database, "NVDA", 1, newest=now + timedelta(days=1) - timedelta(weeks=13))
    announce(earnings_database, "OKLO", 2, newest=JUST_ANNOUNCED, count=1)
    source.answers["OKLO 2027Q3"] = no_transcript("OKLO", "2027Q3")

    assert run("--limit", "3", now=now) == 0

    assert source.asked == ["OKLO 2027Q3", "NVDA 2027Q3"]
    assert capsys.readouterr().out.startswith("kept 1 request for 1 new call ")


def test_a_newest_call_that_failed_waits_for_the_others_but_not_for_older_work(
    earnings_database, run, source
):
    expect(earnings_database, "NVDA", 1, days=2)
    expect(earnings_database, "AMD", 2, days=9)
    with psycopg.connect(earnings_database) as conn:
        store.log_request(conn, 1, "2027Q3", NOW - timedelta(days=1), answered=False)

    assert run("--limit", "3") == 0

    assert source.asked == ["AMD 2027Q3", "NVDA 2027Q3", "AMD 2027Q2"]


def test_eps_results_go_by_the_newest_call_that_lacks_one(nvidia, run, source):
    announce(nvidia, "MSFT", 2, newest=NEWEST - timedelta(days=10))
    result = {"ticker": "NVDA", "report_time": None, "reported_eps": 1, "estimated_eps": 1}
    with psycopg.connect(nvidia) as conn:
        newest = EpsResult(period_end=date(2026, 10, 28), reported_on=NEWEST.date(), **result)
        store.save_eps_results(conn, 1, [newest], NOW)

    assert run() == 0

    # NVDA lacks the result of its second newest call, announced before MSFT's newest.
    assert source.asked[8:] == ["MSFT EPS", "NVDA EPS"]


def test_calls_without_a_transcript_do_not_stop_the_older_ones(nvidia, run, source):
    """With one request a day, the newest call leaves two days of three to the others."""
    source.answers["NVDA 2027Q3"] = no_transcript("NVDA", "2027Q3")
    asked = []
    for days in range(7):
        run("NVDA", "--limit", "1", now=NEWEST + timedelta(days=20 + days))
        asked += source.asked

    assert asked == [
        *["NVDA 2027Q3", "NVDA 2027Q2", "NVDA 2027Q1"],
        *["NVDA 2027Q3", "NVDA 2026Q4", "NVDA EPS"],
        "NVDA 2027Q3",
    ]


OLDER_QUARTERS = [
    quarter_ended("2026-07-31", "2026-08-18"),
    quarter_ended("2026-04-30", "2026-05-19"),
]
OLDER_EPS_ONLY = {"symbol": "NVDA", "quarterlyEarnings": OLDER_QUARTERS}


def eps_answer(*quarters: dict) -> httpx.Response:
    return httpx.Response(200, json={"symbol": "NVDA", "quarterlyEarnings": quarters})


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, json=OLDER_EPS_ONLY),
        httpx.Response(200, json={}),
        eps_answer(*OLDER_QUARTERS, quarter_ended("2026-10-31", "2026-11-17", eps="None")),
        eps_answer(
            *OLDER_QUARTERS,
            {**quarter_ended("2026-10-31", "2026-11-17"), "estimatedEPS": "None"},
        ),
    ],
    ids=["lacks-the-newest", "has-none", "no-reported-eps", "no-estimate"],
)
def test_eps_the_source_lacks_is_asked_for_weekly_for_two_months(nvidia, run, source, answer):
    source.answers["NVDA EPS"] = answer
    asked_after = []
    for days in range(80):
        # Each run seconds earlier than the last, as a daily schedule may be.
        assert run("NVDA", now=NEWEST + timedelta(days=days, hours=1, seconds=-days)) == 0
        if "NVDA EPS" in source.asked:
            asked_after.append(days)

    assert asked_after == [0, 7, 14, 21, 28, 35, 42, 49, 56]


def test_eps_for_an_old_announcement_is_asked_for_once(earnings_database, run, source):
    announce(earnings_database, "NVDA", 1, newest=datetime(2026, 5, 19, 20, tzinfo=UTC), count=1)
    source.answers["NVDA EPS"] = httpx.Response(200, json={})

    assert run("NVDA") == 0
    assert source.asked == ["NVDA 2027Q3", "NVDA EPS"]
    assert run("NVDA", now=NOW + timedelta(days=30)) == 0
    assert source.asked == []


def test_a_new_announcement_is_asked_for_at_once(nvidia, run, source):
    source.answers["NVDA EPS"] = httpx.Response(200, json=OLDER_EPS_ONLY)
    assert run("NVDA", now=NEWEST - timedelta(hours=1)) == 0
    assert run("NVDA", now=NEWEST + timedelta(hours=1)) == 0
    assert source.asked == ["NVDA EPS"]

    assert run("NVDA", now=NEWEST + timedelta(hours=2)) == 0
    assert source.asked == []


def test_eps_that_got_no_answer_is_asked_for_on_the_next_run(nvidia, run, source, capsys):
    source.answers["NVDA EPS"] = httpx.Response(503)
    assert run("NVDA") == 1
    assert "; 1 requests remain" in capsys.readouterr().out
    source.answers["NVDA EPS"] = httpx.Response(200, json={"Information": LIMIT_MESSAGE})
    assert run("NVDA") == 0
    assert source.asked == ["NVDA EPS"]

    del source.answers["NVDA EPS"]
    assert run("NVDA") == 0
    assert source.asked == ["NVDA EPS"]


def test_the_whole_eps_answer_is_kept_without_the_key(nvidia, run, source):
    quarter = quarter_ended("2026-10-31", "2026-11-17", eps="None")
    answers = [
        {"symbol": "NVDA", "note": f"apikey={KEY}", "quarterlyEarnings": [quarter]},
        {},
    ]
    for week, answer in enumerate(answers):
        source.answers["NVDA EPS"] = httpx.Response(200, json=answer)
        assert run("NVDA", now=NEWEST + timedelta(days=7 * week, hours=1)) == 0

    assert kept_answers(nvidia) == [answers[0] | {"note": "apikey=***"}, {}]


def kept_answers(database: str) -> list[object]:
    with psycopg.connect(database) as conn:
        rows = conn.execute(
            "SELECT value FROM earnings.source_history WHERE source = 'eps_answers' ORDER BY id"
        ).fetchall()
    return [value for (value,) in rows]


@pytest.mark.parametrize(
    ("answer", "kept"),
    [
        (
            {"symbol": "NVDA", "earnings": [{"eps": 1.1, KEY: f"apikey={KEY.lower()}"}]},
            {"symbol": "NVDA", "earnings": [{"eps": 1.1, "***": "apikey=***"}]},
        ),
        ({"symbol": "AMD", "quarterlyEarnings": []}, {"symbol": "AMD", "quarterlyEarnings": []}),
        ([{"eps": "1.10"}], [{"eps": "1.10"}]),
    ],
    ids=["another-format", "another-company", "a-list"],
)
def test_an_eps_answer_that_cannot_be_used_is_kept_and_fails(
    nvidia, run, source, capsys, eps_result, answer, kept
):
    stored = eps_result.model_copy(update={"reported_on": NEWEST.date()})
    with psycopg.connect(nvidia) as conn:
        store.save_eps_results(conn, 1, [stored], NOW)
        conn.execute("DELETE FROM earnings.source_requests")
        conn.execute("UPDATE earnings.eps_results SET reported_eps = NULL")
        before = store.find_eps_results(conn, "NVDA")
    source.answers["NVDA EPS"] = httpx.Response(200, json=answer)

    assert run("NVDA") == 1

    assert "EPS results" in capsys.readouterr().err
    assert kept_answers(nvidia) == [kept]
    with psycopg.connect(nvidia) as conn:
        assert store.find_eps_results(conn, "NVDA") == before


@pytest.mark.parametrize(
    "notice",
    [
        {"Information": LIMIT_MESSAGE},
        {"Error Message": "Invalid API call."},
        {"Note": f"The key {KEY} is busy."},
        {"message": LIMIT_MESSAGE},
        LIMIT_MESSAGE,
    ],
    ids=["limit", "error", "note", "under-another-name", "text"],
)
def test_a_notice_in_place_of_eps_results_is_never_kept(nvidia, run, source, notice):
    source.answers["NVDA EPS"] = httpx.Response(200, json=notice)

    run("NVDA")

    assert "NVDA EPS" in source.asked
    assert kept_answers(nvidia) == []


@pytest.mark.parametrize("body", [{}, {"symbol": "NVDA", "quarterlyEarnings": []}])
def test_no_eps_results_in_the_source_is_a_note_that_keeps_the_stored_ones(
    nvidia, run, source, capsys, eps_result, body
):
    stored = eps_result.model_copy(update={"reported_on": date(2025, 11, 18)})
    with psycopg.connect(nvidia) as conn:
        store.save_eps_results(conn, 1, [stored], NOW)
    source.answers["NVDA EPS"] = httpx.Response(200, json=body)

    assert run("NVDA") == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    assert "; 0 requests remain" in captured.out
    assert captured.out.endswith("; Alpha Vantage has no EPS results for NVDA\n")
    with psycopg.connect(nvidia) as conn:
        assert store.find_eps_results(conn, "NVDA") == [stored]


@pytest.mark.parametrize(("reported", "asked"), [("2026-11-20", False), ("2026-11-21", True)])
def test_an_eps_result_within_three_days_is_the_announcements(nvidia, run, source, reported, asked):
    # Announced at 02:30 UTC on the 18th: still the 17th in New York.
    announce(nvidia, "NVDA", 1, newest=datetime(2026, 11, 18, 2, 30, tzinfo=UTC), count=1)
    result = {"ticker": "NVDA", "report_time": None, "reported_eps": 1, "estimated_eps": 1}
    results = [
        EpsResult(period_end=date(2026, month, 28), reported_on=date.fromisoformat(day), **result)
        for month, day in [(4, "2026-05-19"), (7, "2026-08-18"), (10, reported)]
    ]
    with psycopg.connect(nvidia) as conn:
        store.save_eps_results(conn, 1, results, NOW)

    assert run("NVDA", now=datetime(2026, 11, 26, 2, 0, tzinfo=UTC)) == 0

    assert ("NVDA EPS" in source.asked) is asked


def test_eps_before_the_validation_starts_is_not_needed(earnings_database, run, source):
    announce(earnings_database, "NVDA", 1, newest=datetime(2026, 3, 31, 20, tzinfo=UTC), count=1)

    assert run("NVDA") == 0

    assert source.asked == ["NVDA 2027Q3"]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (httpx.Response(503), "Alpha Vantage answered 503 Service Unavailable"),
        (
            httpx.Response(200, text="<html>Down for maintenance</html>"),
            "Alpha Vantage answered with something other than JSON",
        ),
        (httpx.Response(200, json=[]), "Alpha Vantage sent a transcript Ingestion cannot read"),
        (
            httpx.Response(200, json={"symbol": "NVDA", "quarter": "2027Q3"}),
            "Alpha Vantage sent a transcript Ingestion cannot read",
        ),
        (
            transcript_answer("NVDA", "2027Q1"),
            "Alpha Vantage answered with another call's transcript",
        ),
        (
            transcript_answer("NVDA", "2027Q3", "A character\0Postgres cannot store."),
            "the database refused it (unsupported Unicode escape sequence)",
        ),
        (
            message("Error Message", f"Invalid API call for {KEY}.\nSee the documentation."),
            "Alpha Vantage refused the request (Invalid API call for ***.)",
        ),
        (
            httpx.ConnectError(f"no route to https://example.com/?apikey={KEY}"),
            "could not reach Alpha Vantage (no route to https://example.com/?apikey=***)",
        ),
    ],
    ids=[
        "503", "not-json", "not-an-object", "no-transcript-field", "another-call",
        "refused-by-the-database", "refused", "unreachable",
    ],
)  # fmt: skip
def test_a_transcript_that_cannot_be_fetched_fails_alone(
    nvidia, run, source, capsys, answer, reason
):
    announce(nvidia, "MSFT", 2)
    source.answers["NVDA 2027Q3"] = answer

    assert run("NVDA", "MSFT") == 1

    captured = capsys.readouterr()
    assert captured.err == f"signals-ingest-calls: NVDA: 2027Q3 transcript: {reason}\n"
    assert "stored 7 transcripts" in captured.out
    assert "; 1 requests remain" in captured.out
    with psycopg.connect(nvidia) as conn:
        assert "2027Q3" not in store.transcript_checks(conn, "NVDA")


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ({"symbol": "NVDA"}, "Alpha Vantage sent EPS results Ingestion cannot read"),
        (
            {"symbol": "NVDA", "quarterlyEarnings": [quarter_ended("2026-10-31", "soon")]},
            "Alpha Vantage sent EPS results Ingestion cannot read",
        ),
        (
            {
                "symbol": "NVDA",
                "quarterlyEarnings": [quarter_ended("2026-10-31", "2026-11-17", "n/a")],
            },
            "Alpha Vantage sent EPS results Ingestion cannot read",
        ),
        (
            {"symbol": "AMD", "quarterlyEarnings": [quarter_ended("2026-10-31", "2026-11-17")]},
            "Alpha Vantage answered with another Company's EPS results",
        ),
    ],
)
def test_unusable_eps_results_leave_the_stored_ones(nvidia, run, source, capsys, body, reason):
    stored = EpsResult(
        ticker="NVDA",
        period_end=date(2025, 10, 31),
        reported_on=date(2025, 11, 18),
        report_time=None,
        reported_eps=None,
        estimated_eps=None,
    )
    with psycopg.connect(nvidia) as conn:
        store.save_eps_results(conn, 1, [stored], NOW)
    source.answers["NVDA EPS"] = httpx.Response(200, json=body)

    assert run("NVDA", now=NEWEST + timedelta(days=1)) == 1

    captured = capsys.readouterr()
    assert captured.err == f"signals-ingest-calls: NVDA: EPS results: {reason}\n"
    assert "; 1 requests remain" in captured.out
    with psycopg.connect(nvidia) as conn:
        assert store.find_eps_results(conn, "NVDA") == [stored]


@pytest.mark.parametrize(
    ("answer", "exit_code", "reason"),
    [
        (
            message(
                "Error Message",
                "the parameter apikey is invalid or missing. Please claim your free API key on "
                "(https://www.alphavantage.co/support/#api-key).",
            ),
            2,
            "Alpha Vantage rejected the API key; check ALPHA_VANTAGE_KEY",
        ),
        (
            message("Information", "The **demo** API key is for demo purposes only."),
            2,
            "Alpha Vantage rejected the API key; check ALPHA_VANTAGE_KEY",
        ),
        (
            message(
                "Note",
                "Please spread out your requests more sparingly (1 request per second), or "
                "lift the free key rate limit (25 requests per day).",
            ),
            1,
            "Alpha Vantage asks for slower requests; try again",
        ),
        (httpx.Response(429), 1, "Alpha Vantage answered 429 Too Many Requests"),
        (httpx.Response(403), 1, "Alpha Vantage answered 403 Forbidden"),
        (
            message("Information", "This is a premium endpoint. See our plans."),
            1,
            "Alpha Vantage refused the request (This is a premium endpoint. See our plans.)",
        ),
    ],
    ids=["bad-key", "demo-key", "too-fast", "429", "403", "premium"],
)
def test_a_refusal_every_request_would_meet_ends_the_run(
    nvidia, run, source, capsys, answer, exit_code, reason
):
    source.answers["NVDA 2027Q2"] = answer

    assert run("NVDA") == exit_code

    captured = capsys.readouterr()
    assert captured.err == f"signals-ingest-calls: {reason}\n"
    assert "stored 1 transcripts" in captured.out
    assert source.asked == ["NVDA 2027Q3", "NVDA 2027Q2"]

    # The item was not at fault, so it is still the next one.
    del source.answers["NVDA 2027Q2"]
    assert run("NVDA") == 0
    assert source.asked[0] == "NVDA 2027Q2"


@pytest.mark.parametrize(
    "answer",
    [httpx.Response(500), httpx.Response(200, text="<html>Down for maintenance</html>")],
    ids=["500", "not-json"],
)
def test_a_source_that_is_down_ends_the_run_after_two_requests(nvidia, run, source, capsys, answer):
    source.answers["NVDA 2027Q3"] = answer
    source.answers["NVDA 2027Q2"] = httpx.ConnectError("no route to host")

    assert run("NVDA") == 1

    captured = capsys.readouterr()
    assert captured.out.startswith("stopped after 2 requests in a row without an answer; ")
    assert len(captured.err.splitlines()) == 2
    assert source.asked == ["NVDA 2027Q3", "NVDA 2027Q2"]

    # Neither item was at fault, so both are still the next ones.
    source.answers.clear()
    assert run("NVDA") == 0
    assert source.asked[:2] == ["NVDA 2027Q3", "NVDA 2027Q2"]


def test_items_the_source_never_answers_do_not_starve_other_failed_ones(nvidia, run, source):
    for quarter in ("2027Q3", "2027Q2"):
        source.answers[f"NVDA {quarter}"] = httpx.Response(500)
    source.answers["NVDA 2026Q4"] = message("Error Message", "Invalid API call.")
    with psycopg.connect(nvidia) as conn:
        for item in ("2027Q3 unreached", "2027Q2 unreached"):
            for days in range(2, 7):
                store.log_request(conn, 1, item, NOW - timedelta(days=days), answered=False)
        store.log_request(conn, 1, "2026Q4", NOW - timedelta(days=1), answered=False)

    assert run("NVDA") == 1

    # The two stop the run, so they come after everything else, the newest call too.
    assert source.asked == [
        *["NVDA 2027Q1", "NVDA 2026Q4", "NVDA EPS"],
        *["NVDA 2027Q3", "NVDA 2027Q2"],
    ]


@pytest.mark.parametrize(
    "between",
    [message("Error Message", "Invalid API call."), transcript_answer("NVDA", "2027Q2")],
    ids=["refusal", "transcript"],
)
def test_an_answer_between_two_server_faults_lets_the_run_go_on(nvidia, run, source, between):
    source.answers["NVDA 2027Q3"] = httpx.Response(500)
    source.answers["NVDA 2027Q2"] = between
    source.answers["NVDA EPS"] = httpx.Response(500)

    assert run("NVDA") == 1

    assert len(source.asked) == 5


def test_a_lost_database_ends_the_run_before_more_requests_are_spent(nvidia, run, source, capsys):
    def lose_the_database(request: httpx.Request) -> httpx.Response:
        with psycopg.connect(nvidia, autocommit=True) as conn:
            conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                " WHERE datname = current_database() AND pid <> pg_backend_pid()"
            )
        return source.respond(request)

    exit_code = call_ingestion.main(
        ["NVDA"], transport=httpx.MockTransport(lose_the_database), request_gap=0, now=NOW
    )

    assert exit_code == 1
    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("signals-ingest-calls: the database could not store an answer (")
    assert source.asked == ["NVDA 2027Q3"]


def test_the_key_never_reaches_the_log(nvidia, run, source, caplog):
    caplog.set_level(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.NOTSET)

    assert run("NVDA") == 0

    assert source.asked
    assert KEY not in caplog.text


def test_requests_are_spaced(nvidia, source):
    started = time.monotonic()

    exit_code = call_ingestion.main(
        ["NVDA", "--limit", "3"], transport=source, request_gap=0.1, now=NOW
    )

    assert exit_code == 0
    assert time.monotonic() - started >= 0.2
    assert call_ingestion.REQUEST_GAP >= 1.2


def test_a_source_that_never_answers_is_given_up_on(
    nvidia, source, silent_server, monkeypatch, capsys
):
    monkeypatch.setattr(call_ingestion, "URL", f"{silent_server}/query")
    monkeypatch.setattr(call_ingestion, "TIMEOUT_SECONDS", 0.2)
    started = time.monotonic()

    assert call_ingestion.main(["NVDA", "--limit", "1"], request_gap=0, now=NOW) == 1

    assert capsys.readouterr().err == (
        "signals-ingest-calls: NVDA: 2027Q3 transcript: could not reach Alpha Vantage (timed out)\n"
    )
    assert time.monotonic() - started < 2


def test_given_tickers_that_cannot_be_ingested_fail_alone(nvidia, run, source, capsys):
    assert run("AAPL", "MSFT", "nvda", "--limit", "1") == 1

    captured = capsys.readouterr()
    assert captured.err.splitlines() == [
        "signals-ingest-calls: AAPL: not in the Validation or Watch Group",
        "signals-ingest-calls: MSFT: no announcements stored; run "
        "`uv run signals-ingest-announcements MSFT` first",
    ]
    assert captured.out.startswith("stored 1 transcripts")
    assert source.asked == ["NVDA 2027Q3"]


def test_an_unknown_ticker_alone_prints_only_its_failure(earnings_database, run, source, capsys):
    assert run("AAPL") == 1

    captured = capsys.readouterr()
    assert (captured.out, len(captured.err.splitlines())) == ("", 1)
    assert source.asked == []


def test_without_any_announcement_the_hint_is_to_ingest_them_first(
    empty_database, run, source, capsys
):
    assert run() == 1

    assert capsys.readouterr().err == (
        "signals-ingest-calls: no announcements are stored yet; run "
        "`uv run signals-ingest-announcements` first\n"
    )
    assert source.asked == []


def test_a_missing_key_is_a_setup_problem(run, source, monkeypatch, capsys):
    monkeypatch.delenv("ALPHA_VANTAGE_KEY")

    assert run() == 2

    assert capsys.readouterr().err.startswith("signals-ingest-calls: ALPHA_VANTAGE_KEY is not set.")


def test_an_unreachable_database_is_a_setup_problem(run, source, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@localhost:1/stock")

    assert run() == 2

    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("signals-ingest-calls: cannot connect to the database at localhost:1 (")
    assert "secret" not in line


def test_a_database_that_cannot_be_read_fails_the_run(nvidia, run, source, monkeypatch, capsys):
    def refuse(conn, ticker):
        raise psycopg.errors.InsufficientPrivilege("permission denied for table announcements")

    monkeypatch.setattr(store, "find_announcements", refuse)

    assert run() == 1

    assert capsys.readouterr().err == (
        "signals-ingest-calls: the database could not list the missing calls "
        "(permission denied for table announcements)\n"
    )
    assert source.asked == []


def test_a_database_that_refuses_the_schema_is_a_setup_problem(empty_database, run, source, capsys):
    with psycopg.connect(empty_database) as conn:
        conn.execute("CREATE VIEW companies AS SELECT 1::bigint AS cik")
    try:
        assert run() == 2
    finally:
        with psycopg.connect(empty_database) as conn:
            conn.execute("DROP VIEW companies")

    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("signals-ingest-calls: the database refused the schema (")
    assert source.asked == []


def test_a_stored_row_of_another_form_fails_its_company_alone(nvidia, run, source, capsys):
    announce(nvidia, "MSFT", 2, count=1)
    with psycopg.connect(nvidia) as conn:
        conn.execute(
            "UPDATE earnings.announcements SET fiscal_quarter = 'Q3 made up' WHERE cik = 2"
        )

    assert run("MSFT", "NVDA", "--limit", "1") == 1

    captured = capsys.readouterr()
    assert captured.err == (
        "signals-ingest-calls: MSFT: a stored Announcement does not have the expected form; "
        "store it again\n"
    )
    assert source.asked == ["NVDA 2027Q3"]


# New Calls: a reading of one can still be In Time

# A Wednesday after the close, and the next Trading Day's close, 16:00 in New York.
JUST_ANNOUNCED = datetime(2026, 12, 16, 21, 5, tzinfo=UTC)
DEADLINE = datetime(2026, 12, 17, 21, 0, tzinfo=UTC)


def test_new_calls_come_before_all_other_work(nvidia, run, source):
    announce(nvidia, "MSFT", 2, newest=JUST_ANNOUNCED)
    announce(nvidia, "OKLO", 3, newest=JUST_ANNOUNCED)

    assert run(now=JUST_ANNOUNCED + timedelta(hours=1)) == 0

    assert source.asked == [
        "MSFT 2027Q3",
        "MSFT 2027Q2",
        "OKLO 2027Q3",
        "OKLO 2027Q2",
        "NVDA 2027Q3",
        "NVDA 2027Q2",
        "MSFT 2027Q1",
        "NVDA 2027Q1",
        "MSFT 2026Q4",
        "NVDA 2026Q4",
        "MSFT EPS",
        "NVDA EPS",
    ]


def test_calls_that_still_count_go_by_their_deadline_with_the_new_ones(
    earnings_database, run, source
):
    """Announced on Tuesday the 8th after the close: entered on the 9th, and its five Trading Days
    end at the 16th's close. The New Call came during the 16th's session, so it has a day more."""
    counted = datetime(2026, 12, 8, 21, 5, tzinfo=UTC)
    announce(earnings_database, "NVDA", 1, newest=datetime(2026, 12, 16, 16, 0, tzinfo=UTC))
    announce(earnings_database, "MSFT", 2, newest=counted)
    # No rule counts a Watch Group call, so only In Time helps it.
    announce(earnings_database, "OKLO", 3, newest=counted)
    close = datetime(2026, 12, 16, 21, 0, tzinfo=UTC)

    assert run("--limit", "4", now=close - timedelta(seconds=1)) == 0

    assert source.asked == ["MSFT 2027Q3", "MSFT 2027Q2", "NVDA 2027Q3", "NVDA 2027Q2"]


def test_a_call_whose_five_days_are_over_waits_for_the_new_ones(earnings_database, run, source):
    announce(earnings_database, "NVDA", 1, newest=datetime(2026, 12, 15, 21, 5, tzinfo=UTC))
    announce(earnings_database, "MSFT", 2, newest=datetime(2026, 12, 8, 21, 5, tzinfo=UTC))
    close = datetime(2026, 12, 16, 21, 0, tzinfo=UTC)

    assert run("--limit", "3", now=close) == 0

    assert source.asked[:2] == ["NVDA 2027Q3", "NVDA 2027Q2"]


def test_of_an_added_companys_calls_before_2027_only_the_newest_is_asked_for(
    earnings_database, run, source
):
    """It is the previous call of the first one that counts; the EPS of none of them is used."""
    announce(earnings_database, "MTSI", 1)
    assert run() == 0
    assert source.asked == ["MTSI 2027Q3"]

    # 2027Q3 was announced in February 2027 now, and 2027Q2 in November.
    announce(earnings_database, "RMBS", 2, newest=datetime(2027, 2, 4, 21, 5, tzinfo=UTC))
    assert run("RMBS", now=datetime(2027, 3, 4, 21, 5, tzinfo=UTC)) == 0
    assert source.asked == ["RMBS 2027Q3", "RMBS 2027Q2", "RMBS EPS"]


def test_each_new_call_brings_its_previous_call(nvidia, run, source):
    announce(nvidia, "NVDA", 1, newest=JUST_ANNOUNCED)
    announce(nvidia, "MSFT", 2, newest=JUST_ANNOUNCED)

    assert run("--limit", "3", now=JUST_ANNOUNCED + timedelta(hours=1)) == 0

    assert source.asked == ["NVDA 2027Q3", "NVDA 2027Q2", "MSFT 2027Q3"]


@pytest.mark.parametrize("named", [(), ("OKLO", "MSFT")])
def test_new_calls_keep_the_groups_order(earnings_database, run, source, named):
    announce(earnings_database, "MSFT", 2, newest=JUST_ANNOUNCED - timedelta(minutes=30), count=1)
    announce(earnings_database, "OKLO", 3, newest=JUST_ANNOUNCED, count=1)

    assert run(*named, now=JUST_ANNOUNCED + timedelta(hours=1)) == 0

    assert source.asked == ["MSFT 2027Q3", "OKLO 2027Q3", "MSFT EPS"]


def test_a_new_calls_previous_transcript_the_source_lacked_is_older_work(
    earnings_database, run, source
):
    """The New Call can be read without it, so it must not take another New Call's request."""
    announce(earnings_database, "MSFT", 2, newest=JUST_ANNOUNCED, count=2)
    announce(earnings_database, "OKLO", 3, newest=JUST_ANNOUNCED, count=1)
    now = JUST_ANNOUNCED + timedelta(hours=1)
    store_no_transcript(earnings_database, 2, "2027Q2", now - timedelta(days=3))

    assert run(now=now) == 0

    assert source.asked == ["MSFT 2027Q3", "OKLO 2027Q3", "MSFT 2027Q2", "MSFT EPS"]


def test_a_new_call_that_failed_before_comes_after_the_others_and_before_older_work(
    nvidia, run, source
):
    announce(nvidia, "MSFT", 2, newest=JUST_ANNOUNCED)
    with psycopg.connect(nvidia) as conn:
        asked_at = JUST_ANNOUNCED - timedelta(days=1)
        store.log_request(conn, 2, "2027Q3", asked_at, answered=False)

    assert run(now=JUST_ANNOUNCED + timedelta(hours=1)) == 0

    assert source.asked[:3] == ["MSFT 2027Q2", "MSFT 2027Q3", "NVDA 2027Q3"]


def test_older_work_leaves_a_request_for_each_new_call_without_a_transcript(
    nvidia, run, source, capsys
):
    announce(nvidia, "MSFT", 2, newest=JUST_ANNOUNCED)
    announce(nvidia, "OKLO", 3, newest=JUST_ANNOUNCED)
    source.answers["MSFT 2027Q3"] = no_transcript("MSFT", "2027Q3")
    source.answers["OKLO 2027Q3"] = message("Error Message", "Invalid API call.")
    # 04:05 and later in New York on the day after, so that all runs share a day's requests.
    start = JUST_ANNOUNCED + timedelta(hours=12)

    assert run("--limit", "8", now=start) == 1

    # Four requests for the New Calls, two for older work, two kept.
    assert source.asked == [
        *["MSFT 2027Q3", "MSFT 2027Q2", "OKLO 2027Q3", "OKLO 2027Q2"],
        *["NVDA 2027Q3", "NVDA 2027Q2"],
    ]
    kept = "kept 2 requests for 2 new calls whose transcript is still missing; stored "
    assert capsys.readouterr().out.startswith(kept)

    # Too early to ask for the two again, and still nothing older takes their place.
    assert run("--limit", "8", now=start + timedelta(hours=1)) == 0
    assert source.asked == []
    assert capsys.readouterr().out.startswith(kept)

    source.answers.clear()
    assert run("--limit", "8", now=start + timedelta(hours=3)) == 0
    assert source.asked == ["MSFT 2027Q3", "OKLO 2027Q3"]
    assert "kept" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("hour", "minute", "asked"),
    [pytest.param(20, 59, 3, id="kept"), pytest.param(21, 0, 4, id="too late to use it")],
)
def test_a_request_is_kept_only_while_a_later_run_that_day_can_use_it(
    nvidia, run, source, hour, minute, asked
):
    """The Airflow DAG runs at 21:00 in New York, and the next request for the call may be made 3
    hours later, from the next day's requests."""
    announce(nvidia, "MSFT", 2, newest=JUST_ANNOUNCED)
    source.answers["MSFT 2027Q3"] = no_transcript("MSFT", "2027Q3")
    now = JUST_ANNOUNCED.astimezone(EASTERN).replace(hour=hour, minute=minute)

    assert run("--limit", "4", now=now) == 0

    assert len(source.asked) == asked


def test_nothing_is_kept_for_a_new_call_whose_transcript_was_found(nvidia, run, source, capsys):
    announce(nvidia, "MSFT", 2, newest=JUST_ANNOUNCED)

    assert run("--limit", "4", now=JUST_ANNOUNCED + timedelta(hours=1)) == 0

    assert source.asked == ["MSFT 2027Q3", "MSFT 2027Q2", "NVDA 2027Q3", "NVDA 2027Q2"]
    assert "kept" not in capsys.readouterr().out


def test_a_quarter_without_a_release_is_no_new_call(nvidia, run, source, capsys):
    """Its date is its 10-Q's or 10-K's, so its deadline is not known."""
    announce(nvidia, "MSFT", 2, newest=JUST_ANNOUNCED)
    with psycopg.connect(nvidia) as conn:
        conn.execute("UPDATE earnings.announcements SET release_text = ' ' WHERE cik = 2")
    source.answers["MSFT 2027Q3"] = no_transcript("MSFT", "2027Q3")

    assert run("--limit", "4", now=JUST_ANNOUNCED + timedelta(hours=1)) == 0

    # The order of work without a deadline, with nothing kept back.
    assert source.asked == ["NVDA 2027Q3", "MSFT 2027Q3", "MSFT 2027Q2", "NVDA 2027Q2"]
    assert "kept" not in capsys.readouterr().out

    assert run(now=JUST_ANNOUNCED + timedelta(hours=5)) == 0
    assert "MSFT 2027Q3" not in source.asked


def test_no_more_is_kept_than_is_left_of_the_day(nvidia, run, source, capsys):
    announce(nvidia, "MSFT", 2, newest=JUST_ANNOUNCED)
    announce(nvidia, "OKLO", 3, newest=JUST_ANNOUNCED)
    for ticker in ("MSFT", "OKLO"):
        source.answers[f"{ticker} 2027Q3"] = no_transcript(ticker, "2027Q3")

    assert run("--limit", "5", now=JUST_ANNOUNCED + timedelta(hours=1)) == 0

    assert len(source.asked) == 4
    assert capsys.readouterr().out.startswith("kept 1 request for 2 new calls ")


def test_a_new_calls_refused_item_waits_three_hours_however_often_it_was_refused(
    earnings_database, run, source
):
    announce(earnings_database, "OKLO", 3, newest=JUST_ANNOUNCED, count=1)
    source.answers["OKLO 2027Q3"] = message("Error Message", "Invalid API call.")
    asked_after = []
    for minutes in range(60, 24 * 60, 30):
        run(now=JUST_ANNOUNCED + timedelta(minutes=minutes))
        assert len(source.asked) <= 1
        if source.asked:
            asked_after.append(minutes / 60)

    assert asked_after == [1, 4, 7, 10, 13, 16, 19, 22]


@pytest.mark.parametrize(
    ("first", "again", "asked"),
    [
        (timedelta(hours=1), timedelta(hours=3, seconds=-1), False),
        (timedelta(hours=1), timedelta(hours=3), True),
        # From one day into the next in New York: hours count, not dates.
        (timedelta(hours=6), timedelta(hours=2), False),
    ],
)
def test_a_new_calls_missing_transcript_is_asked_for_again_after_three_hours(
    earnings_database, run, source, first, again, asked
):
    announce(earnings_database, "OKLO", 3, newest=JUST_ANNOUNCED, count=1)
    source.answers["OKLO 2027Q3"] = no_transcript("OKLO", "2027Q3")
    assert run(now=JUST_ANNOUNCED + first) == 0
    assert source.asked == ["OKLO 2027Q3"]

    assert run(now=JUST_ANNOUNCED + first + again) == 0

    assert source.asked == (["OKLO 2027Q3"] if asked else [])


@pytest.mark.parametrize(
    ("announced_at", "deadline"),
    [
        (JUST_ANNOUNCED, DEADLINE),
        # 16:05 and 16:00 in New York are an hour earlier in UTC in August.
        (datetime(2026, 8, 26, 20, 5, tzinfo=UTC), datetime(2026, 8, 27, 20, 0, tzinfo=UTC)),
    ],
    ids=["winter", "summer"],
)
@pytest.mark.parametrize(
    ("hours", "seconds", "asked"), [(3, -1, True), (3, 0, False), (2.9, -1, False)]
)
def test_the_short_wait_ends_with_the_deadline(
    earnings_database, run, source, announced_at, deadline, hours, seconds, asked
):
    announce(earnings_database, "OKLO", 3, newest=announced_at, count=1)
    source.answers["OKLO 2027Q3"] = no_transcript("OKLO", "2027Q3")
    assert run(now=deadline - timedelta(hours=hours, seconds=1)) == 0
    assert source.asked == ["OKLO 2027Q3"]

    assert run(now=deadline + timedelta(seconds=seconds)) == 0
    assert source.asked == (["OKLO 2027Q3"] if asked else [])

    # Three days by date after the last request, as for any older call.
    assert run(now=deadline + timedelta(days=3)) == 0
    assert source.asked == ["OKLO 2027Q3"]


def test_a_new_calls_missing_eps_result_is_asked_for_once(earnings_database, run, source):
    announce(earnings_database, "NVDA", 1, newest=JUST_ANNOUNCED)
    source.answers["NVDA 2027Q3"] = no_transcript("NVDA", "2027Q3")
    source.answers["NVDA EPS"] = httpx.Response(200, json=OLDER_EPS_ONLY)
    asked = []
    for hours in range(1, 24, 3):
        assert run(now=JUST_ANNOUNCED + timedelta(hours=hours)) == 0
        asked += source.asked

    assert asked.count("NVDA EPS") == 1
    assert asked.count("NVDA 2027Q3") == 8


def test_a_company_announcing_past_the_calendar_fails_alone(nvidia, run, source, capsys):
    late = datetime(2028, 12, 29, 21, 5, tzinfo=UTC)
    announce(nvidia, "MSFT", 2, newest=late)

    assert run(now=late + timedelta(hours=1)) == 1

    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("signals-ingest-calls: MSFT: the NYSE holidays in market_calendar.py")
    assert source.asked[0] == "NVDA 2027Q3"


def test_a_transcript_that_may_be_cut_off_is_used_and_named(
    earnings_database, run, source, capsys, monkeypatch
):
    announce(earnings_database, "OKLO", 3, newest=NOW - timedelta(days=24), count=1)
    source.answers["OKLO 2027Q3"] = transcript_answer("OKLO", "2027Q3", "Hello.")
    doubtful = Verdict(None, Doubt.NO_CLOSING_WORDS)
    monkeypatch.setattr(store, "judge", lambda texts, _: [doubtful for _ in texts])

    assert run("OKLO") == 0

    assert capsys.readouterr().out.endswith(
        "; used, but look at the transcript: OKLO 2027Q3 (the transcript may be cut off, as it has "
        "no closing words at its end)\n"
    )
    with psycopg.connect(earnings_database) as conn:
        assert store.held_transcripts(conn) == {}


def test_only_a_doubtful_transcript_of_this_run_is_named(
    earnings_database, run, source, capsys, monkeypatch
):
    announce(earnings_database, "OKLO", 3, newest=NOW - timedelta(days=24), count=2)
    doubtful = Verdict(None, Doubt.NO_CLOSING_WORDS)
    monkeypatch.setattr(store, "judge", lambda texts, _: [doubtful for _ in texts])
    source.answers["OKLO 2027Q3"] = transcript_answer("OKLO", "2027Q3", "Hello.")
    source.answers["OKLO 2027Q2"] = transcript_answer("OKLO", "2027Q2", "Hello.")

    assert run("OKLO", "--limit", "1") == 0
    assert "look at the transcript: OKLO 2027Q3 (" in capsys.readouterr().out
    assert run("OKLO") == 0

    out = capsys.readouterr().out
    assert "look at the transcript: OKLO 2027Q2 (" in out
    assert "2027Q3" not in out


def test_a_transcript_of_another_call_is_held_and_asked_for_until_the_giving_up_rule(
    earnings_database, run, source, capsys
):
    announce(earnings_database, "OKLO", 3, newest=NOW - timedelta(days=24), count=1)
    source.answers["OKLO 2027Q3"] = transcript_answer("OKLO", "2027Q3", OTHER_CALL)
    assert run("OKLO") == 0
    out = capsys.readouterr().out
    assert out.startswith("stored 0 transcripts and ")
    assert out.endswith(
        "; held and not used: OKLO 2027Q3 (the source sent another call's transcript, as it calls "
        "itself a post-earnings or follow-up call)\n"
    )
    with psycopg.connect(earnings_database) as conn:
        assert store.held_transcripts(conn) == {("OKLO", "2027Q3"): HoldReason.FOLLOW_UP_CALL}
        assert store.find_transcript(conn, "OKLO", "2027Q3") is None

    assert asked_on_days(run, source, "OKLO 2027Q3", NOW, 40) == [3, 6]


def test_the_right_transcript_takes_the_place_of_a_held_one(nvidia, run, source):
    source.answers["NVDA 2027Q2"] = transcript_answer("NVDA", "2027Q2", OTHER_CALL)
    assert run() == 0
    source.answers.clear()
    later = NOW + timedelta(days=3)

    assert run(now=later) == 0

    assert source.asked == ["NVDA 2027Q2"]
    with psycopg.connect(nvidia) as conn:
        assert store.held_transcripts(conn) == {}
        assert store.find_transcript(conn, "NVDA", "2027Q2") is not None
        versions = store.transcript_versions(conn)["NVDA", "2027Q2"].versions
    assert versions == [(NOW, HoldReason.FOLLOW_UP_CALL), (later, None)]
