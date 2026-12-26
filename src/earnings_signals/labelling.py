"""`signals-label`: a person answers the questions of a Call Reading by hand, without seeing the
model's answers or a price, and the score says how far the readings can be trusted (ADR 0008)."""

import argparse
import hashlib
import random
import sys
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import psycopg

from earnings_signals import store
from earnings_signals.calls import FiscalQuarter, previous_quarter
from earnings_signals.groups import Group, group_of
from earnings_signals.hand_check import CheckedCall, LockedAnswers, agreement_report, hand_check
from earnings_signals.hand_check_sheets import (
    HOW_TO_FILL,
    HOW_TO_JUDGE_QUOTES,
    BlindCall,
    JudgedCall,
    blind_entry,
    parse_blind_sheet,
    parse_quotes_sheet,
    quotes_entry,
    with_entries,
)
from earnings_signals.held_transcript import in_words
from earnings_signals.readings import (
    can_be_validated,
    chosen_call_readings,
    find_release,
    find_transcript,
    from_database,
    instructions_hash,
    require_verdicts,
    stored_calls,
    valid_quarter,
)
from earnings_signals.signals import VALIDATED_MODEL, CallReading, SignalKind, is_flagged
from earnings_signals.store import CallKey
from stock_agent.passing import Failure

# Relative to the working directory, as for stock-judge-calibrate: run from a checkout's root,
# where git ignores local/ (the files quote transcripts).
DEFAULT_LABELS = Path("local/labels.yaml")
# Next to the sheet, so inside local/ as well.
QUOTES_NAME = "quotes.yaml"
CALLS_FOLDER = "calls"
DEFAULT_COUNT = 40
# Fixed, so the same readings give the same sheet.
SEED = 20261224


def main(argv: list[str] | None = None, *, labels: Path = DEFAULT_LABELS) -> int:
    parser = argparse.ArgumentParser(
        prog="signals-label",
        description="Judge a sample of the calls by hand, then compare with the readings.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser(
        "export",
        help=f"write the sheet to fill in, {labels}, or add calls read since the last export",
    )
    export.add_argument(
        "--count",
        type=int,
        default=DEFAULT_COUNT,
        metavar="N",
        help="calls to have in all, those done included (default: %(default)s); the first export "
        "takes more where the sheet would otherwise show which calls are flagged",
    )
    export.add_argument(
        "--quarter",
        metavar="2027Q3",
        help="only calls of this fiscal quarter, also those the validation leaves out; as the "
        "first export it shuts every other reading made before it out of later exports, for good",
    )
    commands.add_parser(
        "score",
        help="lock the answers of every call that is filled in, then compare them with the "
        "readings",
    )
    args = parser.parse_args(argv)
    try:
        if args.command == "score":
            _score(labels)
        else:
            print(_export(labels, args.count, valid_quarter(args.quarter)))
    except Failure as error:
        print(f"signals-label: {error}", file=sys.stderr)
        return 2 if error.setup else 1
    return 0


# Export


@dataclass(frozen=True)
class _Texts:
    """What a person reads to judge one call."""

    key: CallKey
    # Names these words, whatever the file around them looks like.
    hash: str
    content: str
    has_call: bool

    @property
    def call(self) -> str:
        return " ".join(self.key)

    def path(self, labels: Path) -> Path:
        return _texts_path(labels, self.key, self.hash)

    def are_those_of(self, call: BlindCall, labels: Path) -> bool:
        return Path(call.read).name == self.path(labels).name


def _texts_path(labels: Path, key: CallKey, texts_hash: str) -> Path:
    # With the hash, so that a sheet says which version of the texts it is about.
    return labels.parent / CALLS_FOLDER / f"{'-'.join(key)}-{texts_hash}.txt"


