import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
import yaml
from signals_fixtures import DELAY_QUOTE, OTHER_CALL, OUTLOOK_QUOTE, call, change_log

from earnings_signals import store
from earnings_signals.labelling import DEFAULT_LABELS, choose_first, main
from earnings_signals.readings import instructions_hash
from earnings_signals.signals import (
    VALIDATED_MODEL,
    CallReading,
    CallSignal,
    Evidence,
    Guidance,
    SignalKind,
    Source,
    is_flagged,
)
from stock_agent.db import Company

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
CUT, TONE, DELAY = SignalKind.GUIDANCE_CUT, SignalKind.CAUTIOUS_TONE, SignalKind.CUSTOMER_DELAY
EXPLANATION = "Made-up words of the model."


def made_reading(quarter: str, *kinds: SignalKind, ticker: str = "NVDA") -> CallReading:
    signals = [
        CallSignal(
            kind=kind,
            new_in_call=True,
            explanation=EXPLANATION,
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
        release_accession=f"0000000001-{quarter}",
    )


@pytest.fixture
def sheet(tmp_path) -> Path:
    return tmp_path / "local" / "labels.yaml"


@pytest.fixture
def add_call(earnings_database, announcement):
    """Stores a call with its release and, unless told otherwise, a reading of it."""

    def add(quarter: str, *kinds: SignalKind, read: bool = True, read_at: datetime = NOW) -> None:
        with psycopg.connect(earnings_database) as conn:
            store.save_transcript(
                conn, 1, call(quarter, f"Welcome to {quarter}.", DELAY_QUOTE), NOW
            )
            store.save_announcement(
                conn,
                1,
                announcement.model_copy(
                    update={
                        "fiscal_quarter": quarter,
                        "accession_number": f"0000000001-{quarter}",
                    }
                ),
            )
            if read:
                store.save_reading(conn, 1, made_reading(quarter, *kinds), read_at)

    return add


@pytest.fixture
def three_calls(add_call, earnings_database) -> str:
    """A flagged call, one with a signal too light for a flag, and one with none; and a call of
    the Watch Group."""
    add_call("2027Q1", read=False)
    add_call("2027Q2")
    add_call("2027Q3", DELAY)
    add_call("2027Q4", TONE)
    with psycopg.connect(earnings_database) as conn:
        store.add_company(conn, Company(cik=2, ticker="OKLO", name="Watchco (made up)"))
        store.save_reading(conn, 2, made_reading("2026Q3", ticker="OKLO"), NOW)
    return earnings_database


def error_line(capfd) -> str:
    err = capfd.readouterr().err
    [line] = err.splitlines()
    assert line.startswith("signals-label: ")
    return line


def quarters(path: Path) -> list[str]:
    return [entry["call"].removeprefix("NVDA ") for entry in yaml.safe_load(path.read_text())]


def fill_in(sheet: Path, quarter: str, **answers: str) -> None:
    """Answers one call as a person would, in the text: no to every kind that is not named."""
    head, call_and_rest = sheet.read_text().split(f"- call: NVDA {quarter}\n")
    entry, *rest = call_and_rest.split("\n- call:", 1)
    for kind in SignalKind:
        entry = re.sub(
            rf"({kind}: +){{.*}}",
            lambda m, kind=kind: m[1] + answers.get(kind, "{in_call: no, new: }"),
            entry,
        )
    sheet.write_text("\n- call:".join([f"{head}- call: NVDA {quarter}\n{entry}", *rest]))


NEW = "{in_call: yes, new: yes}"
KNOWN = "{in_call: yes, new: no}"


# Export


def test_the_sheet_asks_the_same_empty_questions_of_every_call(three_calls, sheet, capfd):
    assert main(["export"], labels=sheet) == 0

    text = sheet.read_text()
    assert text.startswith("# HAND CHECK, STEP 1: your own answers, before you see the model's.")
    assert "not a random sample: more of them than usual were flagged" in text
    entries = yaml.safe_load(text)
    assert sorted(quarters(sheet)) == ["2027Q2", "2027Q3", "2027Q4"]
    for entry in entries:
        assert set(entry) == {"call", "read", "exported", "answers"}
        assert entry["answers"] == {k.value: {"in_call": None, "new": None} for k in SignalKind}
        assert Path(entry["read"]).is_file()
    out = capfd.readouterr().out
    assert f"Added 3 calls to {sheet}." in out
    assert "That is fewer than 40: every reading there is." in out


def test_no_file_of_the_export_holds_a_word_of_the_models_answer(three_calls, sheet, capfd):
    main(["export"], labels=sheet)

    files = [path for path in sheet.parent.rglob("*") if path.is_file()]
    assert len(files) == 4
    for path in files:
        text = path.read_text()
        assert EXPLANATION not in text
        assert VALIDATED_MODEL not in text
        assert instructions_hash() not in text
    assert DELAY_QUOTE not in sheet.read_text()
    # What differs from call to call is its name and its file, and nothing else.
    bodies = {
        re.sub(r"2027Q\d(-[0-9a-f]{12})?|exported: .*", "", entry).strip()
        for entry in sheet.read_text().split("\n- call: ")[1:]
    }
    assert len(bodies) == 1
    assert "flag" not in capfd.readouterr().out


def test_one_file_holds_the_three_texts_of_a_call(three_calls, sheet):
    main(["export"], labels=sheet)

    [entry] = [e for e in yaml.safe_load(sheet.read_text()) if e["call"] == "NVDA 2027Q3"]
    text = Path(entry["read"]).read_text()
    now, release, before = (text.index(f"= PART {n}: ") for n in (1, 2, 3))
    assert now < text.index("Pat Example (CEO): Welcome to 2027Q3.") < release
    assert release < text.index(OUTLOOK_QUOTE) < before
    assert before < text.index("Pat Example (CEO): Welcome to 2027Q2.")


def test_a_text_that_is_not_stored_is_said_to_be_missing(add_call, earnings_database, sheet):
    add_call("2027Q3")
    with psycopg.connect(earnings_database) as conn:
        change_log(
            conn,
            "UPDATE earnings.call_reading_log"
            " SET reading = reading || '{\"had_previous_call\": false}'",
        )
    # The validation leaves such a call out, so only its quarter's own sheet holds it.
    assert main(["export"], labels=sheet) == 1

    assert main(["export", "--quarter", "2027Q3"], labels=sheet) == 0
    [entry] = yaml.safe_load(sheet.read_text())
    assert Path(entry["read"]).read_text().endswith("None is stored.")


def test_the_default_sheet_and_texts_are_ignored_by_git():
    repository = Path(__file__).parent.parent

    assert DEFAULT_LABELS.parts[0] == "local"
    assert "/local/" in (repository / ".gitignore").read_text().splitlines()


QUARTERS = [f"{year}Q{number}" for year in range(2000, 2020) for number in (1, 2, 3, 4)]


def test_the_choice_takes_every_flagged_reading_and_others_at_random():
    flagged = [made_reading(q, DELAY) for q in QUARTERS[:8]]
    others = [made_reading(q, TONE) for q in QUARTERS[8:]]

    chosen = choose_first([*flagged, *others], 40)

    assert len({r.fiscal_quarter for r in chosen}) == 40
    assert all(r in chosen for r in flagged)
    # Neither first nor last in a block, nor the first ones of the others.
    assert not all(is_flagged(r) for r in chosen[:8])
    assert not all(is_flagged(r) for r in chosen[-8:])
    assert sorted(r.fiscal_quarter for r in chosen if r in others) != QUARTERS[8:40]
    assert choose_first([*others, *flagged], 40) == chosen


@pytest.mark.parametrize(
    ("flagged", "others", "count", "taken"),
    [
        (0, 3, 1, 1),
        (1, 2, 50, 3),
        # The flagged ones alone would give the model's answer away.
        (4, 10, 4, 8),
        (4, 1, 4, 5),
        (2, 10, 0, 4),
        (0, 10, -3, 0),
    ],
)
def test_the_choice_never_holds_flagged_readings_alone(flagged, others, count, taken):
    readings = [
        made_reading(q, *([CUT] if i < flagged else []))
        for i, q in enumerate(QUARTERS[: flagged + others])
    ]

    chosen = choose_first(readings, count)

    assert len(chosen) == taken
    assert sum(map(is_flagged, chosen)) == flagged


def test_a_later_export_adds_calls_and_keeps_every_answer(three_calls, add_call, sheet, capfd):
    main(["export"], labels=sheet)
    fill_in(sheet, "2027Q3", customer_delay=NEW)
    sheet.write_text(sheet.read_text() + "# A note of my own.")
    before = sheet.read_text()
    capfd.readouterr()

    assert main(["export"], labels=sheet) == 1
    assert "nothing to add: no reading that can be used was made since the last export (" in (
        error_line(capfd)
    )
    assert sheet.read_text() == before

    add_call("2028Q1", DELAY, read_at=datetime.now(UTC))
    assert main(["export"], labels=sheet) == 0

    assert sheet.read_text().startswith(before + "\n")
    assert quarters(sheet)[3:] == ["2028Q1"]
    out = capfd.readouterr().out
    assert "Added 1 call to" in out
    assert "Only readings made since the last export (" in out


def test_a_larger_count_does_not_bring_out_what_the_first_export_left(three_calls, sheet, capfd):
    # It took the flagged one and one other, so whatever is left is known not to be flagged.
    main(["export", "--count", "1"], labels=sheet)
    assert len(quarters(sheet)) == 2
    capfd.readouterr()

    assert main(["export", "--count", "40"], labels=sheet) == 1
    assert "nothing to add: no reading that can be used was made since" in error_line(capfd)

    # Nor when the sheet is gone and only the locked answers are left.
    for quarter in quarters(sheet):
        fill_in(sheet, quarter)
    main(["score"], labels=sheet)
    sheet.unlink()
    capfd.readouterr()
    assert main(["export"], labels=sheet) == 1
    assert "nothing to add: no reading that can be used was made since" in error_line(capfd)
    assert not sheet.exists()


LATER = [f"{year}Q{number}" for year in (2028, 2029) for number in (1, 2, 3, 4)]


@pytest.mark.parametrize("count", ["6", "40"], ids=["some", "all"])
def test_a_later_export_is_the_same_whatever_is_flagged(
    count, three_calls, add_call, earnings_database, sheet, capfd
):
    main(["export"], labels=sheet)
    first = sheet.read_text()
    capfd.readouterr()
    for quarter in LATER:
        add_call(quarter, read_at=datetime.now(UTC))

    seen = set()
    for flagged in ([], LATER[:1], LATER[-5:], LATER):
        with psycopg.connect(earnings_database) as conn:
            for quarter in LATER:
                reading = made_reading(quarter, *([CUT] if quarter in flagged else []))
                change_log(
                    conn,
                    "UPDATE earnings.call_reading_log SET reading = %s WHERE fiscal_quarter = %s",
                    [reading.model_dump_json(), quarter],
                )
        sheet.write_text(first)
        assert main(["export", "--count", count], labels=sheet) == 0
        added = sheet.read_text().removeprefix(first)
        seen.add((re.sub("exported: .*", "", added), capfd.readouterr().out))

    assert len(seen) == 1
    drawn = quarters(sheet)[3:]
    assert len(drawn) == (3 if count == "6" else 8)
    # Neither the oldest ones nor in their order.
    assert drawn != LATER[: len(drawn)]
    [(_, out)] = seen
    assert ("drawn at random" if count == "6" else "all of them") in out
    assert "flag" not in out


def test_the_count_includes_the_calls_that_are_done(three_calls, add_call, sheet, capfd):
    main(["export"], labels=sheet)
    for quarter in quarters(sheet):
        fill_in(sheet, quarter)
    done = quarters(sheet)
    main(["score"], labels=sheet)
    for quarter in LATER[:3]:
        add_call(quarter, read_at=datetime.now(UTC))
    capfd.readouterr()

    assert main(["export", "--count", "3"], labels=sheet) == 1
    assert "3 calls are done or on the sheet; raise --count" in error_line(capfd)

    # Locked calls are done too, and not asked about again when the sheet is gone.
    sheet.unlink()
    assert main(["export", "--count", "4"], labels=sheet) == 0
    assert len(quarters(sheet)) == 1
    assert quarters(sheet)[0] not in done


def test_the_count_for_a_quarter_is_of_that_quarter(three_calls, add_call, sheet, capfd):
    main(["export"], labels=sheet)
    add_call("2028Q1", read_at=datetime.now(UTC))

    assert main(["export", "--quarter", "2028Q1", "--count", "1"], labels=sheet) == 0

    assert quarters(sheet)[3:] == ["2028Q1"]
    # Only the first export of one quarter shuts the others out.
    assert SHUT_OUT not in capfd.readouterr().out


def test_texts_that_changed_are_written_anew_and_have_to_be_read_again(
    three_calls, earnings_database, sheet, capfd
):
    main(["export"], labels=sheet)
    fill_in(sheet, "2027Q3", customer_delay=NEW)
    with psycopg.connect(earnings_database) as conn:
        corrected = call("2027Q3", "Welcome.", "Orders are fine after all.")
        store.save_transcript(conn, 1, corrected, NOW)
    capfd.readouterr()

    assert main(["score"], labels=sheet) == 2
    assert "the texts of NVDA 2027Q3 have changed since they were exported; run" in error_line(
        capfd
    )

    assert main(["export"], labels=sheet) == 0
    # The call after it has it as the call before.
    assert "The texts of NVDA 2027Q3, NVDA 2027Q4 have changed" in capfd.readouterr().out.replace(
        "NVDA 2027Q4, NVDA 2027Q3", "NVDA 2027Q3, NVDA 2027Q4"
    )
    [entry] = [e for e in yaml.safe_load(sheet.read_text()) if e["call"] == "NVDA 2027Q3"]
    assert "Orders are fine after all." in Path(entry["read"]).read_text()
    assert entry["answers"]["customer_delay"] == {"in_call": True, "new": True}
    assert main(["score"], labels=sheet) == 0


OLD_FORM = "- ticker: NVDA\n  fiscal_quarter: 2027Q3\n  signals: []\n  missed: []\n  checked: yes\n"


@pytest.mark.parametrize("command", ["export", "score"])
def test_a_sheet_in_the_old_form_is_refused_and_kept(command, three_calls, sheet, capfd):
    sheet.parent.mkdir()
    sheet.write_text(OLD_FORM)

    assert main([command], labels=sheet) == 2

    line = error_line(capfd)
    assert "is in the old form, which showed the model's answers; delete it or move it" in line
    assert "run `uv run signals-label export`" in line
    assert sheet.read_text() == OLD_FORM


def test_a_sheet_that_cannot_be_read_is_kept(three_calls, sheet, capfd):
    sheet.parent.mkdir()
    sheet.write_text("- call: [broken")

    assert main(["export"], labels=sheet) == 2

    assert "is not valid YAML" in error_line(capfd)
    assert sheet.read_text() == "- call: [broken"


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
def test_a_bad_quarter_is_refused_like_signals_read_does(quarter, three_calls, sheet, capfd):
    assert main(["export", "--quarter", quarter], labels=sheet) == 2
    assert f"{quarter!r} is not a fiscal quarter like 2027Q3" in error_line(capfd)


def test_a_text_stored_in_an_older_shape_is_one_line(three_calls, sheet, capfd):
    with psycopg.connect(three_calls) as conn:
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


def replace_release(database: str, announcement, quarter: str) -> None:
    replaced = announcement.model_copy(
        update={"fiscal_quarter": quarter, "accession_number": "0000000001-other"}
    )
    with psycopg.connect(database) as conn:
        store.save_announcement(conn, 1, replaced)


def test_only_readings_that_count_are_exported(three_calls, announcement, sheet, capfd):
    replace_release(three_calls, announcement, "2027Q3")

    assert main(["export"], labels=sheet) == 0
    assert sorted(quarters(sheet)) == ["2027Q2", "2027Q4"]
    capfd.readouterr()
    sheet.unlink()

    assert main(["export", "--quarter", "2027Q3"], labels=sheet) == 1
    assert (
        "none of the stored readings counts for 2027Q3; `uv run signals-read --redo` reads"
        in error_line(capfd)
    )


def test_calls_the_validation_leaves_out_are_sampled_only_for_their_quarter(
    three_calls, announcement, sheet
):
    early = announcement.model_copy(
        update={
            "announced_at": datetime(2026, 3, 31, 21, tzinfo=UTC),
            "accession_number": "0000000001-2027Q3",
        }
    )
    with psycopg.connect(three_calls) as conn:
        store.save_announcement(conn, 1, early)

    main(["export"], labels=sheet)
    assert sorted(quarters(sheet)) == ["2027Q2", "2027Q4"]

    sheet.unlink()
    main(["export", "--quarter", "2027Q3"], labels=sheet)
    assert quarters(sheet) == ["2027Q3"]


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


def test_a_database_that_cannot_be_read_is_one_line(three_calls, sheet, capfd):
    with psycopg.connect(three_calls) as conn:
        conn.execute("DROP TABLE earnings.call_reading_log")

    assert main(["export"], labels=sheet) == 1
    assert "the database could not list the readings (" in error_line(capfd)


def test_a_stored_reading_of_an_older_shape_is_one_line(three_calls, sheet, capfd):
    with psycopg.connect(three_calls) as conn:
        change_log(conn, "UPDATE earnings.call_reading_log SET reading = reading - 'signals'")

    assert main(["export"], labels=sheet) == 1

    assert "a stored reading has an outdated format; `uv run signals-read --redo`" in error_line(
        capfd
    )
    assert not sheet.exists()


def test_a_sheet_that_cannot_be_written_is_one_line(three_calls, tmp_path, capfd):
    (tmp_path / "local").write_text("a file where the folder should be")

    assert main(["export"], labels=tmp_path / "local" / "labels.yaml") == 2
    assert "cannot write" in error_line(capfd)


def test_a_count_below_one_is_one_line(sheet, capfd):
    assert main(["export", "--count", "0"], labels=sheet) == 2
    assert "--count must be at least 1" in error_line(capfd)


# Score


def stored_check(database: str):
    with psycopg.connect(database) as conn:
        return store.find_hand_check(conn, VALIDATED_MODEL, instructions_hash())


def locked_quarters(database: str) -> list[str]:
    with psycopg.connect(database) as conn:
        return [quarter for _, quarter in store.locked_answers(conn)]


def test_score_locks_the_answers_then_shows_the_agreement(three_calls, sheet, capfd):
    main(["export"], labels=sheet)
    fill_in(sheet, "2027Q2", guidance_cut=NEW)
    fill_in(sheet, "2027Q3", customer_delay="{in_call: y, new: Y}")
    fill_in(sheet, "2027Q4")
    capfd.readouterr()

    assert main(["score"], labels=sheet) == 0

    out = capfd.readouterr().out
    assert "Locked your answers about 3 calls at " in out
    assert re.search(r"Fingerprint of all locked answers, about 3 calls: [0-9a-f]{64}\n", out)
    assert "2 of 3 (95% interval 9% to 99%)" in out
    assert "The model flags only 1 of these calls, fewer than 10" in out
    assert "Not finished" not in out
    check = stored_check(three_calls)
    assert check is not None
    assert (check.calls, check.agreed, check.flagged, check.flagged_agreed) == (3, 2, 1, 1)
    assert (check.missed, check.added) == (1, 1)
    assert locked_quarters(three_calls) == ["2027Q2", "2027Q3", "2027Q4"]


def test_the_models_signals_are_shown_only_for_locked_calls(three_calls, sheet, capfd):
    main(["export"], labels=sheet)
    quotes = sheet.with_name("quotes.yaml")
    fill_in(sheet, "2027Q2")
    # Begun, but not finished.
    fill_in(sheet, "2027Q3", customer_delay="{in_call: yes, new: }")
    capfd.readouterr()

    assert main(["score"], labels=sheet) == 0

    out = capfd.readouterr().out
    assert "Not finished: 2 of the 3 calls on the sheet" in out
    assert "Begun, but with an answer missing: NVDA 2027Q3\n" in out
    assert locked_quarters(three_calls) == ["2027Q2"]
    # The locked call has no signal, and nothing is said of the others.
    assert not quotes.exists()

    fill_in(sheet, "2027Q3", customer_delay=NEW)
    assert main(["score"], labels=sheet) == 0
    assert quarters(quotes) == ["2027Q3"]
    [entry] = yaml.safe_load(quotes.read_text())
    assert Path(entry["read"]).is_file()
    assert entry["signals"] == [
        {
            "kind": "customer_delay",
            "new_in_call": True,
            "explanation": EXPLANATION,
            "evidence": [{"source": "call", "quote": DELAY_QUOTE}],
            "right": None,
        }
    ]
    assert f"the model's signals in 1 call are now in {quotes}" in capfd.readouterr().out


def test_judged_quotes_are_counted_and_kept_when_calls_are_added(three_calls, sheet, capfd):
    main(["export"], labels=sheet)
    quotes = sheet.with_name("quotes.yaml")
    fill_in(sheet, "2027Q3", customer_delay=NEW)
    main(["score"], labels=sheet)
    quotes.write_text(quotes.read_text().replace("right:\n", "right: no\n"))
    judged = quotes.read_text()
    assert "right: no" in judged
    fill_in(sheet, "2027Q4")
    capfd.readouterr()

    assert main(["score"], labels=sheet) == 0
    assert "Quotes of customer_delay that are right: 0 of 1" in capfd.readouterr().out
    assert quotes.read_text().startswith(judged)
    assert quarters(quotes) == ["2027Q3", "2027Q4"]

    assert main(["score"], labels=sheet) == 0
    assert "Quotes not judged yet: 1, in " in capfd.readouterr().out


@pytest.mark.parametrize(
    "change",
    [{"customer_delay": KNOWN}, {}, {"customer_delay": "{in_call: , new: }"}],
    ids=["new", "in_call", "emptied"],
)
def test_an_answer_changed_after_the_lock_is_refused(change, three_calls, sheet, capfd):
    main(["export"], labels=sheet)
    fill_in(sheet, "2027Q3", customer_delay=NEW)
    main(["score"], labels=sheet)
    before = stored_check(three_calls)
    fill_in(sheet, "2027Q3", **change)
    fill_in(sheet, "2027Q2")
    capfd.readouterr()

    assert main(["score"], labels=sheet) == 2

    line = error_line(capfd)
    assert "the answers about NVDA 2027Q3 were changed after they were locked; delete" in line
    assert locked_quarters(three_calls) == ["2027Q3"]
    assert stored_check(three_calls) == before


def test_a_locked_call_counts_when_its_entry_is_deleted(three_calls, sheet, capfd):
    main(["export"], labels=sheet)
    fill_in(sheet, "2027Q3")
    main(["score"], labels=sheet)
    entries = [e for e in yaml.safe_load(sheet.read_text()) if e["call"] != "NVDA 2027Q3"]
    sheet.write_text(yaml.safe_dump(entries))
    fill = sheet.read_text().replace("in_call: null", "in_call: no")
    sheet.write_text(fill)

    assert main(["score"], labels=sheet) == 0

    check = stored_check(three_calls)
    assert check is not None
    assert (check.calls, check.agreed) == (3, 2)


def test_answers_about_a_reading_that_no_longer_counts_are_left_out(
    three_calls, announcement, sheet, capfd
):
    main(["export"], labels=sheet)
    for quarter in ("2027Q2", "2027Q3"):
        fill_in(sheet, quarter)
    main(["score"], labels=sheet)
    replace_release(three_calls, announcement, "2027Q3")
    capfd.readouterr()

    assert main(["score"], labels=sheet) == 0

    out = capfd.readouterr().out
    assert "Left out, since no reading of the texts you read counts now: NVDA 2027Q3\n" in out
    assert "The model's signals in NVDA 2027Q3 are no longer those in " in out
    check = stored_check(three_calls)
    assert check is not None
    assert check.calls == 1


def test_answers_about_other_texts_are_left_out(three_calls, sheet, capfd):
    main(["export"], labels=sheet)
    fill_in(sheet, "2027Q3")
    main(["score"], labels=sheet)
    with psycopg.connect(three_calls) as conn:
        store.save_transcript(conn, 1, call("2027Q2", "Another call before."), NOW)
    capfd.readouterr()

    assert main(["score"], labels=sheet) == 0
    assert "you read counts now: NVDA 2027Q3" in capfd.readouterr().out


def test_a_call_read_again_does_not_change_the_score(three_calls, sheet, capfd):
    main(["export"], labels=sheet)
    fill_in(sheet, "2027Q2")
    with psycopg.connect(three_calls) as conn:
        store.save_reading(conn, 1, made_reading("2027Q2", CUT), NOW + timedelta(hours=1))

    assert main(["score"], labels=sheet) == 0

    check = stored_check(three_calls)
    assert check is not None
    assert (check.calls, check.agreed) == (1, 1)


def test_an_empty_sheet_locks_and_shows_nothing(three_calls, sheet, capfd):
    main(["export"], labels=sheet)
    capfd.readouterr()

    assert main(["score"], labels=sheet) == 0

    assert capfd.readouterr().out == "Not finished: 3 of the 3 calls on the sheet\n"
    assert locked_quarters(three_calls) == []
    assert stored_check(three_calls) is None


def test_score_works_on_a_database_from_before_the_blind_sheet(three_calls, sheet):
    with psycopg.connect(three_calls) as conn:
        conn.execute("DROP TABLE earnings.hand_checks, earnings.blind_answers")

    assert main(["export"], labels=sheet) == 0
    fill_in(sheet, "2027Q2")
    assert main(["score"], labels=sheet) == 0
    assert stored_check(three_calls) is not None


def test_score_without_a_database_is_one_line(sheet, monkeypatch, capfd):
    write(sheet, entry("2027Q1"))
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@127.0.0.1:1/stock")

    assert main(["score"], labels=sheet) == 2
    assert "cannot connect to the database" in error_line(capfd)


def test_a_score_that_cannot_be_kept_is_still_printed(three_calls, sheet, capfd):
    main(["export"], labels=sheet)
    fill_in(sheet, "2027Q2")
    capfd.readouterr()
    with psycopg.connect(three_calls) as conn:
        conn.execute("ALTER TABLE earnings.hand_checks RENAME COLUMN missed TO other")

    assert main(["score"], labels=sheet) == 1

    captured = capfd.readouterr()
    assert "1 of 1 (95% interval" in captured.out
    (line,) = captured.err.splitlines()
    assert line.startswith("signals-label: the database could not store the score for the page (")


def entry(quarter: str, *, delay: str = NEW, **fields: str) -> str:
    kinds = {kind.value: "{in_call: no, new: }" for kind in SignalKind} | {"customer_delay": delay}
    lines = [f"- call: NVDA {quarter}", "  read: x", f"  exported: {NOW}", "  answers:"]
    lines += [f"    {kind}: {answer}" for kind, answer in kinds.items()]
    return "\n".join([*lines, *(f"  {name}: {value}" for name, value in fields.items())])


def write(sheet: Path, *entries: str) -> None:
    sheet.parent.mkdir(exist_ok=True)
    sheet.write_text("\n".join(entries) + "\n")


LOOKS_LIKE = "entry 1 (NVDA 2027Q1): customer_delay must look like {in_call: yes, new: no}"


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (entry("2027Q1", delay="{in_call: maybe, new: }"), LOOKS_LIKE),
        (entry("2027Q1", delay="{in_call: 1, new: }"), LOOKS_LIKE),
        (entry("2027Q1", delay="{in_call:yes, new:no}"), LOOKS_LIKE),
        (entry("2027Q1", delay="yes"), LOOKS_LIKE),
        (entry("2027Q1", delay="{in_call: no, new: yes}"), LOOKS_LIKE),
        (
            entry("2027Q1").replace("customer_delay", "bad_mood"),
            "entry 1 (NVDA 2027Q1): answers must have one line for each of guidance_cut, ",
        ),
        (
            entry("2027Q1").replace("    customer_delay: " + NEW + "\n", ""),
            "entry 1 (NVDA 2027Q1): answers must have one line for each of guidance_cut, ",
        ),
        (entry("2027Q1", note="x"), "entry 1 (NVDA 2027Q1): note: Extra inputs"),
        (entry("next"), "call must be a ticker and a fiscal quarter, like NVDA 2027Q3"),
        (
            entry("2027Q1") + "\n" + entry("2027Q1"),
            "NVDA 2027Q1 is there more than once; keep one",
        ),
        (
            entry("2027Q1").replace(str(NOW), "yesterday"),
            "entry 1 (NVDA 2027Q1): exported must stay as `signals-label export` wrote it",
        ),
        ("- just text", "entry 1: "),
        ("", "it is not a list of calls"),
        ("- call: [broken\n- x", "is not valid YAML (line "),
        (None, "cannot read "),
    ],
)
def test_a_bad_value_is_one_line(content, expected, sheet, capfd):
    if content is not None:
        write(sheet, content)

    assert main(["score"], labels=sheet) == 2

    assert expected in error_line(capfd)


