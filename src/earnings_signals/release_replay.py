"""`signals-replay-releases`: checks the stored answers of the model against the stored releases
again, without a model, and compares what is kept with a list checked by hand. The list holds
answers and figures, so it stays in local/; the output names neither (ADR 0008)."""

import argparse
import re
import sys
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from itertools import combinations_with_replacement
from pathlib import Path
from typing import Annotated, Any

import psycopg
import yaml
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    StrictBool,
    TypeAdapter,
    ValidationError,
)

from earnings_signals import store
from earnings_signals.calls import Announcement, FiscalQuarter
from earnings_signals.readings import find_release, require_tables
from earnings_signals.release_instructions import ReleaseFigures, Unit
from earnings_signals.release_reader import checked_reading
from earnings_signals.release_reading import Amount, FigureName, Range, ReleaseReading
from earnings_signals.release_text import find_expressions
from stock_agent import db
from stock_agent.error_text import first_line
from stock_agent.facts import Ticker
from stock_agent.passing import Failure
from stock_agent.settings import DatabaseSettings, explain

COMMAND = "signals-replay-releases"
# Relative to the working directory, as for `signals-label`: git ignores local/.
DEFAULT_LIST = Path("local/release-checks.yaml")
REFUSED = "refused"
GIVES_OUTLOOK = "gives_outlook"
YEAR = "year"
OUTLOOK_WORDS = {True: "given", False: "none", None: "unknown"}

HOW_TO_CHECK = """\
# What the checks should make of the model's answers. For each entry, compare `expected` with the
# release itself on sec.gov and correct it where it is wrong:
#   a figure       in dollars, 1200000000 or 1.10, or a range, 1.10 to 1.20
#   refused        the answer gives a figure, but not the right one
#   gives_outlook  given, none, or unknown
# Then write `checked: yes`. An entry with `worked_out: true` was made from a reading whose answer
# was not kept: it holds the figures that passed, and nothing that was refused.
# To add a known failure, copy an entry and write the answer the model gave.
# Then run: uv run signals-replay-releases
# This file holds real releases' words and figures: keep it out of git, issues and pull requests.
"""


class ReplayCase(BaseModel):
    """One answer of the model, and what the checks should make of it."""

    model_config = ConfigDict(extra="forbid")

    ticker: Ticker
    fiscal_quarter: FiscalQuarter
    release_accession: str
    # Made from the figures a reading kept, because its answer was not stored.
    worked_out: bool = False
    # Yes once a person compared `expected` with the release.
    checked: StrictBool | None = None
    # By the name of the figure, "gives_outlook", or "year" for the year an outlook is for.
    # YAML makes numbers of figures written without quotation marks.
    expected: dict[str, Annotated[str, BeforeValidator(str)]]
    answer: ReleaseFigures

    @property
    def name(self) -> str:
        return f"{self.ticker} {self.fiscal_quarter}"

    def is_of(self, release: Announcement) -> bool:
        return (self.ticker, self.fiscal_quarter, self.release_accession) == (
            release.ticker,
            release.fiscal_quarter,
            release.accession_number,
        )

    def differences(self, now: dict[str, str]) -> list[str]:
        """Where the checks no longer do what is expected, without any figure."""
        # A worked-out answer has no figure that was refused, so only what it has is compared.
        names = self.expected if self.worked_out else self.expected | now
        return [
            f"{name}: expected {_kind(expected)}, now {_kind(found, beside=expected)}"
            for name in names
            if not _same(expected := self.expected.get(name), found := now.get(name))
        ]


CASES = TypeAdapter(list[ReplayCase])


def outcomes(reading: ReleaseReading) -> dict[str, str]:
    """What the checks made of an answer: each figure given, in dollars or "refused"."""
    found = {GIVES_OUTLOOK: OUTLOOK_WORDS[reading.gives_outlook]}
    if reading.year is not None:
        found[YEAR] = reading.year.period
    for name in FigureName:
        if name in reading.refused:
            found[name.value] = REFUSED
        elif (figure := reading.figure(name)) is not None:
            found[name.value] = _printed(figure)
    return found


def replay(answer: ReleaseFigures, release: Announcement) -> dict[str, str]:
    """What the checks of today make of the answer."""
    # Neither the model's name nor the time matters to a check.
    return outcomes(checked_reading(answer, release, "replay", datetime.now(UTC)))


def case_of(reading: ReleaseReading, release: Announcement) -> tuple[ReplayCase, list[str]]:
    """The case a stored reading makes, and the names of what could not be worked out of it."""
    stored = outcomes(reading)
    worked_out = reading.answer is None
    if reading.answer is not None:
        answer, expected = ReleaseFigures.model_validate(reading.answer), stored
    else:
        answer = _worked_out_answer(reading, release)
        now = replay(answer, release)
        expected = {name: value for name, value in stored.items() if now.get(name) == value}
    case = ReplayCase(
        ticker=reading.ticker,
        fiscal_quarter=reading.fiscal_quarter,
        release_accession=reading.release_accession,
        worked_out=worked_out,
        expected=expected,
        answer=answer,
    )
    return case, [name for name in stored if name not in expected]


