"""Calls around 2027-01-01, when the Peers change: measured, shown and exported from made-up
prices."""

import csv
from datetime import date
from hashlib import sha256
from pathlib import Path

import psycopg
import pytest
from test_validation import CHIPS, Market, latest_report

from earnings_signals import stopping_rule, store, validation, validation_export
from earnings_signals import validation_recompute as recompute
from earnings_signals.published import published_numbers
from earnings_signals.stopping_rule import COUNTED_AFTER
from earnings_signals.validation_report import CallResult, ValidationReport

LAST_DAY, FIRST_DAY = date(2026, 12, 31), date(2027, 1, 1)
# Both are entered on the 4th, so their five days end on the 11th.
EXIT = date(2027, 1, 11)
OLD, NEW, ADDED, PEER = "NVDA", "AVGO", "MTSI", "SITM"


@pytest.fixture
def conn(empty_database):
    with psycopg.connect(empty_database, autocommit=True) as conn:
        store.apply_schema(conn)
        yield conn


@pytest.fixture
def market(conn) -> Market:
    """A call on either side of the change, and one added Company with prices that rises 26%, one
    percent of the 26 Peers' sum of returns each."""
    market = Market(conn, last=date(2027, 1, 13), first=date(2026, 6, 1))
    market.add(ADDED, PEER)
    market.announce(OLD, LAST_DAY)
    market.announce(NEW, FIRST_DAY)
    market.step(PEER, date(2027, 1, 6), "1.26")
    return market


def validated(market: Market) -> ValidationReport:
    market.save_prices()
    assert validation.main([]) == 0
    return latest_report(market.conn)


def of(report: ValidationReport, ticker: str) -> CallResult:
    [call] = [call for call in report.measured if call.ticker == ticker]
    return call


def note(report: ValidationReport, start: str) -> str:
    [found] = [note for note in report.notes if note.startswith(start)]
    return found


def test_a_call_is_compared_with_the_industry_of_its_day(market):
    report = validated(market)

    before, after = of(report, OLD), of(report, NEW)
    assert (before.entry_day, before.main.exit_day) == (after.entry_day, after.main.exit_day)
    assert before.main.exit_day == EXIT
    assert {peer.ticker for peer in before.peers} == {*CHIPS} - {OLD}
    assert before.main.relative == 0
    assert {peer.ticker for peer in after.peers} == {*CHIPS, ADDED, PEER} - {NEW}
    assert after.main.relative == pytest.approx(-1)
    assert "Compared with the larger industry: 1 of 2." in note(report, "The Peers changed on")


def test_peers_without_a_price_are_left_out_by_name(market):
    left_out = note(validated(market), "Peers left out of a call's mean")

    # The call of 2026 needs none of them, and those with prices are not named.
    without = left_out.split("without any stored price: ")[1].removesuffix(".").split()
    assert len(without) == 31 - 2
    assert not {ADDED, PEER} & {*without}


def test_an_added_company_counts_from_its_first_call_of_2027(market):
    market.announce(PEER, LAST_DAY, flagged=True)
    market.announce(ADDED, FIRST_DAY)

    report = validated(market)

    assert {call.ticker for call in report.measured} == {OLD, NEW, ADDED}
    # Of each first Company the quarter before was announced too, and nobody read it. That of the
    # added ones is not even counted as missing.
    assert report.excluded == {"no reading": 2}
    assert report.coverage is not None
    assert sum(coverage.announced for coverage in report.coverage) == 5


def test_a_call_waits_for_a_peer_whose_prices_end_too_early(market):
    market.missing |= {(ADDED, day) for day in market.days if day >= date(2027, 1, 8)}

    report = validated(market)

    # The call of 2026 does not need the added Company.
    assert [call.ticker for call in report.measured] == [OLD]
    assert report.excluded == {"no reading": 2, validation.PRICES_BEHIND: 1}
    assert report.prices_awaited is not None
    [awaited] = report.prices_awaited
    assert (awaited.ticker, awaited.last_price_on) == (ADDED, date(2027, 1, 7))
    assert [str(call) for call in awaited.calls] == [f"{NEW} 2026Q1"]
    assert awaited.holds_decision