def test_a_bad_answer_about_a_quote_stops_the_score_before_it_locks(three_calls, sheet, capfd):
    main(["export"], labels=sheet)
    fill_in(sheet, "2027Q3", customer_delay=NEW)
    main(["score"], labels=sheet)
    quotes = sheet.with_name("quotes.yaml")
    quotes.write_text(quotes.read_text().replace("right:\n", "right: maybe\n"))
    fill_in(sheet, "2027Q2")
    capfd.readouterr()

    assert main(["score"], labels=sheet) == 2

    line = error_line(capfd)
    assert "entry 1 (NVDA 2027Q3), signal 1: right must be yes or no, or empty" in line
    assert DELAY_QUOTE not in line
    assert locked_quarters(three_calls) == ["2027Q3"]


@pytest.mark.parametrize("command", ["export", "score"])
@pytest.mark.parametrize(
    "answers",
    [
        "answers - 'guidance_cut'",
        'answers || \'{"bad_mood": {"in_call": true, "new": true}}\'',
        "jsonb_set(answers, '{guidance_cut}', '{\"in_call\": false, \"new\": true}')",
        "'[]'",
    ],
    ids=["a kind added since", "a kind dropped since", "a contradiction", "another shape"],
)
def test_locked_answers_of_another_form_are_one_line(answers, command, three_calls, sheet, capfd):
    main(["export"], labels=sheet)
    fill_in(sheet, "2027Q3")
    main(["score"], labels=sheet)
    capfd.readouterr()
    with psycopg.connect(three_calls) as conn:
        change_log(conn, f"UPDATE earnings.blind_answers SET answers = {answers}")  # pyright: ignore[reportArgumentType]

    assert main([command], labels=sheet) == 1
    assert "the locked answers of NVDA 2027Q3 do not have the form this version reads" in (
        error_line(capfd)
    )


