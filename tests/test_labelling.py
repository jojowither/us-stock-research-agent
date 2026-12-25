from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
import yaml
from signals_fixtures import DELAY_QUOTE, OUTLOOK_QUOTE, change_log

from earnings_signals import store
from earnings_signals.labelling import DEFAULT_LABELS, choose, load_sheet, main
from earnings_signals.readings import instructions_hash
from earnings_signals.signals import (
    VALIDATED_MODEL,
    CallReading,
    CallSignal,
    Evidence,
    Guidance,
    OutlookItem,
    SignalKind,
    Source,
)
from stock_agent.db import Company

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)


def made_reading(quarter: str, *kinds: SignalKind, ticker: str = "NVDA") -> CallReading:
    signals = [
        CallSignal(
            kind=kind,
            new_in_call=True,
            explanation="Made up.",
            evidence=[Evidence(source=Source.CALL, quote=DELAY_QUOTE)],
        )
        for kind in kinds
    ]
    return CallReading(
        ticker=ticker,
        fiscal_quarter=quarter,
        release_guidance=Guidance.NONE,
        signals=signals,
        model=VALIDATED_MODEL,
        instructions_hash=instructions_hash(),
        had_previous_call=True,
        had_release=True,
    )


def of_the_release(reading: CallReading) -> CallReading:
    """Made with the release of `announcement`, so that it counts while that one is stored."""
    return reading.model_copy(update={"release_accession": "0000000001-26-000001"})


@pytest.fixture
def sheet(tmp_path) -> Path:
    return tmp_path / "local" / "labels.yaml"


@pytest.fixture
def stored_readings(earnings_database, transcript, previous_transcript, announcement) -> str:
    """One reading with two signals and one with none, and one of the Watch Group. Only the
    first call has a stored release."""
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
        store.save_transcript(conn, 1, previous_transcript, NOW)
        # As if published without a release: only the first call has one to export.
        for item in (
            announcement,
            announcement.model_copy(update={"fiscal_quarter": "2027Q2", "release_text": ""}),
        ):
            store.save_announcement(conn, 1, item)
        two = of_the_release(
            made_reading("2027Q3", SignalKind.CUSTOMER_DELAY, SignalKind.CAUTIOUS_TONE)
        )
        store.save_reading(conn, 1, two, NOW)
        store.save_reading(conn, 1, made_reading("2027Q2"), NOW)
        store.add_company(conn, Company(cik=2, ticker="OKLO", name="Watchco (made up)"))
        store.save_reading(conn, 2, made_reading("2026Q3", ticker="OKLO"), NOW)
    return earnings_database


def error_line(capfd) -> str:
    err = capfd.readouterr().err
    [line] = err.splitlines()
    assert line.startswith("signals-label: ")
    return line


# Export


def test_export_writes_the_readings_with_empty_fields_to_fill_in(stored_readings, sheet, capfd):
    assert main(["export"], labels=sheet) == 0

    text = sheet.read_text()
    assert text.startswith("# Hand check of the call readings. Do not look at share prices")
    assert "null" not in text
    entries = {entry["fiscal_quarter"]: entry for entry in yaml.safe_load(text)}
    assert set(entries) == {"2027Q3", "2027Q2"}
    assert entries["2027Q2"] == {
        "ticker": "NVDA",
        "fiscal_quarter": "2027Q2",
        "texts": str(sheet.parent / "calls" / "NVDA-2027Q2.txt"),
        "model": VALIDATED_MODEL,
        "instructions_hash": instructions_hash(),
        "signals": [],
        "missed": [],
        "checked": None,
    }
    assert entries["2027Q3"]["signals"][0] == {
        "kind": "customer_delay",
        "new_in_call": True,
        "explanation": "Made up.",
        "evidence": [{"source": "call", "quote": DELAY_QUOTE}],
        "correct": None,
        "new_in_call_correct": None,
    }
    assert f"Wrote 2 readings to {sheet}" in capfd.readouterr().out


