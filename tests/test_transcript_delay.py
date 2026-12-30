"""Seam: scripts/transcript_delay.py, run on made-up calls in the test database."""

import importlib.util
import re
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import psycopg
import pytest
from signals_fixtures import OTHER_CALL, call, change_log

from earnings_signals import store
from earnings_signals.calls import Announcement, Transcript
from stock_agent.db import Company

SCRIPT = Path(__file__).parents[1] / "scripts" / "transcript_delay.py"
spec = importlib.util.spec_from_file_location("transcript_delay", SCRIPT)
assert spec is not None and spec.loader is not None
transcript_delay = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = transcript_delay
spec.loader.exec_module(transcript_delay)

QUARTER = "2027Q4"
# A Tuesday, 16:20 in New York. In Time until Wednesday's close, 21:00 UTC on the 13th; the
# counting deadline is five Trading Days later, on the 21st, since the 18th is a holiday.
ANNOUNCED = datetime(2027, 1, 12, 21, 20, tzinfo=UTC)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 1, day, hour, minute, tzinfo=UTC)


class Calls:
    """One call of NVDA, or of another Company, and what happened to it."""

    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn

    def company(self, cik: int, ticker: str) -> None:
        store.add_company(self.conn, Company(cik=cik, ticker=ticker, name=f"{ticker} (made up)"))

    def announce(
        self, when: datetime = ANNOUNCED, *, cik: int = 1, ticker: str = "NVDA", release="Results."
    ) -> None:
        announcement = Announcement(
            ticker=ticker,
            fiscal_quarter=QUARTER,
            period_end=date(2026, 12, 31),
            announced_at=when,
            accession_number=f"{cik:010d}-27-000001",
            release_text=release,
        )
        store.save_announcement(self.conn, cik, announcement)

    def look(self, when: datetime, *lines: str, cik: int = 1) -> None:
        """One answered request, as Ingestion stores it; without `lines` the source had none."""
        found = (
            call(QUARTER, *lines)
            if lines
            else Transcript(ticker="NVDA", fiscal_quarter=QUARTER, turns=[])
        )
        store.save_transcript(self.conn, cik, found, when)
        store.log_request(self.conn, cik, QUARTER, when, answered=True)

    def fail(self, when: datetime, *, unreached: bool, cik: int = 1) -> None:
        item = f"{QUARTER} unreached" if unreached else QUARTER
        store.log_request(self.conn, cik, item, when, answered=False)


@pytest.fixture
def calls(earnings_database):
    with psycopg.connect(earnings_database, autocommit=True) as conn:
        yield Calls(conn)


@pytest.fixture
def report(capsys):
    def run(*argv: str) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
        """The cells of each call by ticker, and the summary's figures by their label."""
        assert transcript_delay.main([*argv]) == 0
        cells = [re.split(r"  +", line.strip()) for line in capsys.readouterr().out.splitlines()]
        rows = {c[0].split()[0]: c[1:] for c in cells if re.match(r"[A-Z]+ \d{4}Q\d$", c[0])}
        return rows, {c[0]: c[1:] for c in cells if len(c) == 4}

    return run


def test_found_on_the_first_look_has_only_an_upper_bound(calls, report):
    calls.announce()
    calls.look(at(13, 5, 30), "Hello.")

    rows, _ = report()

    assert rows["NVDA"][:5] == [
        "validation",
        "2027-01-12 16:20",
        "none",
        "2027-01-13 00:30",
        "up to 9",
    ]


def test_found_later_is_an_interval_rounded_outwards(calls, report):
    calls.announce()
    calls.look(at(13, 1, 30))
    calls.look(at(13, 5, 30))
    calls.look(at(14, 5, 30), "Hello.")

    rows, summary = report()

    # 8 hours 10 minutes and 32 hours 10 minutes.
    assert rows["NVDA"][2:6] == ["2027-01-13 00:30", "2027-01-14 00:30", "over 8, up to 33", "no"]
    assert summary["Found on the first look"] == ["0", "0", "0"]
    assert summary["Found later"] == ["1", "0", "1"]


def test_the_look_that_found_it_is_no_look_without_it(calls, report):
    """Also when the find's own time was not kept, and the time it was stored stands for it."""
    calls.announce()
    calls.look(at(13, 5, 30), "Hello.")
    change_log(
        calls.conn,
        "UPDATE earnings.source_history SET fetched_at = NULL, recorded_at = %s"
        " WHERE source = 'transcripts'",
        (at(13, 5, 42),),
    )

    rows, summary = report()

    assert rows["NVDA"][2:5] == ["none", "2027-01-13 00:42", "up to 9"]
    assert summary["Found on the first look"] == ["1", "0", "1"]


