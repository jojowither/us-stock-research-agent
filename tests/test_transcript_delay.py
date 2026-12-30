"""Seam: scripts/transcript_delay.py, run on made-up calls in the test database."""

import importlib.util
import re
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from signals_fixtures import OTHER_CALL, call, change_log

from earnings_signals import store
from earnings_signals.calls import Announcement, Transcript
from earnings_signals.readings import instructions_hash
from earnings_signals.signals import VALIDATED_MODEL, CallReading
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


AFTER_BOTH = at(28, 12)


class Calls:
    """One call of NVDA, or of another Company, and what happened to it."""

    def __init__(self, conn: psycopg.Connection, reading: CallReading) -> None:
        self.conn, self.reading = conn, reading

    def company(self, cik: int, ticker: str) -> None:
        store.add_company(self.conn, Company(cik=cik, ticker=ticker, name=f"{ticker} (made up)"))

    def announce(
        self,
        when: datetime = ANNOUNCED,
        *,
        cik: int = 1,
        ticker: str = "NVDA",
        release: str = "Results.",
        quarter: str = QUARTER,
    ) -> None:
        announcement = Announcement(
            ticker=ticker,
            fiscal_quarter=quarter,
            period_end=date(2026, 12, 31),
            announced_at=when,
            accession_number=f"{cik:010d}-27-000001",
            release_text=release,
        )
        store.save_announcement(self.conn, cik, announcement)

    def look(self, when: datetime, *lines: str, cik: int = 1, quarter: str = QUARTER) -> None:
        """One answered request, as Ingestion stores it; without `lines` the source had none."""
        found = (
            call(quarter, *lines)
            if lines
            else Transcript(ticker="NVDA", fiscal_quarter=quarter, turns=[])
        )
        store.save_transcript(self.conn, cik, found, when)
        store.log_request(self.conn, cik, quarter, when, answered=True)

    def fail(self, when: datetime, *, unreached: bool, cik: int = 1) -> None:
        item = f"{QUARTER} unreached" if unreached else QUARTER
        store.log_request(self.conn, cik, item, when, answered=False)

    def read(self, when: datetime, *, cik: int = 1, **changes) -> None:
        """A reading that counts, unless `changes` say otherwise."""
        fields = {
            "fiscal_quarter": QUARTER,
            "model": VALIDATED_MODEL,
            "instructions_hash": instructions_hash(),
            "release_accession": f"{cik:010d}-27-000001",
        }
        store.save_reading(self.conn, cik, self.reading.model_copy(update=fields | changes), when)


@pytest.fixture
def calls(earnings_database, reading):
    with psycopg.connect(earnings_database, autocommit=True) as conn:
        yield Calls(conn, reading)


class Report:
    """Runs the script. Gives the cells of each call by ticker, and the summary's figures by their
    label; the whole text of the last run is in `out`."""

    def __init__(self, capsys: pytest.CaptureFixture[str]) -> None:
        self.capsys, self.out = capsys, ""

    def __call__(
        self, *argv: str, now: datetime = AFTER_BOTH
    ) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
        assert transcript_delay.main([*argv], clock=lambda: now) == 0
        self.out = self.capsys.readouterr().out
        cells = [re.split(r"  +", line.strip()) for line in self.out.splitlines()]
        rows = {c[0].split()[0]: c[1:] for c in cells if re.match(r"[A-Z]+ \d{4}Q\d$", c[0])}
        return rows, {c[0]: c[1:] for c in cells if len(c) in (2, 4)}


@pytest.fixture
def report(capsys):
    return Report(capsys)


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

    assert rows["NVDA"][2:] == ["none", "none", "never asked", "-", "-", "none", "-", "-"]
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
    assert rows["NVDA"][4:7] == ["not known: found before the announcement", "yes", "yes"]
    assert summary["Found before the announcement"] == ["1", "0", "1"]
    assert summary["Found on the first look"] == ["0", "0", "0"]
    assert summary["Median of the upper bounds, in hours"] == ["-", "-", "-"]