def test_what_a_cut_lowered_is_shown_but_never_asked_about(
    earnings_database, transcript, announcement, sheet, capfd
):
    cut = CallSignal(
        kind=SignalKind.GUIDANCE_CUT,
        new_in_call=True,
        explanation="Made up.",
        evidence=[Evidence(source=Source.CALL, quote=DELAY_QUOTE)],
        lowered=OutlookItem.REVENUE,
        earlier_outlook=Evidence(source=Source.RELEASE, quote=OUTLOOK_QUOTE),
    )
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
        store.save_announcement(conn, 1, announcement)
        reading = of_the_release(made_reading("2027Q3")).model_copy(update={"signals": [cut]})
        store.save_reading(conn, 1, reading, NOW)

    assert main(["export"], labels=sheet) == 0

    text = sheet.read_text()
    [exported] = yaml.safe_load(text)[0]["signals"]
    assert exported["lowered"] == "revenue"
    assert exported["earlier_outlook"] == {"source": "release", "quote": OUTLOOK_QUOTE}
    assert [name for name, value in exported.items() if value is None] == [
        "correct",
        "new_in_call_correct",
    ]
    assert "lowered, earlier_outlook  not to be judged" in text

    for name in ("checked", "    correct", "new_in_call_correct"):
        text = text.replace(f"{name}:\n", f"{name}: yes\n")
    sheet.write_text(text)
    capfd.readouterr()
    assert main(["score"], labels=sheet) == 0
    out = capfd.readouterr().out
    assert "guidance_cut: precision 1/1 (100%), missed 0, new_in_call agreement 1/1" in out
    assert "Still unlabelled: 0 of 1 entries" in out


def test_export_writes_the_texts_of_each_call_beside_the_sheet(stored_readings, sheet, tmp_path):
    main(["export"], labels=sheet)

    with_release, without = (
        Path(call.texts).read_text()
        for call in sorted(load_sheet(sheet), key=lambda c: c.fiscal_quarter, reverse=True)
    )
    assert f"Pat Example (CEO): {DELAY_QUOTE}" in with_release
    assert OUTLOOK_QUOTE in with_release
    assert "Pat Example (CEO): Orders are on schedule." in without
    assert "No earnings release is stored." in without
    written = {path.relative_to(tmp_path) for path in tmp_path.rglob("*") if path.is_file()}
    assert written == {
        Path("local/labels.yaml"),
        Path("local/calls/NVDA-2027Q2.txt"),
        Path("local/calls/NVDA-2027Q3.txt"),
    }


def test_the_default_sheet_and_texts_are_ignored_by_git():
    repository = Path(__file__).parent.parent

    assert DEFAULT_LABELS.parts[0] == "local"
    assert "/local/" in (repository / ".gitignore").read_text().splitlines()


def test_the_choice_mixes_sought_kinds_empty_readings_and_others():
    quarters = [f"{year}Q{number}" for year in range(2000, 2020) for number in (1, 2, 3, 4)]
    cuts = [made_reading(q, SignalKind.GUIDANCE_CUT) for q in quarters[:30]]
    cautious = [made_reading(q, SignalKind.CAUTIOUS_TONE) for q in quarters[30:70]]
    empty = [made_reading(q) for q in quarters[70:]]

    chosen = choose([*cuts, *cautious, *empty], 20)

    assert len({r.fiscal_quarter for r in chosen}) == 20
    assert sum(r in cuts for r in chosen) == 10
    assert sum(r in empty for r in chosen) >= 5
    assert any(r in cautious for r in chosen)
    # Not in blocks, which would tell the reader what to expect.
    assert not all(r in cuts for r in chosen[:10])
    assert choose([*cuts, *cautious, *empty], 20) == chosen


@pytest.mark.parametrize(("count", "expected"), [(1, 1), (3, 3), (50, 3)])
def test_the_choice_never_exceeds_the_count_or_the_readings(count, expected):
    readings = [
        made_reading("2027Q1"),
        made_reading("2027Q2"),
        made_reading("2027Q3", SignalKind.GUIDANCE_CUT),
    ]

    assert len(choose(readings, count)) == expected


