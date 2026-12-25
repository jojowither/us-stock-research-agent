"""`signals-label`: a person checks about 20 Call Readings by hand, without seeing a price, and
the score says how far the readings can be trusted (ADR 0008)."""

import argparse
import random
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool, TypeAdapter, ValidationError

from earnings_signals import store
from earnings_signals.calls import FiscalQuarter
from earnings_signals.groups import Group, group_of
from earnings_signals.readings import (
    can_be_validated,
    chosen_call_readings,
    find_release,
    find_transcript,
    require_tables,
    require_verdicts,
    stored_calls,
    valid_quarter,
)
from earnings_signals.signals import CallReading, CallSignal, Evidence, OutlookItem, SignalKind
from stock_agent import db
from stock_agent.error_text import first_line
from stock_agent.facts import Ticker
from stock_agent.passing import Failure
from stock_agent.settings import DatabaseSettings, explain

# Relative to the working directory, as for stock-judge-calibrate: run from a checkout's root,
# where git ignores local/ (the sheet quotes transcripts).
DEFAULT_LABELS = Path("local/labels.yaml")
# Next to the sheet, so inside local/ as well.
CALLS_FOLDER = "calls"
DEFAULT_COUNT = 20
# Fixed, so the same readings give the same sheet.
SEED = 20261224
# Looked for on purpose: a random sample would hold too few of them to say anything.
SOUGHT_KINDS = {SignalKind.GUIDANCE_CUT, SignalKind.CUSTOMER_DELAY}

HOW_TO_FILL = f"""\
# Hand check of the call readings. Do not look at share prices until it is done.
# For each call, read the file named in texts, then fill in the empty fields:
#   correct              yes or no: did management say this, and is it this kind of signal?
#   new_in_call_correct  yes or no: is new_in_call right? Leave it empty if correct is no.
#   missed               kinds the call has but the model did not list, e.g. [cautious_tone].
#                        Kinds: {", ".join(SignalKind)}.
#   checked              yes once you have read the call, also when nothing was missed.
#   lowered, earlier_outlook  not to be judged: they only help you compare a guidance cut.
# Then run: uv run signals-label score
# This file and calls/ hold transcripts: keep them out of git, issues and pull requests.
"""


class LabelledSignal(BaseModel):
    """One Call Signal as the model gave it, with the person's answers."""

    model_config = ConfigDict(extra="forbid")

    kind: SignalKind
    new_in_call: bool
    explanation: str
    evidence: list[Evidence]
    # Left out of the sheet when there is none: an empty field asks the person for an answer.
    lowered: OutlookItem | None = Field(default=None, exclude_if=lambda value: value is None)
    earlier_outlook: Evidence | None = Field(default=None, exclude_if=lambda value: value is None)
    # None until the person has answered. Strict, so only YAML's own yes and no are taken.
    correct: StrictBool | None = None
    new_in_call_correct: StrictBool | None = None

    @property
    def answered(self) -> bool:
        return self.correct is False or None not in (self.correct, self.new_in_call_correct)


class LabelledCall(BaseModel):
    """One Call Reading of the sheet."""

    model_config = ConfigDict(extra="forbid")

    ticker: Ticker
    fiscal_quarter: FiscalQuarter
    # The file with the call's transcript and release, to judge what was missed.
    texts: str
    # What the reading was made with. A label is about this reading, not one made since.
    model: str
    instructions_hash: str
    signals: list[LabelledSignal]
    missed: list[SignalKind] = []
    # Without it, an untouched call with no signals would count as one with nothing missed.
    checked: StrictBool | None = None

    def is_about(self, reading: CallReading | None) -> bool:
        return reading is not None and (
            (self.model, self.instructions_hash) == (reading.model, reading.instructions_hash)
            and [
                CallSignal(**signal.model_dump(include=set(CallSignal.model_fields)))
                for signal in self.signals
            ]
            == reading.signals
        )

    @property
    def labelled(self) -> bool:
        return self.checked is True and all(signal.answered for signal in self.signals)

    @property
    def touched(self) -> bool:
        return (
            self.checked is not None
            or bool(self.missed)
            or any(s.correct is not None or s.new_in_call_correct is not None for s in self.signals)
        )