def test_signals_validate_ends_with_what_to_do_about_a_share_whose_prices_end(market, capsys):
    market.missing |= {(ADDED, day) for day in market.days if day >= date(2027, 1, 8)}

    validated(market)

    told = capsys.readouterr().out.split("\n\n")[-1]
    assert told == (
        "WAITING FOR PRICES: 1 call is not measured, and no decision can be made.\n"
        f"- {ADDED} has no price after 2027-01-07: {NEW} 2026Q1 waits for it.\n"
        "Run `uv run stock-ingest-prices` first. A share that still has none afterwards may be no "
        "longer listed. Then enter its last Trading Day, from its Form 25 at the SEC, in DELISTED "
        "in src/earnings_signals/groups.py and run `uv run signals-validate` again. If that is the "
        "day of its last price:\n"
        f'    "{ADDED}": date(2027, 1, 7),\n'
    )


def test_a_decision_that_is_made_is_not_said_to_be_held_back(market):
    market.missing |= {(ADDED, day) for day in market.days if day >= date(2027, 1, 8)}
    report = validated(market)
    assert report.card is not None
    card = report.card.model_copy(update={"decided_on": date(2027, 1, 12)})

    told = validation.summarize(report.model_copy(update={"card": card}), EXIT)

    assert "WAITING FOR PRICES: 1 call is not measured.\n" in told


def test_a_call_that_does_not_count_holds_no_decision_back(market, monkeypatch):
    market.missing |= {(ADDED, day) for day in market.days if day >= date(2027, 1, 8)}
    monkeypatch.setattr(stopping_rule, "COUNTED_AFTER", date(2027, 1, 1))

    [awaited] = validated(market).prices_awaited or []

    # The call that waits is announced on the last day that does not count.
    assert not awaited.holds_decision


def test_a_call_that_waits_for_prices_holds_the_decision_back(market, monkeypatch):
    passed_on = {}

    def signal_card(*args, **kwargs):
        passed_on.update(kwargs)
        return real(*args, **kwargs)

    real = validation.signal_card
    monkeypatch.setattr(validation, "signal_card", signal_card)
    assert LAST_DAY > COUNTED_AFTER

    assert validated(market).prices_awaited == []
    assert passed_on["waits_for_prices"] is False
    with psycopg.connect(market.conn.info.dsn, password="stock") as conn:
        conn.execute(
            "DELETE FROM share_prices WHERE cik = %s AND trading_day >= %s",
            (market.ciks[ADDED], EXIT),
        )
    assert validation.main([]) == 0
    assert passed_on["waits_for_prices"] is True


def test_a_delisted_company_is_a_peer_until_its_last_day_and_named(market, monkeypatch):
    last_day = date(2027, 1, 7)
    market.missing |= {(ADDED, day) for day in market.days if day > last_day}
    monkeypatch.setitem(validation.DELISTED, ADDED, last_day)

    report = validated(market)

    assert ADDED not in {peer.ticker for peer in of(report, NEW).peers}
    assert f"{ADDED} (1 call)" in note(report, "Peers left out of a call's mean")
    gone = note(report, "Delisted since it was chosen")
    assert f"{ADDED} (last on 2027-01-07)" in gone


def test_the_pages_compare_a_reaction_with_the_same_peers(market):
    # Between the close before the release and the entry of both calls.
    market.step(PEER, date(2027, 1, 4), "1.26")
    market.save_prices()
    announced = [store.find_announcements(market.conn, ticker)[-1] for ticker in (OLD, NEW)]

    numbers = published_numbers(market.conn, announced, 10_000)

    before, after = (numbers[a.ticker, a.fiscal_quarter] for a in announced)
    assert (before.reaction_vs_peers, after.reaction_vs_peers) == (0, pytest.approx(-1))
    # 29 of the 31 added Companies have no price.
    assert (before.peers_with_prices, before.peers) == (24, 24)
    assert (after.peers_with_prices, after.peers) == (26, 55)


@pytest.fixture
def export(market, tmp_path) -> Path:
    validated(market)
    folder = tmp_path / "export"
    assert validation_export.main([str(folder)]) == 0
    return folder