def store_call(database: str, quarter: str, *lines: str) -> None:
    with psycopg.connect(database) as conn:
        store.save_transcript(conn, 1, call(quarter, *lines), NOW)


SAID = "the source sent another call's transcript, as it calls itself a post-earnings or follow-up"


@pytest.mark.parametrize(
    ("held", "reason"),
    [("2027Q3", f"NVDA 2027Q3 ({SAID}"), ("2027Q2", f"NVDA 2027Q3 (of the call before, {SAID}")],
    ids=["the call", "the call before"],
)
def test_a_call_waits_while_a_transcript_the_person_read_is_held(
    held, reason, three_calls, sheet, capfd
):
    main(["export"], labels=sheet)
    fill_in(sheet, "2027Q3", customer_delay=NEW)
    fill_in(sheet, "2027Q4")
    kept = {path: path.read_text() for path in sheet.parent.rglob("NVDA-2027Q3-*.txt")}
    before = sheet.read_text()
    store_call(three_calls, held, OTHER_CALL)
    capfd.readouterr()

    assert main(["score"], labels=sheet) == 0
    out = capfd.readouterr().out
    [line] = [line for line in out.splitlines() if line.startswith("Waiting for the right")]
    assert reason in line
    assert "2027Q3" not in locked_quarters(three_calls)

    assert main(["export"], labels=sheet) == 1
    line = error_line(capfd)
    assert "nothing to add: " in line
    assert reason in line
    assert sheet.read_text() == before
    assert {p: p.read_text() for p in sheet.parent.rglob("NVDA-2027Q3-*.txt")} == kept

    # The right one arrives, and the answers about it count.
    store_call(three_calls, held, f"Welcome to {held}.", DELAY_QUOTE)
    assert main(["score"], labels=sheet) == 0
    assert "2027Q3" in locked_quarters(three_calls)
    assert "Waiting" not in capfd.readouterr().out