@pytest.mark.parametrize(
    ("empty", "label"),
    [
        ("  checked:", "  checked: no"),
        ("  missed: []", "  missed: [cautious_tone]"),
        ("    correct:", "    correct: yes"),
        ("    new_in_call_correct:", "    new_in_call_correct: no"),
    ],
)
def test_a_sheet_with_any_label_is_overwritten_only_with_force(
    empty, label, stored_readings, sheet, capfd
):
    main(["export"], labels=sheet)
    before, entries = sheet.read_text().split("\n- ", 1)
    labelled = before + "\n- " + entries.replace(empty, label, 1)
    assert label in labelled
    sheet.write_text(labelled)
    capfd.readouterr()

    assert main(["export"], labels=sheet) == 2
    assert "already holds labels" in error_line(capfd)
    assert sheet.read_text() == labelled

    assert main(["export", "--force"], labels=sheet) == 0
    assert label not in sheet.read_text()


def test_an_untouched_sheet_is_replaced(stored_readings, sheet):
    main(["export"], labels=sheet)

    assert main(["export", "--count", "1"], labels=sheet) == 0

    assert len(load_sheet(sheet)) == 1


def test_a_sheet_that_cannot_be_read_is_kept(stored_readings, sheet, capfd):
    sheet.parent.mkdir()
    sheet.write_text("- ticker: [broken")

    assert main(["export"], labels=sheet) == 2

    assert "it may hold labels, so it was kept" in error_line(capfd)
    assert sheet.read_text() == "- ticker: [broken"


@pytest.mark.parametrize("command", ["export", "score"])
def test_missing_tables_are_a_setup_problem(command, empty_database, sheet, capfd):
    if command == "score":
        write(sheet, entry("2027Q1"))

    assert main([command], labels=sheet) == 2
    assert "run `uv run signals-ingest-announcements` first" in error_line(capfd)


def test_without_announcements_the_user_is_sent_to_ingest_them_first(
    earnings_database, sheet, capfd
):
    assert main(["export"], labels=sheet) == 1
    assert "run `uv run signals-ingest-announcements` first" in error_line(capfd)


@pytest.mark.parametrize("quarter", ["Q3", "2027q3", ""])
def test_a_bad_quarter_is_refused_like_signals_read_does(quarter, stored_readings, sheet, capfd):
    assert main(["export", "--quarter", quarter], labels=sheet) == 2
    assert f"{quarter!r} is not a fiscal quarter like 2027Q3" in error_line(capfd)


def test_a_text_stored_in_an_older_shape_is_one_line(stored_readings, sheet, capfd):
    with psycopg.connect(stored_readings) as conn:
        conn.execute("UPDATE earnings.transcripts SET turns = '[{}]'")
        store.judge_transcripts(conn)

    assert main(["export"], labels=sheet) == 1
    assert "then run `uv run signals-ingest-calls NVDA`" in error_line(capfd)


def test_without_readings_there_is_nothing_to_check(earnings_database, announcement, sheet, capfd):
    with psycopg.connect(earnings_database) as conn:
        store.save_announcement(conn, 1, announcement)

    assert main(["export"], labels=sheet) == 1

    assert "no readings of the Validation Group are stored yet" in error_line(capfd)
    assert not sheet.exists()


def test_only_readings_that_count_are_exported(stored_readings, announcement, sheet, capfd):
    replaced = announcement.model_copy(update={"accession_number": "0000000001-26-000002"})
    with psycopg.connect(stored_readings) as conn:
        store.save_announcement(conn, 1, replaced)

    assert main(["export"], labels=sheet) == 0
    assert [call.fiscal_quarter for call in load_sheet(sheet)] == ["2027Q2"]
    capfd.readouterr()

    assert main(["export", "--quarter", "2027Q3", "--force"], labels=sheet) == 1
    assert (
        "none of the stored readings counts for 2027Q3; `uv run signals-read --redo` reads"
        in error_line(capfd)
    )


def test_an_unreachable_database_is_one_line(sheet, monkeypatch, capfd):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@127.0.0.1:1/stock")

    assert main(["export"], labels=sheet) == 2

    line = error_line(capfd)
    assert "cannot connect to the database" in line
    assert "secret" not in line


def test_a_missing_database_setting_is_one_line(sheet, monkeypatch, capfd):
    monkeypatch.delenv("DATABASE_URL")

    assert main(["export"], labels=sheet) == 2
    assert "DATABASE_URL is not set" in error_line(capfd)


def test_a_database_that_cannot_be_read_is_one_line(earnings_database, sheet, capfd):
    with psycopg.connect(earnings_database) as conn:
        conn.execute("DROP TABLE earnings.call_reading_log")

    assert main(["export"], labels=sheet) == 1
    assert "the database could not list the readings (" in error_line(capfd)