SHEET = TypeAdapter(list[LabelledCall])


def main(argv: list[str] | None = None, *, labels: Path = DEFAULT_LABELS) -> int:
    parser = argparse.ArgumentParser(
        prog="signals-label", description="Check a sample of the call readings by hand."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export", help=f"write the sheet to fill in, {labels}")
    export.add_argument(
        "--count",
        type=int,
        default=DEFAULT_COUNT,
        metavar="N",
        help="readings to check (default: %(default)s)",
    )
    export.add_argument(
        "--quarter",
        metavar="2027Q3",
        help="only readings of this fiscal quarter, also of calls the validation leaves out",
    )
    export.add_argument(
        "--force", action="store_true", help="overwrite a sheet even if it holds labels"
    )
    commands.add_parser("score", help="compare the filled-in sheet with the readings")
    args = parser.parse_args(argv)
    try:
        if args.command == "score":
            _score(labels)
        else:
            print(_export(labels, args.count, valid_quarter(args.quarter), args.force))
    except Failure as error:
        print(f"signals-label: {error}", file=sys.stderr)
        return 2 if error.setup else 1
    return 0


def _export(labels: Path, count: int, quarter: FiscalQuarter | None, force: bool) -> str:
    """Write the sheet and each call's texts. Returns the line to print."""
    if count < 1:
        raise Failure("--count must be at least 1", setup=True)
    if labels.exists() and not force:
        _refuse_to_lose_labels(labels)
    chosen = _from_database(lambda conn: _sample(conn, count, quarter))
    try:
        (labels.parent / CALLS_FOLDER).mkdir(parents=True, exist_ok=True)
        for reading, text in chosen:
            _texts_path(labels, reading).write_text(text, encoding="utf-8")
        labels.write_text(render_sheet([r for r, _ in chosen], labels), encoding="utf-8")
    except OSError as error:
        raise Failure(f"cannot write {labels} ({error.strerror})", setup=True) from error
    return f"Wrote {len(chosen)} readings to {labels}; fill it in, then run `signals-label score`"


def _refuse_to_lose_labels(labels: Path) -> None:
    kept = "so it was kept (--force overwrites it)"
    try:
        has_labels = any(call.touched for call in load_sheet(labels))
    except ValueError as error:
        raise Failure(f"{error}; it may hold labels, {kept}", setup=True) from error
    if has_labels:
        raise Failure(f"{labels} already holds labels, {kept}", setup=True)


def _sample(
    conn: psycopg.Connection, count: int, quarter: FiscalQuarter | None
) -> list[tuple[CallReading, str]]:
    """The readings chosen among those that count, each with its call's texts."""
    eligible = {
        (call.ticker, call.fiscal_quarter)
        for call in stored_calls(conn, quarter)
        if group_of(call.ticker) is Group.VALIDATION
        and (quarter is not None or can_be_validated(call))
    }
    readings, some_do_not_count = [], False
    for key, chosen in chosen_call_readings(conn).items():
        if key not in eligible:
            continue
        if (reading := chosen.reading) is None:
            raise Failure(
                "a stored reading has an outdated format; `uv run signals-read --redo` reads "
                "the outdated ones again"
            )
        if chosen.counts:
            readings.append(reading)
        else:
            some_do_not_count = True
    if not readings:
        which = f" for {quarter}" if quarter else ""
        if some_do_not_count:
            raise Failure(
                f"none of the stored readings counts{which}; `uv run signals-read --redo` reads "
                "those calls again"
            )
        raise Failure(
            f"no readings of the Validation Group are stored yet{which}; make them with "
            "`uv run signals-read`"
        )
    return [(reading, _call_texts(conn, reading)) for reading in choose(readings, count)]


def _from_database[T](query: Callable[[psycopg.Connection], T]) -> T:
    """What `query` reads; raises Failure when it cannot."""
    try:
        settings = DatabaseSettings()
    except ValidationError as error:
        problems = "; ".join(explain(problem) for problem in error.errors())
        raise Failure(problems, setup=True) from None
    try:
        with db.connect(settings.database_url) as conn:
            require_tables(conn)
            require_verdicts(conn)
            return query(conn)
    except db.DatabaseUnreachable as error:
        raise Failure(str(error), setup=True) from error
    except psycopg.Error as error:
        raise Failure(f"the database could not list the readings ({first_line(error)})") from error


def _texts_path(labels: Path, reading: CallReading) -> Path:
    return labels.parent / CALLS_FOLDER / f"{reading.ticker}-{reading.fiscal_quarter}.txt"


def _call_texts(conn: psycopg.Connection, reading: CallReading) -> str:
    """The call's transcript, then the release, as they are stored now."""
    transcript = find_transcript(conn, reading.ticker, reading.fiscal_quarter)
    release = find_release(conn, reading.ticker, reading.fiscal_quarter)
    return "\n\n".join(
        [
            f"EARNINGS CALL: {reading.ticker} {reading.fiscal_quarter}",
            "No transcript is stored." if transcript is None else transcript.text,
            "EARNINGS RELEASE",
            "No earnings release is stored." if release is None else release.release_text,
        ]
    )


def choose(readings: Sequence[CallReading], count: int) -> list[CallReading]:
    """Up to half with a sought kind, at least a quarter without any signal, and the rest at
    random, as far as the readings allow; in random order, the same each time."""
    pick = random.Random(SEED)

    def draw(pool: list[CallReading], number: int) -> list[CallReading]:
        return pick.sample(pool, max(0, min(number, len(pool))))

    sought = [r for r in readings if any(s.kind in SOUGHT_KINDS for s in r.signals)]
    others = [r for r in readings if r not in sought]
    chosen = draw(sought, count // 2)
    chosen += draw([r for r in others if not r.signals], min(count // 4, count - len(chosen)))
    chosen += draw([r for r in others if r not in chosen], count - len(chosen))
    pick.shuffle(chosen)
    return chosen


def render_sheet(readings: Sequence[CallReading], labels: Path) -> str:
    calls = [
        LabelledCall(
            ticker=reading.ticker,
            fiscal_quarter=reading.fiscal_quarter,
            texts=str(_texts_path(labels, reading)),
            model=reading.model,
            instructions_hash=reading.instructions_hash,
            signals=[LabelledSignal(**signal.model_dump()) for signal in reading.signals],
        )
        for reading in readings
    ]
    # One dump each, for an empty line between the calls.
    entries = [
        yaml.dump(
            [call.model_dump(mode="json")],
            Dumper=_SheetDumper,
            allow_unicode=True,
            sort_keys=False,
            width=100,
        )
        for call in calls
    ]
    return "\n".join([HOW_TO_FILL, *entries])


class _SheetDumper(yaml.SafeDumper):
    """Writes an unanswered field as empty rather than `null`."""


def _represent_none(dumper: yaml.SafeDumper, _: None) -> Any:
    return dumper.represent_scalar("tag:yaml.org,2002:null", "")


_SheetDumper.add_representer(type(None), _represent_none)


def load_sheet(path: Path) -> list[LabelledCall]:
    """The sheet at `path`. Raises ValueError saying where it is wrong, without quoting it."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ValueError(f"cannot read {path} ({error.strerror})") from error
    except UnicodeDecodeError as error:
        raise ValueError(f"{path} is not UTF-8 text") from error
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = "" if mark is None else f" (line {mark.line + 1})"
        raise ValueError(f"{path} is not valid YAML{where}") from error
    try:
        return SHEET.validate_python(raw)
    except ValidationError as error:
        problem = error.errors()[0]
        raise ValueError(f"{path}: {_explain_entry(raw, problem['loc'], problem['msg'])}") from None


def _explain_entry(raw: object, loc: tuple[int | str, ...], message: str) -> str:
    """Which field of which call is wrong, e.g. "NVDA 2027Q3, signal 1: correct must be ..."."""
    if not loc or not isinstance(raw, list) or not isinstance(loc[0], int):
        return "it is not a list of calls"
    entry = raw[loc[0]]
    where = f"entry {loc[0] + 1}"
    if isinstance(entry, dict) and {"ticker", "fiscal_quarter"} <= entry.keys():
        where += f" ({entry['ticker']} {entry['fiscal_quarter']})"
    rest = list(loc[1:])
    if len(rest) > 1 and rest[0] == "signals" and isinstance(rest[1], int):
        where += f", signal {rest[1] + 1}"
        rest = rest[2:]
    if not rest:
        return f"{where}: {message}"
    name = str(rest[0])
    if name in ("correct", "new_in_call_correct", "checked"):
        return f"{where}: {name} must be yes or no, or empty"
    if name == "missed":
        return f"{where}: missed must be a list of kinds: {', '.join(SignalKind)}"
    return f"{where}: {name}: {message}"


def _score(labels: Path) -> None:
    """Print the score, then store its counts for the page. Raises Failure."""
    try:
        calls = load_sheet(labels)
    except ValueError as error:
        raise Failure(str(error), setup=True) from error
    _from_database(lambda conn: _print_and_keep(conn, calls))


def _print_and_keep(conn: psycopg.Connection, calls: Sequence[LabelledCall]) -> None:
    """Raises Failure when the reading on the sheet no longer counts, or when the counts cannot be
    stored; the score is printed by then."""
    readings = {
        key: chosen.reading for key, chosen in chosen_call_readings(conn).items() if chosen.counts
    }
    changed = [
        f"{call.ticker} {call.fiscal_quarter}"
        for call in calls
        if not call.is_about(readings.get((call.ticker, call.fiscal_quarter)))
    ]
    if changed:
        raise Failure(
            f"the reading that counts is not the one on the sheet for {', '.join(changed)}; "
            "remove those entries, or write a new sheet with `signals-label export --force`",
            setup=True,
        )
    print(score_report(calls), flush=True)
    finished = [call for call in calls if call.labelled]
    if not finished:
        return
    try:
        kept = _keep(conn, finished)
        conn.commit()
    except psycopg.Error as error:
        raise Failure(
            f"the score could not be stored for the page ({first_line(error)})"
        ) from error
    for line in kept:
        print(line)


def _keep(conn: psycopg.Connection, finished: Sequence[LabelledCall]) -> list[str]:
    """Store the counts of the finished calls: the sheet itself quotes transcripts and never
    leaves local/. A sheet with fewer calls than were checked before replaces nothing. Returns a
    line for each such case."""
    store.apply_schema(conn)
    kept = []
    for model, instructions in {(call.model, call.instructions_hash) for call in finished}:
        checked = [c for c in finished if (c.model, c.instructions_hash) == (model, instructions)]
        before = store.find_hand_check(conn, model, instructions)
        if before is not None and before.calls > len(checked):
            kept.append(
                f"The page keeps the earlier hand check of {before.calls} calls, since this sheet "
                f"has only {len(checked)} finished (model {model}, instructions {instructions})"
            )
            continue
        found = store.HandCheck(
            calls=len(checked),
            missed=sum(len(set(call.missed)) for call in checked),
            checked_at=datetime.now(UTC),
        )
        store.save_hand_check(conn, model, instructions, found)
    return kept


def score_report(calls: Sequence[LabelledCall]) -> str:
    """How often the readings were right, by kind. Holds no word of a transcript."""
    lines = []
    for kind in SignalKind:
        signals = [s for call in calls for s in call.signals if s.kind is kind]
        precision = [s.correct for s in signals if s.correct is not None]
        # Whether a signal that is not there is new in the call means nothing.
        new_in_call = [
            s.new_in_call_correct
            for s in signals
            if s.correct is not False and s.new_in_call_correct is not None
        ]
        missed = sum(kind in call.missed for call in calls)
        lines.append(
            f"{kind}: precision {_share(precision)}, missed {missed}, "
            f"new_in_call agreement {_share(new_in_call)}"
        )
    unlabelled = sum(not call.labelled for call in calls)
    lines.append(f"Still unlabelled: {unlabelled} of {len(calls)} entries")
    return "\n".join(lines)


def _share(answers: Sequence[bool]) -> str:
    share = f"{sum(answers)}/{len(answers)}"
    return f"{share} ({sum(answers) / len(answers):.0%})" if answers else share