def _worked_out_answer(reading: ReleaseReading, release: Announcement) -> ReleaseFigures:
    """An answer that gives the figures the reading kept: which of the numbers in its quote was
    copied, and in which unit, is found by trying."""

    def answer_with(found: dict[FigureName, dict[str, str]]) -> ReleaseFigures:
        def part(prefix: str) -> dict[str, Any]:
            return {
                name: found.get(FigureName(prefix + name))
                for name in ("revenue", "eps_gaap", "eps_non_gaap")
            }

        coming, year = part("next_quarter_"), part("year_")
        return ReleaseFigures.model_validate(
            part("")
            | {
                "gives_outlook": bool(reading.gives_outlook),
                "outlook_quote": None,
                "next_quarter": coming if any(coming.values()) else None,
                "year": year | {"period": reading.year.period}
                if reading.year and any(year.values())
                else None,
            }
        )

    found: dict[FigureName, dict[str, str]] = {}
    for name in FigureName:
        if (figure := reading.figure(name)) is None:
            continue
        for candidate in _candidates(figure.quote, has_unit=name.endswith("revenue")):
            if replay(answer_with({name: candidate}), release).get(name) == _printed(figure):
                found[name] = candidate
                break
    return answer_with(found)


def _candidates(quote: str, *, has_unit: bool) -> Iterator[dict[str, str]]:
    """Every figure the quote can have been given for, alone or up to three cells of a row."""
    for line in quote.split("\n"):
        for first, last in combinations_with_replacement(find_expressions(line), 2):
            figure = line[first.start : last.end].strip()
            if len(find_expressions(figure)) > 3:
                continue
            for unit in Unit if has_unit else (None,):
                found = {"quote": quote, "figure": figure}
                yield found if unit is None else found | {"unit": unit.value}


def _printed(figure: Amount | Range) -> str:
    if isinstance(figure, Amount):
        return f"{figure.value:f}"
    return f"{figure.low:f}" if figure.low == figure.high else f"{figure.low:f} to {figure.high:f}"


def _same(expected: str | None, found: str | None) -> bool:
    if expected is None or found is None:
        return expected == found
    return expected == found or (_numbers(expected) or [expected]) == (_numbers(found) or [found])


def _numbers(value: str) -> list[Decimal]:
    """The low and the high end; empty for a word."""
    try:
        ends = [Decimal(end.strip()) for end in re.split(r"\s+to\s+", value.replace(",", ""))]
    except InvalidOperation:
        return []
    return [ends[0], ends[-1]]


def _kind(value: str | None, beside: str | None = None) -> str:
    if value is None:
        return "nothing"
    if not _numbers(value):
        return value if value in (REFUSED, *OUTLOOK_WORDS.values()) else "something unreadable"
    return "another figure" if beside is not None and _numbers(beside) else "a figure"


def main(argv: list[str] | None = None, *, path: Path = DEFAULT_LIST) -> int:
    parser = argparse.ArgumentParser(
        prog=COMMAND,
        description="Check the stored answers about Earnings Releases again, without a model.",
    )
    parser.add_argument(
        "action",
        nargs="?",
        choices=["compare", "export"],
        default="compare",
        help=f"compare with the hand-checked list {path} (default), or add to it the stored "
        "answers it does not have",
    )
    action = parser.parse_args(argv).action
    try:
        cases = _load(path)
        if action == "export":
            _export(path, cases)
            return 0
        if not cases:
            raise Failure(f"{path} has no entries; run `{COMMAND} export` first", setup=True)
        return _compare(cases)
    except Failure as error:
        print(f"{COMMAND}: {error}", file=sys.stderr)
        return 2 if error.setup else 1


def _export(path: Path, cases: list[ReplayCase]) -> None:
    added, incomplete = 0, []
    for reading, release in _from_database(_newest_readings):
        if any(_covers(case, reading, release) for case in cases):
            continue
        try:
            case, missing = case_of(reading, release)
        except Exception as error:  # One release the checks cannot take must not hide the others.
            print(f"{reading.ticker} {reading.fiscal_quarter}: not added ({_crash(error)})")
            continue
        known = [other for other in cases if other.is_of(release)]
        # The same figures of the same release are right, whichever words give them.
        case.checked = (
            True if any(o.checked and o.expected == case.expected for o in known) else None
        )
        cases.append(case)
        added += 1
        if missing:
            incomplete.append(f"{case.name} ({', '.join(missing)})")
    if added:
        _write(path, cases)
    print(f"Added {added} answers to {path}, which has {len(cases)}.")
    if incomplete:
        print(f"Not worked out, so not tested: {'; '.join(incomplete)}.")
    if unchecked := sum(not case.checked for case in cases):
        print(f"{unchecked} not checked by hand yet: compare them with the releases.")


