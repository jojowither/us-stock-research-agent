"""The stored answers about releases, checked again without a model. Every release is made up."""

from datetime import UTC, datetime

import psycopg
import pytest
import yaml
from test_release_reader import RELEASE, REVENUE_ROW, checked, eps, money, outlook

from earnings_signals import store
from earnings_signals.release_replay import main

GROWTH = "Revenue grew 14 percent to $4.4 billion."
TEXT = f"{RELEASE}\n{GROWTH}"
FOUND = {
    "revenue": money(REVENUE_ROW, "$5,123"),
    "eps_gaap": eps("Basic $1.12 $0.92 $3.05 $2.40", "$1.12"),
    "next_quarter": outlook(
        revenue=money("Revenue is expected to be $5.50 billion, plus or minus 2%.", "$5.50 billion, plus or minus 2%")  # noqa: E501
    ),
    "year": outlook(
        revenue=money("We expect total revenue of $19.0 billion to $19.4 billion.", "$19.0 billion to $19.4 billion")  # noqa: E501
    )
    | {"period": "2027"},
}  # fmt: skip


@pytest.fixture
def path(tmp_path):
    return tmp_path / "local" / "release-checks.yaml"


@pytest.fixture
def database(earnings_database, announcement, monkeypatch) -> str:
    """One stored release and no reading of it."""
    monkeypatch.setenv("DATABASE_URL", earnings_database)
    with psycopg.connect(earnings_database) as conn:
        store.save_announcement(conn, 1, announcement.model_copy(update={"release_text": TEXT}))
    return earnings_database


def save(database: str, *, answer_kept: bool = True, day: int = 1, **found) -> None:
    changes = {"read_at": datetime(2026, 12, day, tzinfo=UTC)}
    reading = checked(TEXT, **found).model_copy(
        update=changes if answer_kept else changes | {"answer": None}
    )
    with psycopg.connect(database) as conn:
        store.save_release_reading(conn, 1, reading)


def entries(path) -> list[dict]:
    return yaml.safe_load(path.read_text("utf-8"))


def change(path, **changes) -> None:
    [entry] = entries(path)
    path.write_text(yaml.safe_dump([entry | changes]), encoding="utf-8")


def test_a_stored_answer_is_exported_with_what_was_refused_and_replays_the_same(
    database, path, capsys
):
    save(database, **FOUND)

    assert main(["export"], path=path) == 0
    [entry] = entries(path)
    assert entry["expected"] == {
        "gives_outlook": "given",
        "year": "2027",
        "revenue": "5123000000",
        "eps_gaap": "refused",
        "next_quarter_revenue": "5390000000 to 5610000000",
        "year_revenue": "19000000000 to 19400000000",
    }
    assert (entry["worked_out"], entry["checked"]) == (False, None)
    assert entry["answer"]["eps_gaap"]["figure"] == "$1.12"

    assert main([], path=path) == 0
    out = capsys.readouterr().out
    assert "Replayed 1 of 1 answers: 0 not as on the list." in out
    assert "1 not checked by hand" in out


def test_a_reading_without_its_answer_is_worked_out_of_what_it_kept(database, path, capsys):
    save(database, answer_kept=False, **FOUND)

    assert main(["export"], path=path) == 0
    [entry] = entries(path)
    assert entry["worked_out"] is True
    assert entry["expected"] == {
        "gives_outlook": "given",
        "year": "2027",
        "revenue": "5123000000",
        "next_quarter_revenue": "5390000000 to 5610000000",
        "year_revenue": "19000000000 to 19400000000",
    }
    assert entry["answer"]["revenue"] == money(REVENUE_ROW, "$5,123")
    assert "Not worked out, so not tested: NVDA 2027Q3 (eps_gaap)." in capsys.readouterr().out

    assert main([], path=path) == 0
    assert "not one that was refused or never given" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("expected", "line"),
    [
        ({"revenue": "5123000001"}, "revenue: expected a figure, now another figure"),
        ({"revenue": "refused"}, "revenue: expected refused, now a figure"),
        ({"revenue": "5123000000", "eps_gaap": "1.10"}, "eps_gaap: expected a figure, now nothing"),
        ({}, "revenue: expected nothing, now a figure"),
        ({"revenue": "5.1 billion"}, "revenue: expected something unreadable, now a figure"),
    ],
)
def test_an_outcome_that_is_not_as_on_the_list_is_named_without_its_figure(
    database, path, capsys, expected, line
):
    save(database, revenue=FOUND["revenue"])
    main(["export"], path=path)
    change(path, expected={"gives_outlook": "none"} | expected, checked=True)
    capsys.readouterr()

    assert main([], path=path) == 1
    out = capsys.readouterr().out
    assert f"NVDA 2027Q3: {line}\n" in out
    assert "1 not as on the list" in out
    assert "5123" not in out
    assert "5,123" not in out