def change(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert text.count(old) == 1
    path.write_text(text.replace(old, new))


def test_the_export_says_who_is_a_peer_from_when(export):
    with (export / "group.csv").open(newline="") as file:
        rows = {row["ticker"]: row for row in csv.DictReader(file)}

    assert len(rows) == 150
    assert (rows[OLD]["industry"], rows[OLD]["peer_from"]) == ("semiconductors", "")
    assert rows[ADDED]["peer_from"] == "2027-01-01"
    assert rows[ADDED]["cik"] != rows["AMBA"]["cik"] == ""


def test_the_script_names_the_peers_a_call_lacks(export, capsys, monkeypatch):
    monkeypatch.setattr(recompute, "__file__", str(export / "recompute.py"))

    assert recompute.main([]) == 0

    [lacking] = [line for line in capsys.readouterr().out.splitlines() if ": without " in line]
    assert lacking.startswith(f"{NEW} 2026Q1: without ")
    assert "AMBA" in lacking
    assert ADDED not in lacking


@pytest.mark.parametrize(
    ("row", "changed", "problem"),
    [
        (",semiconductors,2027-01-01,", ",semiconductors,2027-01-02,", " not a Peer of it by"),
        (",semiconductors,2027-01-01,", ",software,2027-01-01,", " not a Peer of it by"),
    ],
)
def test_the_script_finds_a_peer_that_does_not_fit_the_day_or_industry(
    export, row, changed, problem
):
    line = next(
        line for line in (export / "group.csv").read_text().splitlines() if line.startswith(ADDED)
    )
    change(export / "group.csv", line, line.replace(row, changed))

    found = [each for each in recompute.problems(export) if "group.csv is not the file" not in each]

    assert found == [f"{NEW} 2026Q1: {ADDED}{problem} group.csv"]


def test_an_export_from_before_the_group_grew_is_still_a_witness(export, market, tmp_path):
    (export / "group.csv").unlink()
    hashes = export / "SHA256SUMS"
    kept = [line for line in hashes.read_text().splitlines() if not line.endswith("group.csv")]
    hashes.write_text("\n".join(kept) + "\n")
    second = tmp_path / "second"
    assert validation_export.main([str(second)]) == 0

    assert recompute.compare(export, second) == (0, [])


def rehash(folder: Path) -> None:
    hashes = folder / "SHA256SUMS"
    names = [line.split("  ", 1)[1] for line in hashes.read_text().splitlines()]
    hashes.write_text(
        "".join(f"{sha256((folder / n).read_bytes()).hexdigest()}  {n}\n" for n in names)
    )


@pytest.mark.parametrize(
    ("ticker", "old", "new", "problem"),
    [
        ("AMBA", None, None, "in the earlier export and gone now"),
        ("AMBA", ",semiconductors,", ",software,", "industry was semiconductors and is software"),
        ("AMBA", "2027-01-01", "2027-02-01", "peer_from was 2027-01-01 and is 2027-02-01"),
        ("AMBA", "2027-01-01,", "2027-01-01,2027-01-05", None),
        ("AMBA", "AMBA,", "AMBX,", "in the earlier export and gone now"),
        (ADDED, None, None, "in the earlier export and gone now"),
        (OLD, "s,,", "s,2027-01-01,", "peer_from was empty and is 2027-01-01"),
    ],
)
def test_a_group_changed_and_hashed_again_does_not_pass(
    export, tmp_path, ticker, old, new, problem
):
    second = tmp_path / "second"
    assert validation_export.main([str(second)]) == 0
    group = second / "group.csv"
    [line] = [each for each in group.read_text().splitlines() if each.startswith(f"{ticker},")]
    change(group, line + "\n", "" if old is None else line.replace(old, new) + "\n")
    rehash(second)

    _, found = recompute.compare(export, second)

    expected = [] if problem is None else [f"group.csv, {ticker}: {problem}"]
    if new == "AMBX,":
        expected.append("group.csv, AMBX: not in the earlier export")
    assert found == expected


def test_a_last_trading_day_once_entered_cannot_change(export, tmp_path):
    second = tmp_path / "second"
    assert validation_export.main([str(second)]) == 0
    for folder, day in ((export, "2027-01-05"), (second, "2027-01-06")):
        group = folder / "group.csv"
        [line] = [each for each in group.read_text().splitlines() if each.startswith("AMBA,")]
        change(group, line, line + day)
        rehash(folder)

    assert recompute.compare(export, second)[1] == [
        "group.csv, AMBA: delisted_after was 2027-01-05 and is 2027-01-06"
    ]