def test_a_call_whose_transcript_is_gone_is_not_locked(three_calls, sheet, capfd):
    main(["export"], labels=sheet)
    fill_in(sheet, "2027Q2")
    store_call(three_calls, "2027Q2")
    capfd.readouterr()

    assert main(["score"], labels=sheet) == 0
    assert "NVDA 2027Q2 (no transcript of it is stored)" in capfd.readouterr().out
    assert locked_quarters(three_calls) == []


SHUT_OUT = "Every other reading made until now is shut out of later exports for good."


def test_a_first_export_of_one_quarter_says_what_it_shuts_out(three_calls, sheet, capfd):
    assert main(["export", "--quarter", "2027Q3"], labels=sheet) == 0
    assert SHUT_OUT in capfd.readouterr().out

    assert main(["export"], labels=sheet) == 1
    assert SHUT_OUT not in capfd.readouterr().out
    assert quarters(sheet) == ["2027Q3"]

    sheet.unlink()
    assert main(["export"], labels=sheet) == 0
    assert SHUT_OUT not in capfd.readouterr().out


def test_what_is_shut_out_is_said_before_anything_is_written(three_calls, tmp_path, capfd):
    (tmp_path / "local").write_text("a file where the folder should be")

    assert main(["export", "--quarter", "2027Q3"], labels=tmp_path / "local" / "l.yaml") == 2
    assert SHUT_OUT in capfd.readouterr().out


def test_the_help_says_what_a_first_export_of_one_quarter_shuts_out(capfd):
    with pytest.raises(SystemExit):
        main(["export", "--help"])

    words = " ".join(capfd.readouterr().out.split())
    assert "it shuts every other reading made before it out of later exports, for good" in words