def test_a_stored_reading_of_an_older_shape_is_one_line(stored_readings, sheet, capfd):
    with psycopg.connect(stored_readings) as conn:
        change_log(conn, "UPDATE earnings.call_reading_log SET reading = reading - 'signals'")

    assert main(["export"], labels=sheet) == 1

    assert "a stored reading has an outdated format; `uv run signals-read --redo`" in error_line(
        capfd
    )
    assert not sheet.exists()


def test_a_sheet_that_cannot_be_written_is_one_line(stored_readings, tmp_path, capfd):
    (tmp_path / "local").write_text("a file where the folder should be")

    assert main(["export"], labels=tmp_path / "local" / "labels.yaml") == 2
    assert "cannot write" in error_line(capfd)


def test_a_count_below_one_is_one_line(sheet, capfd):
    assert main(["export", "--count", "0"], labels=sheet) == 2
    assert "--count must be at least 1" in error_line(capfd)


# Score


def entry(quarter: str, *signals: str, missed: str = "[]", checked: str = "yes") -> str:
    head = f"- ticker: NVDA\n  fiscal_quarter: {quarter}\n  texts: x\n"
    head += f"  model: {VALIDATED_MODEL}\n  instructions_hash: '{instructions_hash()}'\n  signals:"
    head += "" if signals else " []"
    return "\n".join([head, *signals, f"  missed: {missed}", f"  checked: {checked}"])


def labelled(kind: str, correct: str, new_in_call_correct: str) -> str:
    return (
        f"  - kind: {kind}\n    new_in_call: true\n    explanation: Made up.\n"
        f"    evidence:\n    - source: call\n      quote: {DELAY_QUOTE}\n"
        f"    correct: {correct}\n    new_in_call_correct: {new_in_call_correct}"
    )


def write(sheet: Path, *entries: str) -> None:
    sheet.parent.mkdir(exist_ok=True)
    sheet.write_text("\n".join(entries) + "\n")


@pytest.fixture
def scored_readings(earnings_database) -> None:
    """The readings the sheets below are about."""
    delay, tone = SignalKind.CUSTOMER_DELAY, SignalKind.CAUTIOUS_TONE
    with psycopg.connect(earnings_database) as conn:
        for quarter in ("2027Q1", "2027Q2", "2027Q3", "2027Q4"):
            store.save_reading(conn, 1, made_reading(quarter, delay), NOW)
        store.save_reading(conn, 1, made_reading("2028Q1", tone), NOW)
        store.save_reading(conn, 1, made_reading("2028Q2"), NOW)


@pytest.mark.parametrize(
    "now_stored",
    [
        made_reading("2028Q2").model_copy(update={"model": "other-model"}),
        made_reading("2028Q2").model_copy(update={"instructions_hash": "other"}),
        made_reading("2028Q2", SignalKind.CAUTIOUS_TONE),
        None,
    ],
    ids=["model", "instructions", "signals", "older-format"],
)
def test_a_label_about_a_reading_that_has_changed_is_refused(
    now_stored, scored_readings, earnings_database, sheet, capfd
):
    write(sheet, entry("2027Q1", labelled("customer_delay", "yes", "yes")), entry("2028Q2"))
    with psycopg.connect(earnings_database) as conn:
        change_log(
            conn,
            "UPDATE earnings.call_reading_log SET reading = %s WHERE fiscal_quarter = '2028Q2'",
            ["{}" if now_stored is None else now_stored.model_dump_json()],
        )

    assert main(["score"], labels=sheet) == 2

    line = error_line(capfd)
    assert "the reading that counts is not the one on the sheet for NVDA 2028Q2; " in line


def test_labels_of_a_reading_that_no_longer_counts_are_refused(
    stored_readings, announcement, sheet, capfd
):
    main(["export"], labels=sheet)
    replaced = announcement.model_copy(update={"accession_number": "0000000001-26-000002"})
    with psycopg.connect(stored_readings) as conn:
        store.save_announcement(conn, 1, replaced)
    capfd.readouterr()

    # It is still the one shown, and the same as on the sheet.
    assert main(["score"], labels=sheet) == 2
    assert "is not the one on the sheet for NVDA 2027Q3; " in error_line(capfd)