def _export(labels: Path, count: int, quarter: FiscalQuarter | None) -> str:
    """Write the sheet, or add calls to it, and each open call's texts. Returns what to print."""
    if count < 1:
        raise Failure("--count must be at least 1", setup=True)
    sheet = _read(labels) if labels.exists() else None
    calls = [] if sheet is None else _parsed(parse_blind_sheet, sheet, labels)
    on_sheet = {call.key: call for call in calls}
    now = datetime.now(UTC)

    waiting: dict[CallKey, str] = {}

    def query(conn: psycopg.Connection) -> tuple[_Sample, list[_Texts], list[_Texts]]:
        locked = store.locked_answers(conn)
        exports = [call.exported for call in calls] + [a.exported_at for a in locked.values()]
        done = on_sheet.keys() | locked.keys()
        sample = _sample(conn, count, quarter, done, max(exports, default=None))
        still_open = []
        for key, entry in on_sheet.items():
            if key in locked:
                continue
            texts = _texts(conn, key)
            if reason := _why_it_waits(conn, texts, entry, labels):
                waiting[key] = reason
            else:
                still_open.append(texts)
        return sample, still_open, [_texts(conn, _key(reading)) for reading in sample.added]

    sample, still_open, added = _from_database(query, "list the readings")
    text = HOW_TO_FILL if sheet is None else sheet
    changed = [t for t in still_open if not t.are_those_of(on_sheet[t.key], labels)]
    for texts in changed:
        text = text.replace(on_sheet[texts.key].read, str(texts.path(labels)))
    text = with_entries(text, [blind_entry(t.call, t.path(labels), now) for t in added])
    if added or changed:
        # Before the person's file is replaced: it must still be one that can be read.
        _parsed(parse_blind_sheet, text, labels)
    if sample.shuts_out_others:
        # Said before anything is written, so that it can still be stopped or undone.
        print(
            f"This first export takes only calls of {quarter}. Every other reading made until now "
            f"is shut out of later exports for good. To undo that, delete {labels} before you "
            "run `score`",
            flush=True,
        )
    _write({texts.path(labels): texts.content for texts in [*still_open, *added]})
    if added or changed:
        _write({labels: text})
    else:
        raise Failure("; ".join([sample.note, *([_waiting(waiting)] if waiting else [])]))
    lines = []
    if added:
        lines.append(
            f"Added {_calls(len(added))} to {labels}. Fill it in, then run "
            "`uv run signals-label score`"
        )
    if sample.note:
        lines.append(sample.note)
    if changed:
        lines.append(
            f"The texts of {_names(t.key for t in changed)} have changed since they were "
            "exported. Read the new files and check your answers"
        )
    if waiting:
        lines.append(_waiting(waiting))
    return "\n".join(lines)


@dataclass(frozen=True)
class _Sample:
    added: list[CallReading]
    # How they were chosen, or why there are none. Never says anything about flags.
    note: str
    # A first export of one quarter: the others' readings are older than the last export from then.
    shuts_out_others: bool = False


def _sample(
    conn: psycopg.Connection,
    count: int,
    quarter: FiscalQuarter | None,
    done: Collection[CallKey],
    last_export: datetime | None,
) -> _Sample:
    """The readings to add, among those that count."""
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
        # The validation leaves out a call read without one of its texts, and the call is read
        # again when that text arrives.
        complete = reading.had_previous_call and reading.had_release
        if not chosen.counts or not (complete or quarter is not None):
            some_do_not_count = True
        elif last_export is None or (chosen.read_at > last_export and key not in done):
            readings.append(reading)
    if last_export is not None:
        return _later_sample(readings, count, quarter, done, last_export)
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
    added = choose_first(readings, count)
    if len(added) >= count:
        return _Sample(added, "", quarter is not None)
    return _Sample(
        added,
        f"That is fewer than {count}: every reading there is. Run this again when there are more.",
        quarter is not None,
    )


def _later_sample(
    readings: Sequence[CallReading],
    count: int,
    quarter: FiscalQuarter | None,
    done: Collection[CallKey],
    last_export: datetime,
) -> _Sample:
    """`readings` are those made since the last export."""
    since = f"since the last export ({last_export.astimezone(UTC):%Y-%m-%d %H:%M} UTC)"
    if not readings:
        return _Sample([], f"nothing to add: no reading that can be used was made {since}")
    room = count - sum(quarter in (None, key[1]) for key in done)
    if room < 1:
        return _Sample([], f"nothing to add: {count} calls are done or on the sheet; raise --count")
    added = choose_later(readings, room)
    how = "all of them" if len(added) == len(readings) else "drawn at random"
    return _Sample(added, f"Only readings made {since} were looked at: {how}.")


def choose_first(readings: Sequence[CallReading], count: int) -> list[CallReading]:
    """Every flagged reading, and others at random up to `count`; in random order, the same each
    time. At least as many others as flagged ones, as far as there are any: a person who is given
    only flagged calls knows the model's answer."""
    pick = random.Random(SEED)
    readings = sorted(readings, key=_key)
    flagged = [r for r in readings if is_flagged(r)]
    others = [r for r in readings if not is_flagged(r)]
    wanted = max(count - len(flagged), len(flagged))
    chosen = flagged + pick.sample(others, min(wanted, len(others)))
    pick.shuffle(chosen)
    return chosen


def choose_later(readings: Sequence[CallReading], count: int) -> list[CallReading]:
    """Up to `count` at random, whatever they say. The first export took every flagged reading, so
    a later one that sought them again, or drew from what was left, would give them away."""
    readings = sorted(readings, key=_key)
    return random.Random(SEED).sample(readings, min(count, len(readings)))


def _key(reading: CallReading) -> CallKey:
    return reading.ticker, reading.fiscal_quarter