def test_a_held_transcript_is_not_found_until_a_usable_one_comes(calls, report):
    calls.announce()
    calls.look(at(13, 5, 30), OTHER_CALL)

    rows, summary = report()
    assert rows["NVDA"][2:6] == ["2027-01-13 00:30", "none", "over 8", "-"]
    assert summary["Not found yet"] == ["1", "0", "1"]

    # The source sends the same one again, and then the right one.
    calls.look(at(14, 5, 30), OTHER_CALL)
    calls.look(at(15, 5, 30), "Hello.")

    rows, _ = report()
    assert rows["NVDA"][2:5] == ["2027-01-14 00:30", "2027-01-15 00:30", "over 32, up to 57"]


def test_the_first_usable_transcript_is_the_find_whatever_comes_after(calls, report):
    calls.announce()
    calls.look(at(13, 5, 30), "Hello.")
    calls.look(at(14, 5, 30), "Hello again.")
    calls.look(at(15, 5, 30), OTHER_CALL)

    rows, _ = report()

    assert rows["NVDA"][2:5] == ["none", "2027-01-13 00:30", "up to 9"]


def test_a_transcript_released_by_a_later_verdict_was_found_when_it_was_fetched(calls, report):
    calls.announce()
    calls.look(at(13, 5, 30), OTHER_CALL)
    calls.look(at(14, 5, 30), OTHER_CALL)
    calls.conn.execute(
        "INSERT INTO earnings.transcript_verdicts (history_id, rule, rule_since, held)"
        " SELECT history_id, rule, rule_since, NULL FROM earnings.transcript_verdicts"
    )

    rows, _ = report()

    assert rows["NVDA"][2:5] == ["none", "2027-01-13 00:30", "up to 9"]


@pytest.mark.parametrize("unreached", [True, False], ids=["not reached", "no usable answer"])
def test_a_request_without_an_answer_is_no_look(calls, report, unreached):
    calls.announce()
    calls.fail(at(13, 1, 30), unreached=unreached)

    rows, summary = report()
    assert rows["NVDA"][2:5] == ["none", "none", "asked, never answered"]
    assert summary["Asked, never answered"] == ["1", "0", "1"]

    calls.look(at(13, 5, 30), "Hello.")

    rows, _ = report()
    assert rows["NVDA"][2:5] == ["none", "2027-01-13 00:30", "up to 9"]


def test_a_call_that_was_never_asked_for(calls, report):
    calls.announce()

    rows, summary = report()

    assert rows["NVDA"][2:] == ["none", "none", "never asked", "-", "none", "-", "-"]
    assert summary["Never asked"] == ["1", "0", "1"]
    assert summary["Median of the upper bounds, in hours"] == ["-", "-", "-"]


def test_the_present_announcement_time_counts(calls, report):
    calls.announce()
    calls.look(at(13, 1, 30))
    calls.look(at(14, 5, 30), "Hello.")
    # Corrected: the first look now lies before the announcement, and is none.
    calls.announce(at(13, 21, 0))

    rows, _ = report()
    assert rows["NVDA"][1:6] == ["2027-01-13 16:00", "none", "2027-01-14 00:30", "up to 9", "yes"]

    # And now the find itself does.
    calls.announce(at(14, 21, 0))

    rows, summary = report()
    assert rows["NVDA"][4:6] == ["not known: found before the announcement", "-"]
    assert summary["Found before the announcement"] == ["1", "0", "1"]
    assert summary["Found on the first look"] == ["0", "0", "0"]
    assert summary["Could have been In Time"] == ["0", "0", "0"]
    assert summary["Median of the upper bounds, in hours"] == ["-", "-", "-"]


@pytest.mark.parametrize(
    ("found_at", "in_time"), [(at(13, 20, 59), "yes"), (at(13, 21), "no")], ids=["before", "at"]
)
def test_a_find_before_the_in_time_deadline_could_have_been_in_time(
    calls, report, found_at, in_time
):
    calls.announce()
    calls.look(found_at, "Hello.")

    rows, summary = report()

    assert rows["NVDA"][5] == in_time
    assert summary["Could have been In Time"][0] == ("1" if in_time == "yes" else "0")


@pytest.mark.parametrize(
    ("read_at", "in_time", "counted"),
    [
        (at(13, 20, 59), "yes", "yes"),
        (at(13, 21), "no", "yes"),
        (at(21, 20, 59), "no", "yes"),
        (at(21, 21), "no", "no"),
    ],
    ids=["in time", "at that deadline", "before the counting deadline", "at the counting deadline"],
)
def test_the_first_reading_against_both_deadlines(
    calls, report, reading, read_at, in_time, counted
):
    calls.announce()
    calls.look(at(13, 5, 30), "Hello.")
    of_call = reading.model_copy(update={"fiscal_quarter": QUARTER})
    store.save_reading(calls.conn, 1, of_call, read_at)
    # Read again later, which changes nothing.
    store.save_reading(calls.conn, 1, of_call, at(28, 12))

    rows, summary = report()

    assert rows["NVDA"][-2:] == [in_time, counted]
    assert summary["Read In Time"][0] == ("1" if in_time == "yes" else "0")
    assert summary["Read before the counting deadline"][0] == ("1" if counted == "yes" else "0")