def test_labels_stay_good_when_a_call_is_read_again(
    scored_readings, earnings_database, sheet, capfd
):
    write(sheet, entry("2028Q2"))
    again = made_reading("2028Q2", SignalKind.CAUTIOUS_TONE)
    with psycopg.connect(earnings_database) as conn:
        store.save_reading(conn, 1, again, NOW + timedelta(hours=1))

    assert main(["score"], labels=sheet) == 0
    assert "Still unlabelled: 0 of 1 entries" in capfd.readouterr().out


def test_score_without_a_database_is_one_line(sheet, monkeypatch, capfd):
    write(sheet, entry("2027Q1"))
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@127.0.0.1:1/stock")

    assert main(["score"], labels=sheet) == 2
    assert "cannot connect to the database" in error_line(capfd)


def test_calls_the_validation_leaves_out_are_sampled_only_for_their_quarter(
    stored_readings, announcement, sheet, capfd
):
    early = announcement.model_copy(update={"announced_at": datetime(2026, 3, 31, 21, tzinfo=UTC)})
    with psycopg.connect(stored_readings) as conn:
        store.save_announcement(conn, 1, early)

    main(["export"], labels=sheet)
    assert [c.fiscal_quarter for c in load_sheet(sheet)] == ["2027Q2"]

    main(["export", "--quarter", "2027Q3"], labels=sheet)
    assert [c.fiscal_quarter for c in load_sheet(sheet)] == ["2027Q3"]


def test_score_gives_each_kinds_precision_misses_and_agreement(scored_readings, sheet, capfd):
    write(
        sheet,
        entry("2027Q1", labelled("customer_delay", "yes", "yes")),
        entry("2027Q2", labelled("customer_delay", "yes", "no"), missed="[guidance_cut]"),
        # Wrong, so its new_in_call may stay empty, and is not counted when it is filled in.
        entry("2027Q3", labelled("customer_delay", "no", "")),
        entry("2027Q4", labelled("customer_delay", "no", "yes")),
        # Not finished: a signal without an answer, and a call nobody has checked.
        entry("2028Q1", labelled("cautious_tone", "yes", "")),
        entry("2028Q2", checked=""),
    )

    assert main(["score"], labels=sheet) == 0

    assert capfd.readouterr().out.splitlines() == [
        "guidance_cut: precision 0/0, missed 1, new_in_call agreement 0/0",
        "cautious_tone: precision 1/1 (100%), missed 0, new_in_call agreement 0/0",
        "customer_delay: precision 2/4 (50%), missed 0, new_in_call agreement 1/2 (50%)",
        "milestone_delay: precision 0/0, missed 0, new_in_call agreement 0/0",
        "funding_pressure: precision 0/0, missed 0, new_in_call agreement 0/0",
        "Still unlabelled: 2 of 6 entries",
    ]


def test_an_exported_sheet_scores_as_unlabelled(stored_readings, sheet, capfd):
    main(["export"], labels=sheet)

    assert main(["score"], labels=sheet) == 0
    assert "Still unlabelled: 2 of 2 entries" in capfd.readouterr().out
    # Nothing was checked, which is not the same as nothing missed.
    with psycopg.connect(stored_readings) as conn:
        assert store.find_hand_check(conn, VALIDATED_MODEL, instructions_hash()) is None


def test_a_sheet_stays_valid_when_a_reading_that_counts_is_made_again(
    earnings_database, transcript, announcement, sheet, capfd
):
    counts = made_reading("2027Q3", SignalKind.CUSTOMER_DELAY).model_copy(
        update={
            "model": VALIDATED_MODEL,
            "instructions_hash": instructions_hash(),
            "release_accession": announcement.accession_number,
        }
    )
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
        store.save_announcement(conn, 1, announcement)
        store.save_reading(conn, 1, counts, NOW)
    assert main(["export"], labels=sheet) == 0
    with psycopg.connect(earnings_database) as conn:
        again = counts.model_copy(update={"signals": []})
        store.save_reading(conn, 1, again, NOW + timedelta(hours=1))

    assert main(["score"], labels=sheet) == 0
    assert "Still unlabelled: 1 of 1 entries" in capfd.readouterr().out