@pytest.mark.parametrize(
    ("found_at", "in_time"), [(at(13, 20, 59), "yes"), (at(13, 21), "no")], ids=["before", "at"]
)
def test_a_find_before_the_in_time_deadline(calls, report, found_at, in_time):
    calls.announce()
    calls.look(found_at, "Hello.")

    rows, summary = report()

    assert rows["NVDA"][5] == in_time
    assert summary["Found before the In Time deadline"][0] == ("1" if in_time == "yes" else "0")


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
def test_the_reading_that_counts_against_both_deadlines(calls, report, read_at, in_time, counted):
    calls.announce()
    calls.look(at(13, 5, 30), "Hello.")
    # The product does not count one of other instructions, however early.
    calls.read(at(13, 6), instructions_hash="older")
    calls.read(read_at)
    # Read again later, which changes nothing.
    calls.read(at(27, 12))

    rows, summary = report()

    assert rows["NVDA"][-3:] == [f"{read_at - timedelta(hours=5):%Y-%m-%d %H:%M}", in_time, counted]
    assert summary["Read In Time"][0] == ("1" if in_time == "yes" else "0")
    assert summary["Read before the counting deadline"][0] == ("1" if counted == "yes" else "0")


def test_a_call_whose_readings_do_not_count_says_so(calls, report):
    calls.announce()
    calls.look(at(13, 5, 30), "Hello.")
    calls.read(at(13, 6), instructions_hash="older")

    rows, summary = report()

    assert rows["NVDA"][-3:] == ["read under other instructions", "-", "-"]
    assert summary["Read In Time"][0] == summary["Read before the counting deadline"][0] == "0"
    assert "NVDA 2027Q4: read under other instructions" in report.out.splitlines()


def test_a_reading_from_before_the_log_proves_no_time(calls, report):
    calls.announce()
    calls.look(at(13, 5, 30), "Hello.")
    calls.read(at(13, 6))
    change_log(calls.conn, "UPDATE earnings.call_reading_log SET migrated = true")

    rows, _ = report()

    assert rows["NVDA"][-3:] == ["2027-01-13 01:00", "no", "no"]
    assert "NVDA 2027Q4: read before there was a log that keeps the time" in report.out


def test_a_reading_in_an_older_format_or_from_before_the_announcement_has_its_reason(calls, report):
    calls.announce()
    calls.look(at(13, 5, 30), "Hello.")
    calls.conn.execute(
        "INSERT INTO earnings.call_reading_log (cik, fiscal_quarter, reading, read_at)"
        " VALUES (1, %s, '{}', %s)",
        (QUARTER, at(13, 6)),
    )

    report()
    assert "NVDA 2027Q4: its reading does not count (older_format)" in report.out

    calls.read(at(13, 7))
    calls.announce(at(13, 12))

    report()
    assert "NVDA 2027Q4: read before the announcement as it is stored now" in report.out


@pytest.mark.parametrize(
    ("found_at", "cell"), [(at(21, 20, 59), "yes"), (at(21, 21), "no")], ids=["before", "at"]
)
def test_only_a_find_before_the_counting_deadline_can_be_missed(calls, report, found_at, cell):
    calls.announce()
    calls.look(found_at, "Hello.")

    rows, summary = report()

    assert rows["NVDA"][6] == cell
    found = cell == "yes"
    assert summary["Found before it"] == ["1" if found else "0"]
    assert summary["Not found before it"] == ["0" if found else "1"]
    assert summary["Share"] == ["0.0%" if found else "-"]
    assert ("NVDA 2027Q4: ready to read" in report.out) == found


def test_the_share_read_before_the_counting_deadline_and_why_not(calls, report):
    for cik, ticker in enumerate(["MU", "AMD", "INTC", "AVAV"], start=2):
        calls.company(cik, ticker)
        calls.announce(cik=cik, ticker=ticker)
        calls.look(at(13, 5, 30), f"{ticker}.", cik=cik)
    calls.announce()
    calls.look(at(13, 5, 30), "Hello.")
    calls.read(at(14, 6))
    calls.read(at(14, 6), cik=2, ticker="MU")
    calls.read(at(22, 6), cik=3, ticker="AMD")
    # INTC waits for the call before it, and AVAV is of the Watch Group.
    calls.announce(at(1, 12), cik=4, ticker="INTC", quarter="2027Q3")

    _, summary = report()

    assert summary["Found before it"] == ["4"]
    assert summary["Of these, read before it"] == ["2"]
    assert summary["Share"] == ["50.0%"]
    lines = report.out.splitlines()
    assert "AMD 2027Q4: read too late, 2027-01-22 01:00" in lines
    assert "INTC 2027Q4: waits for the 2027Q3 transcript" in lines
    assert not any(line.startswith(("AVAV 2027Q4:", "MU 2027Q4:")) for line in lines)