@pytest.mark.parametrize("revenue", [4400000000, "4,400,000,000", 4.4e9])
def test_a_known_failure_written_by_hand_is_tested(database, path, capsys, revenue):
    save(database, revenue=FOUND["revenue"])
    main(["export"], path=path)
    [entry] = entries(path)
    release = TEXT.replace("Total revenue $5,123", "Total chips $5,123")
    with psycopg.connect(database) as conn:
        conn.execute("UPDATE earnings.announcements SET release_text = %s", (release,))
        conn.commit()
    change(
        path,
        expected={"gives_outlook": "none", "revenue": revenue},
        answer=entry["answer"] | {"revenue": money(GROWTH, "$4.4 billion", "billions")},
        checked=True,
    )
    capsys.readouterr()

    assert main([], path=path) == 0
    out = capsys.readouterr().out
    assert "0 not as on the list" in out
    assert "not checked by hand" not in out
    assert "Not on the list: NVDA 2027Q3" in out


def test_export_adds_what_is_new_and_keeps_what_was_checked(database, path, capsys):
    save(database, answer_kept=False, revenue=FOUND["revenue"])
    main(["export"], path=path)
    change(path, checked=True)
    assert main(["export"], path=path) == 0
    assert "Added 0 answers" in capsys.readouterr().out

    # Read again: the same figure from other words, so what a person checked still holds.
    row = "Total revenue $5,123 $4,270"
    save(database, day=2, revenue=money(row, "$5,123"))
    assert main(["export"], path=path) == 0
    assert [entry["checked"] for entry in entries(path)] == [True, True]

    # Another outcome has to be checked.
    save(database, day=3, revenue=money(row, "$4,270"))
    assert main(["export"], path=path) == 0
    assert [entry["checked"] for entry in entries(path)] == [True, True, None]


def test_an_answer_about_a_release_replaced_since_is_not_tested(
    database, path, announcement, capsys
):
    save(database, revenue=FOUND["revenue"])
    main(["export"], path=path)
    with psycopg.connect(database) as conn:
        conn.execute("UPDATE earnings.announcements SET accession_number = '0000000001-26-000009'")
        conn.commit()

    assert main([], path=path) == 1
    out = capsys.readouterr().out
    assert "NVDA 2027Q3: not tested, its release is not the one stored now" in out
    assert "Replayed 0 of 1 answers" in out


def test_a_crash_of_the_checks_is_an_outcome_and_hides_no_words(
    database, path, monkeypatch, capsys
):
    save(database, revenue=FOUND["revenue"])
    main(["export"], path=path)

    def crash(*_):
        raise IndexError(GROWTH)

    monkeypatch.setattr("earnings_signals.release_replay.checked_reading", crash)
    capsys.readouterr()

    assert main([], path=path) == 1
    captured = capsys.readouterr()
    assert "NVDA 2027Q3: the checks failed with IndexError" in captured.out
    assert GROWTH not in captured.out + captured.err


def test_the_database_is_only_read(database, path, monkeypatch):
    save(database, **FOUND)
    may_write = []
    monkeypatch.setattr(
        "earnings_signals.readings.require_tables",
        lambda conn: may_write.append(not conn.read_only),
    )

    main(["export"], path=path)
    main([], path=path)

    assert may_write == [False, False]


def test_without_a_list_the_command_says_how_to_make_one(database, path, capsys):
    assert main([], path=path) == 2
    err = capsys.readouterr().err
    assert err.startswith("signals-replay-releases: ")
    assert "run `signals-replay-releases export` first" in err
    assert err.count("\n") == 1


@pytest.mark.parametrize(
    ("content", "part"),
    [
        ("- a: [", "is not valid YAML (line "),
        ("- ticker: NVDA\n", "entry 1.fiscal_quarter: Field required"),
        ("words", "entry 1: Input should be a valid list"),
    ],
)
def test_a_broken_list_is_one_line(database, path, capsys, content, part):
    path.parent.mkdir()
    path.write_text(content, encoding="utf-8")

    assert main([], path=path) == 2
    err = capsys.readouterr().err
    assert part in err
    assert err.count("\n") == 1


def test_a_list_that_cannot_be_written_is_one_line(database, path, capsys):
    save(database, revenue=FOUND["revenue"])
    path.parent.write_text("a file, not a folder", encoding="utf-8")

    assert main(["export"], path=path) == 2
    err = capsys.readouterr().err
    assert err.startswith("signals-replay-releases: cannot ")
    assert err.count("\n") == 1


def test_an_unreachable_database_is_one_line(path, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:stock@localhost:1/none")

    assert main(["export"], path=path) == 2
    err = capsys.readouterr().err
    assert err.startswith("signals-replay-releases: ")
    assert err.count("\n") == 1


@pytest.mark.parametrize("arguments", [["export"], []])
def test_a_database_that_cannot_be_read_is_one_line(database, path, capsys, arguments):
    save(database, revenue=FOUND["revenue"])
    main(["export"], path=path)
    with psycopg.connect(database) as conn:
        conn.execute("ALTER TABLE earnings.release_reading_log DROP COLUMN reading")
    capsys.readouterr()

    assert main(arguments, path=path) == 1
    err = capsys.readouterr().err
    assert err.startswith("signals-replay-releases: the database could not list the readings (")
    assert err.count("\n") == 1


def test_a_database_without_the_tables_is_one_line(empty_database, path, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", empty_database)

    assert main(["export"], path=path) == 2
    assert "the earnings tables do not exist yet" in capsys.readouterr().err