def _calls(number: int) -> str:
    return f"{number} {'call' if number == 1 else 'calls'}"


def _names(keys: Iterable[CallKey]) -> str:
    return ", ".join(" ".join(key) for key in keys)


def _texts(conn: psycopg.Connection, key: CallKey) -> _Texts:
    """The call, the release and the call before, as they are stored now."""
    ticker, quarter = key
    before = previous_quarter(quarter)
    call = find_transcript(conn, ticker, quarter)
    release = find_release(conn, ticker, quarter)
    previous = find_transcript(conn, ticker, before)
    parts = [
        ("THE CALL", f"{ticker} {quarter}", call and call.text),
        ("THE EARNINGS RELEASE", f"{ticker} {quarter}", release and release.release_text),
        ("THE CALL BEFORE", f"{ticker} {before}", previous and previous.text),
    ]
    words = "\0".join(text or "" for _, _, text in parts)
    content = ["Three texts. To jump to one, search for PART 1, PART 2 or PART 3."]
    for number, (title, of, text) in enumerate(parts, start=1):
        content += [
            f"{'=' * 20} PART {number}: {title}, {of} {'=' * 20}",
            text or "None is stored.",
        ]
    if not release and not previous:
        content.append("With neither of the last two, nothing is new: answer no after new.")
    return _Texts(
        key, hashlib.sha256(words.encode()).hexdigest()[:12], "\n\n".join(content), call is not None
    )


def _why_it_waits(
    conn: psycopg.Connection, texts: _Texts, entry: BlindCall, labels: Path
) -> str | None:
    """Why the call must not be exported anew or locked now, None when it may. Answers are locked
    for good, so they wait for the right transcript when one the person was given is held since."""
    ticker, quarter = texts.key
    held = store.held_transcripts(conn, [ticker])
    if not texts.has_call:
        reason = held.get(texts.key)
        return "no transcript of it is stored" if reason is None else in_words(reason)
    reason = held.get((ticker, previous_quarter(quarter)))
    if reason is not None and not texts.are_those_of(entry, labels):
        return f"of the call before, {in_words(reason)}"
    return None


def _waiting(calls: Mapping[CallKey, str]) -> str:
    each = "; ".join(f"{_names([key])} ({reason})" for key, reason in calls.items())
    return f"Waiting for the right transcript, with your answers kept and not locked: {each}"


# Score


def _score(labels: Path) -> None:
    """Lock the finished answers, print how far they agree with the readings, write the quotes to
    judge, and store the counts for the page. Raises Failure."""
    calls = _parsed(parse_blind_sheet, _read(labels), labels)
    quotes_path = labels.parent / QUOTES_NAME
    quotes_text = _read(quotes_path) if quotes_path.exists() else HOW_TO_JUDGE_QUOTES
    quotes = _parsed(parse_quotes_sheet, quotes_text, quotes_path) if quotes_path.exists() else []

    def lock(conn: psycopg.Connection) -> tuple[list[LockedAnswers], dict[CallKey, str]]:
        store.apply_schema(conn)
        return _lock(conn, calls, labels)

    newly, waiting = _from_database(lock, "lock the answers")
    if newly:
        print(
            f"Locked your answers about {_calls(len(newly))} at "
            f"{newly[0].locked_at:%Y-%m-%d %H:%M} UTC. They cannot be changed any more."
        )
    locked, checked = _from_database(_checked, "compare the answers")
    if waiting:
        print(_waiting(waiting))
    _print_unfinished(calls, locked.keys() | waiting.keys())
    if not locked:
        return
    fingerprint = hashlib.sha256("".join(a.digest for a in locked.values()).encode()).hexdigest()
    print(f"Fingerprint of all locked answers, about {_calls(len(locked))}: {fingerprint}")
    if left_out := [key for key in locked if key not in checked]:
        print(f"Left out, since no reading of the texts you read counts now: {_names(left_out)}")
    if not checked:
        return
    check = hand_check(list(checked.values()), max(locked[key].locked_at for key in checked))
    print("\n" + agreement_report(list(checked.values()), check) + "\n")
    _judge_quotes(quotes_path, quotes_text, quotes, checked, locked, labels)

    def keep(conn: psycopg.Connection) -> None:
        store.save_hand_check(conn, VALIDATED_MODEL, instructions_hash(), check)

    sys.stdout.flush()
    _from_database(keep, "store the score for the page")