def test_the_share_is_never_rounded_up(calls, report):
    for cik, ticker in enumerate(["MU", "AMD"], start=2):
        calls.company(cik, ticker)
        calls.announce(cik=cik, ticker=ticker)
        calls.look(at(13, 5, 30), f"{ticker}.", cik=cik)
        calls.read(at(14, 6), cik=cik, ticker=ticker)
    calls.announce()
    calls.look(at(13, 5, 30), "Hello.")

    assert report()[1]["Share"] == ["66.6%"]


def test_a_call_before_its_counting_deadline_is_open(calls, report):
    calls.company(2, "MU")
    calls.announce()
    calls.look(at(13, 5, 30), "Hello.")
    calls.announce(cik=2, ticker="MU")
    calls.look(at(13, 5, 30), "Micro.", cik=2)
    calls.read(at(14, 6), cik=2, ticker="MU")

    rows, summary = report(now=at(21, 20, 59))

    assert rows["NVDA"][-1] == "still open"
    assert rows["MU"][-1] == "yes"
    assert summary["Still open, so not counted below"] == ["2"]
    assert summary["Found before it"] == ["0"]
    assert summary["Share"] == ["-"]
    assert "NVDA 2027Q4:" not in report.out

    rows, summary = report(now=at(21, 21))

    assert rows["NVDA"][-1] == "-"
    assert summary["Still open, so not counted below"] == ["0"]
    assert summary["Share"] == ["50.0%"]


def test_requests_and_transcripts_of_other_items_are_not_the_calls(calls, report):
    calls.announce(at(4, 12), quarter="2027Q3")
    calls.look(at(5, 12), "The call before.", quarter="2027Q3")
    calls.announce()
    # Its own first look comes after requests for the EPS results and for the quarter before.
    store.log_request(calls.conn, 1, store.EPS_ITEM, at(13, 1), answered=True)
    store.log_request(calls.conn, 1, "2027Q3", at(13, 2), answered=True)

    rows, _ = report("--since", "2027-01-12")
    assert rows["NVDA"][2:5] == ["none", "none", "never asked"]

    calls.look(at(13, 5, 30), "Hello.")

    rows, _ = report("--since", "2027-01-12")
    assert rows["NVDA"][2:5] == ["none", "2027-01-13 00:30", "up to 9"]


def test_a_failure_from_before_the_announcement_is_not_of_this_call(calls, report):
    calls.announce()
    calls.fail(at(12, 12), unreached=True)

    assert report()[0]["NVDA"][4] == "never asked"


def test_until_is_the_last_day_in_new_york(calls, report):
    calls.company(2, "MU")
    # The last minute of the 20th and the first of the 21st there.
    calls.announce(at(21, 4, 59))
    calls.announce(at(21, 5), cik=2, ticker="MU")

    assert list(report("--until", "2027-01-20")[0]) == ["NVDA"]
    assert list(report("--until", "2027-01-21")[0]) == ["NVDA", "MU"]


def test_calls_without_a_release_are_named_by_group(calls, report):
    calls.company(2, "MU")
    calls.company(3, "AVAV")
    calls.announce()
    calls.announce(cik=3, ticker="AVAV", release="")

    report()
    left_out = "Left out, without a release and dated by a 10-Q or 10-K alone: "
    assert f"{left_out}Validation Group 0; Watch Group 1 (AVAV 2027Q4)" in report.out

    calls.announce(cik=2, ticker="MU", release="")
    calls.announce(at(25, 12), cik=3, ticker="AVAV", release="")

    report("--until", "2027-01-20")
    assert f"{left_out}Validation Group 1 (MU 2027Q4); Watch Group 0" in report.out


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


def test_it_says_what_limits_it_and_shows_no_score_or_signal(calls, capsys):
    calls.announce()
    calls.look(at(13, 5, 30), "Hello.")
    calls.read(at(13, 6))

    assert transcript_delay.main([]) == 0

    out = capsys.readouterr().out
    assert "with the start of its run" in out
    assert "not the end of the call" in out
    assert "leaves out the calls not found yet" in out
    assert "at least" in out
    assert not re.search(r"score|flag|caution|signal|customer.delay|warn", out, re.IGNORECASE)


def test_the_database_refuses_it_every_write(calls, monkeypatch, capsys):
    calls.announce()

    def write(*args):
        args[0].execute("DELETE FROM earnings.source_requests")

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