def _compare(cases: Sequence[ReplayCase]) -> int:
    def stored(
        conn: psycopg.Connection,
    ) -> tuple[list[Announcement | None], list[tuple[ReleaseReading, Announcement]]]:
        releases = [find_release(conn, case.ticker, case.fiscal_quarter) for case in cases]
        return releases, _newest_readings(conn)

    releases, readings = _from_database(stored)
    replayed = changed = 0
    for case, release in zip(cases, releases, strict=True):
        if release is None or not case.is_of(release):
            print(f"{case.name}: not tested, its release is not the one stored now")
            continue
        replayed += 1
        try:
            differences = case.differences(replay(case.answer, release))
        except Exception as error:  # A crash is an outcome too, and the others are still tested.
            differences = [_crash(error)]
        changed += bool(differences)
        for difference in differences:
            print(f"{case.name}: {difference}")
    print(f"Replayed {replayed} of {len(cases)} answers: {changed} not as on the list.")
    if worked_out := sum(case.worked_out for case in cases):
        print(
            f"{worked_out} answers were worked out from the figures kept: they show a figure that "
            "is lost or changed, not one that was refused or never given."
        )
    if unchecked := sum(not case.checked for case in cases):
        print(f"{unchecked} not checked by hand: they only show that an outcome changed.")
    if new := [
        f"{reading.ticker} {reading.fiscal_quarter}"
        for reading, release in readings
        if not any(_covers(case, reading, release) for case in cases)
    ]:
        print(f"Not on the list: {', '.join(new)}; run `{COMMAND} export` to add them.")
    return 1 if changed or not replayed else 0


def _covers(case: ReplayCase, reading: ReleaseReading, release: Announcement) -> bool:
    """Whether the case tests the reading's answer. For one without an answer any case of its
    release does: what is worked out of it depends on the checks."""
    if not case.is_of(release):
        return False
    return reading.answer is None or case.answer.model_dump(mode="json") == reading.answer


def _crash(error: Exception) -> str:
    # Its message can quote the release.
    return f"the checks failed with {type(error).__name__}"


def _newest_readings(conn: psycopg.Connection) -> list[tuple[ReleaseReading, Announcement]]:
    """The newest reading of each release stored now, whichever checks it was made under."""
    found = []
    for (ticker, quarter), log in store.release_reading_log(conn).items():
        release = find_release(conn, ticker, quarter)
        readings = [
            logged.reading
            for logged in log
            if logged.reading is not None
            and release is not None
            and logged.reading.release_accession == release.accession_number
        ]
        if readings:
            found.append((readings[-1], release))
    return found


def _from_database[T](query: Callable[[psycopg.Connection], T]) -> T:
    """What `query` reads; raises Failure when it cannot."""
    try:
        settings = DatabaseSettings()
    except ValidationError as error:
        problems = "; ".join(explain(problem) for problem in error.errors())
        raise Failure(problems, setup=True) from None
    try:
        with db.connect(settings.database_url) as conn:
            conn.read_only = True
            require_tables(conn)
            return query(conn)
    except db.DatabaseUnreachable as error:
        raise Failure(str(error), setup=True) from error
    except psycopg.Error as error:
        raise Failure(f"the database could not list the readings ({first_line(error)})") from error


def _load(path: Path) -> list[ReplayCase]:
    """The list, empty when there is none. Raises Failure saying where it is wrong, unquoted."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except OSError as error:
        raise Failure(f"cannot read {path} ({error.strerror})", setup=True) from error
    except (UnicodeDecodeError, yaml.YAMLError) as error:
        mark = getattr(error, "problem_mark", None)
        where = "" if mark is None else f" (line {mark.line + 1})"
        raise Failure(f"{path} is not valid YAML{where}", setup=True) from error
    try:
        return CASES.validate_python(raw or [])
    except ValidationError as error:
        problem = error.errors()[0]
        place = ".".join(str(part + 1 if isinstance(part, int) else part)
                         for part in problem["loc"])  # fmt: skip
        raise Failure(f"{path}: entry {place or 1}: {problem['msg']}", setup=True) from None


def _write(path: Path, cases: Sequence[ReplayCase]) -> None:
    entries = [
        yaml.safe_dump(
            [case.model_dump(mode="json")], allow_unicode=True, sort_keys=False, width=100
        )
        for case in cases
    ]
    # Written beside it first: the list holds a person's work.
    unfinished = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        unfinished.write_text("\n".join([HOW_TO_CHECK, *entries]), encoding="utf-8")
        unfinished.replace(path)
    except OSError as error:
        raise Failure(f"cannot write {path} ({error.strerror})", setup=True) from error


if __name__ == "__main__":
    sys.exit(main())