def _lock(
    conn: psycopg.Connection, calls: Sequence[BlindCall], labels: Path
) -> tuple[list[LockedAnswers], dict[CallKey, str]]:
    """Lock every finished call that is not locked yet, or none, but for those that wait for a
    transcript: these are returned with the reason. Raises Failure when an answer was
    changed after it was locked, or a text after it was read."""
    before = store.locked_answers(conn)
    if changed := [
        call.key for call in calls if call.key in before and call.final != before[call.key].answers
    ]:
        raise Failure(
            f"the answers about {_names(changed)} were changed after they were locked; delete "
            f"those entries from {labels}: the locked answers still count",
            setup=True,
        )
    now = datetime.now(UTC)
    finished, other_texts, waiting = [], [], {}
    for call in calls:
        if call.key in before or (answers := call.final) is None:
            continue
        texts = _texts(conn, call.key)
        if reason := _why_it_waits(conn, texts, call, labels):
            waiting[call.key] = reason
            continue
        if not texts.are_those_of(call, labels):
            other_texts.append(call.key)
        ticker, quarter = call.key
        finished.append(
            LockedAnswers(
                ticker=ticker,
                fiscal_quarter=quarter,
                texts_hash=texts.hash,
                answers=answers,
                exported_at=call.exported,
                locked_at=now,
            )
        )
    if other_texts:
        raise Failure(
            f"the texts of {_names(other_texts)} have changed since they were exported; run "
            "`uv run signals-label export`, then check your answers against the new files",
            setup=True,
        )
    store.lock_answers(conn, finished)
    return finished, waiting


def _checked(
    conn: psycopg.Connection,
) -> tuple[dict[CallKey, LockedAnswers], dict[CallKey, CheckedCall]]:
    """The locked answers, and those of them that have a reading of the same texts beside them."""
    locked = store.locked_answers(conn)
    chosen = chosen_call_readings(conn)
    checked = {}
    for key, answers in locked.items():
        reading = chosen[key].reading if key in chosen and chosen[key].counts else None
        if reading is not None and _texts(conn, key).hash == answers.texts_hash:
            checked[key] = CheckedCall(answers.answers, reading)
    return locked, checked


def _print_unfinished(calls: Sequence[BlindCall], finished: Collection[CallKey]) -> None:
    unfinished = [call for call in calls if call.key not in finished]
    if unfinished:
        print(f"Not finished: {len(unfinished)} of the {_calls(len(calls))} on the sheet")
    if begun := [call.key for call in unfinished if call.begun]:
        print(f"Begun, but with an answer missing: {_names(begun)}")


def _judge_quotes(
    path: Path,
    text: str,
    quotes: Sequence[JudgedCall],
    checked: Mapping[CallKey, CheckedCall],
    locked: Mapping[CallKey, LockedAnswers],
    labels: Path,
) -> None:
    """Print how many of the judged quotes are right, and add the signals of newly locked calls to
    the quotes sheet."""
    current = [
        call for call in quotes if call.key in checked and call.is_about(checked[call.key].reading)
    ]
    signals = [signal for call in current for signal in call.signals]
    for kind in SignalKind:
        answers = [s.right for s in signals if s.kind is kind and s.right is not None]
        if answers:
            print(f"Quotes of {kind} that are right: {sum(answers)} of {len(answers)}")
    if open_quotes := sum(signal.right is None for signal in signals):
        print(f"Quotes not judged yet: {open_quotes}, in {path}")
    if outdated := [call.key for call in quotes if call not in current]:
        print(
            f"The model's signals in {_names(outdated)} are no longer those in {path}: delete "
            "those entries and run this again"
        )
    there = {call.key for call in quotes}
    entries = [
        quotes_entry(" ".join(key), _texts_path(labels, key, locked[key].texts_hash), call.reading)
        for key, call in checked.items()
        if key not in there and call.reading.signals
    ]
    if entries:
        _write({path: with_entries(text, entries)})
        print(
            f"Step 2: the model's signals in {_calls(len(entries))} are now in {path}. Say there "
            "whether each quote is right, then run this again"
        )


# Files and database


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as error:
        raise Failure(f"cannot read {path} ({error.strerror})", setup=True) from error
    except UnicodeDecodeError as error:
        raise Failure(f"{path} is not UTF-8 text", setup=True) from error


def _parsed[Entry](parse: Callable[[str, Path], list[Entry]], text: str, path: Path) -> list[Entry]:
    try:
        return parse(text, path)
    except ValueError as error:
        raise Failure(str(error), setup=True) from error


def _write(files: Mapping[Path, str]) -> None:
    for path, text in files.items():
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # In one step, so that a full disk cannot cost a sheet its answers.
            new = path.with_name(f"{path.name}.new")
            new.write_text(text, encoding="utf-8")
            new.replace(path)
        except OSError as error:
            raise Failure(f"cannot write {path} ({error.strerror})", setup=True) from error


def _from_database[T](query: Callable[[psycopg.Connection], T], doing: str) -> T:
    """What `query` gives, committed, once every transcript is checked. Raises Failure when it
    cannot."""

    def checked(conn: psycopg.Connection) -> T:
        require_verdicts(conn)
        return query(conn)

    return from_database(checked, doing)