def test_a_reading_of_a_held_transcript_is_no_reading_of_the_call(calls, report, reading):
    calls.announce()
    of_call = reading.model_copy(update={"fiscal_quarter": QUARTER})
    calls.look(at(13, 5, 30), OTHER_CALL)
    store.save_reading(calls.conn, 1, of_call, at(13, 6))
    calls.look(at(14, 5, 30), "Hello.")
    store.save_reading(calls.conn, 1, of_call, at(14, 6))

    rows, _ = report()

    assert rows["NVDA"][-3:] == ["2027-01-14 01:00", "no", "yes"]


def test_calls_by_announcement_and_the_summary_by_group(calls, report):
    calls.company(2, "MU")
    calls.company(3, "AVAV")
    calls.company(4, "AMD")
    calls.company(5, "TSLA")
    calls.announce(at(14, 21, 45), cik=2, ticker="MU")
    calls.look(at(15, 1), "Micro.", cik=2)
    calls.announce(cik=3, ticker="AVAV")
    calls.look(at(13, 7, 20), "Avian.", cik=3)
    calls.announce(at(14, 21, 30))
    calls.look(at(15, 21, 30), "Hello.")
    # Dated by its 10-Q, since it has no release; and one of neither group.
    calls.announce(cik=4, ticker="AMD", release="")
    calls.announce(cik=5, ticker="TSLA")

    rows, summary = report()

    assert list(rows) == ["AVAV", "NVDA", "MU"]
    assert summary["Calls"] == ["2", "1", "3"]
    # Of 4 and 24 hours; of 10; and of all three.
    assert summary["Median of the upper bounds, in hours"] == ["up to 14", "up to 10", "up to 10"]


def test_since_is_a_day_in_new_york(calls, report):
    calls.company(2, "MU")
    # The last minute of 2026 and the first of 2027 there.
    calls.announce(at(1, 4, 59))
    calls.announce(at(1, 5), cik=2, ticker="MU")

    assert list(report()[0]) == ["MU"]
    assert list(report("--since", "2026-12-31")[0]) == ["NVDA", "MU"]


def test_an_added_companys_call_from_before_2027_is_not_of_the_group(calls, report):
    calls.company(2, "BOX")
    calls.announce(at(1, 4, 59), cik=2, ticker="BOX")
    calls.announce(at(1, 4, 59))

    assert list(report("--since", "2026-12-01")[0]) == ["NVDA"]


def test_it_says_what_limits_it_and_shows_no_score_or_signal(calls, reading, capsys):
    calls.announce()
    calls.look(at(13, 5, 30), "Hello.")
    of_call = reading.model_copy(update={"fiscal_quarter": QUARTER})
    store.save_reading(calls.conn, 1, of_call, at(13, 6))

    assert transcript_delay.main([]) == 0

    out = capsys.readouterr().out
    assert "with the start of its run" in out
    assert "not the end of the call" in out
    assert not re.search(r"score|flag|caution|signal|customer.delay|warn", out, re.IGNORECASE)


def test_the_database_refuses_it_every_write(calls, monkeypatch, capsys):
    calls.announce()

    def write(conn, since):
        conn.execute("DELETE FROM earnings.source_requests")
        return []

    monkeypatch.setattr(transcript_delay, "find_delays", write)

    assert transcript_delay.main([]) == 1
    assert "read-only transaction" in capsys.readouterr().err


def test_an_unreachable_database_is_one_line(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@localhost:1/stock")

    assert transcript_delay.main([]) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("transcript_delay: cannot connect to the database at localhost")
    assert captured.err.count("\n") == 1
    assert "secret" not in captured.err


def test_a_failed_query_is_one_line(calls, capsys):
    calls.conn.execute("ALTER TABLE earnings.source_requests RENAME COLUMN answered TO other")
    calls.announce()

    assert transcript_delay.main([]) == 1

    error = capsys.readouterr().err
    assert error.startswith("transcript_delay: the database could not list the calls (")
    assert error.count("\n") == 1


def test_an_unchecked_transcript_is_one_line(calls, capsys):
    calls.announce()
    calls.look(at(13, 5, 30), "Hello.")
    change_log(calls.conn, "DELETE FROM earnings.transcript_verdicts")

    assert transcript_delay.main([]) == 2

    error = capsys.readouterr().err
    assert error.startswith("transcript_delay: stored transcripts have not been checked")
    assert error.count("\n") == 1


def test_a_call_outside_the_listed_holidays_is_one_line(calls, capsys):
    calls.announce(datetime(2028, 12, 31, 12, tzinfo=UTC))

    assert transcript_delay.main([]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("transcript_delay: the NYSE holidays")
    assert captured.err.count("\n") == 1
