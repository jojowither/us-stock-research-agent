"""`signals-label`: a person checks about 20 Call Readings by hand, without seeing a price, and
the score says how far the readings can be trusted (ADR 0008)."""

import argparse
import random
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import psycopg
import yaml
from pydantic import BaseModel, ConfigDict, StrictBool, TypeAdapter, ValidationError

from earnings_signals import store
from earnings_signals.calls import FiscalQuarter
from earnings_signals.reading import can_be_validated, find_release, stored_readings
from earnings_signals.signals import CallReading, CallSignal, Evidence, SignalKind
from earnings_signals.universe import Group, group_of
from stock_agent import db
from stock_agent.error_text import first_line
from stock_agent.facts import Ticker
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
    if args.command == "score":
        return _score(labels)
    return _export(labels, args.count, args.quarter, args.force)


def _export(labels: Path, count: int, quarter: str | None, force: bool) -> int:
    if count < 1:
        _complain("--count must be at least 1")
        return 2
    if labels.exists() and not force:
        try:
            has_labels = any(call.touched for call in load_sheet(labels))
        except ValueError as error:
            _complain(f"{error}; it may hold labels, so it was kept (--force overwrites it)")
            return 2
        if has_labels:
            _complain(f"{labels} already holds labels, so it was kept (--force overwrites it)")
            return 2

    def sample(conn: psycopg.Connection) -> list[tuple[CallReading, str]] | None:
        """The chosen readings with their texts; None when one is in an older format."""
        eligible = {
            (call.ticker, call.fiscal_quarter)
            for call in store.stored_calls(conn)
            if group_of(call.ticker) is Group.VALIDATION
            and (can_be_validated(call) if quarter is None else call.fiscal_quarter == quarter)
        }
        readings = []
        for key, reading in stored_readings(conn).items():
            if key in eligible:
                if reading is None:
                    return None
                readings.append(reading)
        return [(reading, _call_texts(conn, reading)) for reading in choose(readings, count)]

    result = _from_database(sample)
    if isinstance(result, int):
        return result
    if result is None:
        _complain(
            "a stored reading has an outdated format; `uv run signals-read --redo` reads the "
            "outdated ones again"
        )
        return 1
    if not result:
        which = f" for {quarter}" if quarter else ""
        _complain(
            f"no readings of the Validation Group are stored yet{which}; make them with "
            "`uv run signals-read`"
        )
        return 1
    chosen = [reading for reading, _ in result]
    try:
        (labels.parent / CALLS_FOLDER).mkdir(parents=True, exist_ok=True)
        for reading, text in result:
            _texts_path(labels, reading).write_text(text, encoding="utf-8")
        labels.write_text(render_sheet(chosen, labels), encoding="utf-8")
    except OSError as error:
        _complain(f"cannot write {labels} ({error.strerror})")
        return 2
    print(f"Wrote {len(chosen)} readings to {labels}; fill it in, then run `signals-label score`")
    return 0


def _from_database[T](query: Callable[[psycopg.Connection], T]) -> T | int:
    """What `query` reads, or the exit code after saying in one line why it could not."""
    try:
        settings = DatabaseSettings()
    except ValidationError as error:
        for problem in error.errors():
            _complain(explain(problem))
        return 2
    try:
        with db.connect(settings.database_url) as conn:
            if not store.is_ready(conn):
                _complain(
                    "no readings of the Validation Group are stored yet; make them with "
                    "`uv run signals-read`"
                )
                return 1
            return query(conn)
    except db.DatabaseUnreachable as error:
        _complain(str(error))
    except psycopg.Error as error:
        _complain(f"the database could not list the readings ({first_line(error)})")
    return 2


def _texts_path(labels: Path, reading: CallReading) -> Path:
    return labels.parent / CALLS_FOLDER / f"{reading.ticker}-{reading.fiscal_quarter}.txt"


def _call_texts(conn: psycopg.Connection, reading: CallReading) -> str:
    """The call's transcript, then the release, as they are stored now."""
    transcript = store.find_transcript(conn, reading.ticker, reading.fiscal_quarter)
    release = find_release(conn, reading.ticker, reading.fiscal_quarter)
    return "\n\n".join(
        [
            f"EARNINGS CALL: {reading.ticker} {reading.fiscal_quarter}",
            "No transcript is stored." if transcript is None else transcript.text,
            "EARNINGS RELEASE",
            release or "No earnings release is stored.",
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


def _score(labels: Path) -> int:
    try:
        calls = load_sheet(labels)
    except ValueError as error:
        _complain(str(error))
        return 2
    readings = _from_database(stored_readings)
    if isinstance(readings, int):
        return readings
    changed = [
        f"{call.ticker} {call.fiscal_quarter}"
        for call in calls
        if not call.is_about(readings.get((call.ticker, call.fiscal_quarter)))
    ]
    if changed:
        _complain(
            f"the stored reading differs from the one on the sheet for {', '.join(changed)}; "
            "remove those entries, or write a new sheet with `signals-label export --force`"
        )
        return 2
    print(score_report(calls))
    return 0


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


def _complain(problem: str) -> None:
    print(f"signals-label: {problem}", file=sys.stderr)