def test_score_keeps_what_was_missed_in_the_finished_calls(
    scored_readings, earnings_database, sheet
):
    write(
        sheet,
        entry("2027Q1", labelled("customer_delay", "yes", "yes")),
        entry(
            "2027Q2",
            labelled("customer_delay", "yes", "no"),
            missed="[guidance_cut, cautious_tone, guidance_cut]",
        ),
        # Not finished, so what it lacks is not known yet.
        entry("2028Q1", labelled("cautious_tone", "yes", ""), missed="[guidance_cut]"),
        entry("2028Q2", checked=""),
    )
    # As before the first run of an Ingestion that knows the table.
    with psycopg.connect(earnings_database) as conn:
        conn.execute("DROP TABLE earnings.hand_checks")

    assert main(["score"], labels=sheet) == 0

    with psycopg.connect(earnings_database) as conn:
        found = store.find_hand_check(conn, VALIDATED_MODEL, instructions_hash())
    assert found is not None
    assert (found.calls, found.missed) == (2, 2)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (
            entry("2027Q1", labelled("customer_delay", "maybe", "yes")),
            "entry 1 (NVDA 2027Q1), signal 1: correct must be yes or no, or empty",
        ),
        (
            entry("2027Q1", labelled("customer_delay", "yes", "1")),
            "entry 1 (NVDA 2027Q1), signal 1: new_in_call_correct must be yes or no, or empty",
        ),
        (
            entry("2027Q1", checked="done"),
            "entry 1 (NVDA 2027Q1): checked must be yes or no, or empty",
        ),
        (
            entry("2027Q1", missed="[bad_mood]"),
            "entry 1 (NVDA 2027Q1): missed must be a list of kinds: guidance_cut, ",
        ),
        (entry("2027Q1") + "\n  corect: yes", "entry 1 (NVDA 2027Q1): corect: Extra inputs"),
        ("- just text", "entry 1: "),
        ("", "it is not a list of calls"),
        ("- ticker: [broken\n- x", "is not valid YAML (line "),
        (None, "cannot read "),
    ],
    ids=["correct", "new", "checked", "missed", "typo", "text", "empty", "yaml", "missing"],
)
def test_a_bad_value_is_one_line_that_quotes_no_transcript(content, expected, sheet, capfd):
    if content is not None:
        write(sheet, content)

    assert main(["score"], labels=sheet) == 2

    line = error_line(capfd)
    assert expected in line
    assert DELAY_QUOTE not in line


def test_a_score_that_cannot_be_kept_is_still_printed(
    scored_readings, earnings_database, sheet, capfd
):
    write(sheet, entry("2027Q1", labelled("customer_delay", "yes", "yes")))
    with psycopg.connect(earnings_database) as conn:
        conn.execute("ALTER TABLE earnings.hand_checks RENAME COLUMN missed TO other")

    assert main(["score"], labels=sheet) == 1

    captured = capfd.readouterr()
    assert "customer_delay: precision 1/1 (100%)" in captured.out
    (line,) = captured.err.splitlines()
    assert line.startswith("signals-label: the score could not be stored for the page (")


def test_a_smaller_hand_check_does_not_replace_a_larger_one(
    scored_readings, earnings_database, sheet, capfd
):
    def found() -> tuple[int, int]:
        with psycopg.connect(earnings_database) as conn:
            check = store.find_hand_check(conn, VALIDATED_MODEL, instructions_hash())
        assert check is not None
        return check.calls, check.missed

    first = entry("2027Q1", labelled("customer_delay", "yes", "yes"))
    second = entry("2027Q2", labelled("customer_delay", "yes", "yes"), missed="[guidance_cut]")
    write(sheet, first, second)
    assert main(["score"], labels=sheet) == 0
    assert "kept" not in capfd.readouterr().out

    write(sheet, first)
    assert main(["score"], labels=sheet) == 0
    assert found() == (2, 1)
    assert (
        "The page keeps the earlier hand check of 2 calls, since this sheet has only 1 finished"
        in capfd.readouterr().out
    )

    # As many calls, so the answers were corrected.
    write(sheet, first, entry("2027Q2", labelled("customer_delay", "yes", "yes")))
    assert main(["score"], labels=sheet) == 0
    assert found() == (2, 0)
