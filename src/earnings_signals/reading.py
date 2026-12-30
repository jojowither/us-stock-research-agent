"""`signals-read`: Gemini reads each stored Earnings Call, and its Call Reading is stored once
every quote has been found in the text it is said to come from (ADR 0008). `signals-update` has
the Earnings Releases of those calls read as well, each into a Release Reading, and the newest one
of each Company expected to announce soon, and the one a quarter before each call that the
validation can measure."""

import argparse
import asyncio
import random
import sys
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, ClassVar

import psycopg
import yaml
from google.auth.exceptions import GoogleAuthError, TransportError
from langfuse import propagate_attributes
from opentelemetry.sdk.trace.export import SpanExporter
from pydantic import TypeAdapter, ValidationError
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability, Instrumentation
from pydantic_ai.exceptions import (
    ModelHTTPError,
    UnexpectedModelBehavior,
)
from pydantic_ai.models import Model
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.instrumented import InstrumentationSettings
from pydantic_ai.usage import RunUsage

from earnings_signals import store
from earnings_signals.call_ingestion import reading_deadline
from earnings_signals.call_state import CallState, state_by_previous
from earnings_signals.calls import FiscalQuarter, StoredCall, eastern_date, previous_quarter
from earnings_signals.estimates import EXPECTED_DAYS_AHEAD, estimate_next
from earnings_signals.evidence import (
    CallTexts,
    evidence_problems,
    outlook_in_release,
    with_checked_reader_fields,
    without_added_marks,
)
from earnings_signals.groups import Group, companies, counts_from, group_of
from earnings_signals.reading_log import READ_AGAIN
from earnings_signals.readings import (
    ReadSignals,
    can_be_validated,
    chosen_call_readings,
    chosen_release_readings,
    find_announcements,
    find_release,
    find_transcript,
    instructions_hash,
    reading_instructions,
    require_tables,
    require_verdicts,
    stored_calls,
    valid_quarter,
)
from earnings_signals.release_instructions import release_instructions, release_instructions_hash
from earnings_signals.release_reader import ReleaseToRead, read_release
from earnings_signals.release_reading import FigureName, ReleaseReading
from earnings_signals.settings import ReadingSettings
from earnings_signals.signals import (
    VALIDATED_FROM,
    CallReading,
    Evidence,
    Guidance,
    SignalKind,
    Source,
)
from stock_agent import answering, db
from stock_agent.error_text import first_line
from stock_agent.facts import Ticker
from stock_agent.passing import Failure, model_failure_passes
from stock_agent.revision import git_commit
from stock_agent.settings import LangfuseSettings, Settings, explain
from stock_agent.tracing import Tracing

COMMAND = "signals-read"
TRACE_NAME = "signals-read"
RELEASE_TRACE_NAME = "signals-read-release"
DEFAULT_CONCURRENCY = 3
# Each correction sends every text again: three requests for a call at most, or twelve when
# the provider also fails as often as REQUEST_RETRIES allows, since each retry starts over.
OUTPUT_RETRIES = 2
# A rate limit is counted per minute, so the waits together last longer than one.
REQUEST_RETRIES = 3
FIRST_WAIT_SECONDS = 10
# Requests the provider refuses in a row that point to a problem of every call.
MAX_FAILURES_IN_A_ROW = 3
# The readings of --output quote transcripts, and git ignores this folder.
LOCAL_FOLDER = Path("local")


@dataclass(frozen=True)
class Price:
    """What a model costs, in US dollars per million tokens; thinking counts as output."""

    input: float
    output: float


# Google's published prices, seen on 2026-12-24, each from its first day on, latest first. Only
# for the estimates this command prints; the bill is Google's.
PRICES = {
    "gemini-3.8-flash": [
        (date(2027, 1, 1), Price(input=1.50, output=7.50)),
        (date.min, Price(input=0.75, output=3.75)),
    ],
}
CHARACTERS_PER_TOKEN = 4
# Thinking included, for the estimate before a run: the average of five real calls read by
# Gemini 3.8 Flash on 2026-12-24, which had 33,000 input tokens each.
OUTPUT_TOKENS_PER_CALL = 3_600
# The same for a Release Reading: the average of ten real releases read on 2026-12-25, which had
# 11,000 input tokens each.
OUTPUT_TOKENS_PER_RELEASE = 350
# A release that fails this often is left alone until it, the model or the instructions change.
MAX_RELEASE_TRIES = 2
# One in this many readings of a run is kept for the releases of Companies expected soon. Without
# it a backlog of calls would take the whole limit, day after day, until the Companies have
# announced.
EXPECTED_SHARE = 3

TICKER = TypeAdapter(Ticker)
NEVER_ANNOUNCED = datetime.min.replace(tzinfo=UTC)


class TracedReadingSettings(ReadingSettings, Settings):
    """What `signals-read` needs, with the Langfuse keys `stock-agent` traces with."""


@dataclass
class CallToRead:
    """What the model is given, and its valid answer that was sent back only to ask whether the
    cut in it is really new, with what the release says of it."""

    texts: CallTexts
    questioned: ReadSignals | None = None
    in_release: Sequence[str] = ()

    def settled(self, questioned: ReadSignals, later: ReadSignals) -> ReadSignals:
        """The answer that was asked about, changed only in whether its cut is new."""
        for signal in later.signals:
            if signal.kind is SignalKind.GUIDANCE_CUT:
                return questioned if signal.new_in_call else self._with_known_cut(questioned)
        raise ModelRetry(
            f"{SignalKind.GUIDANCE_CUT}: the question was only whether it is new in the call; "
            "report it again."
        )

    def _with_known_cut(self, questioned: ReadSignals) -> ReadSignals:
        said_already = [Evidence(source=Source.RELEASE, quote=quote) for quote in self.in_release]
        signals = [
            signal.model_copy(
                update={
                    "new_in_call": False,
                    "evidence": [*signal.evidence, *said_already],
                    "earlier_outlook": None,
                }
            )
            if signal.kind is SignalKind.GUIDANCE_CUT
            else signal
            for signal in questioned.signals
        ]
        return questioned.model_copy(update={"signals": signals})


# No model or instructions here, as in `stock_agent.agent`: the command passes both.
reader = Agent(
    None,
    name="call-reader",
    deps_type=CallToRead,
    output_type=ReadSignals,
    retries={"output": OUTPUT_RETRIES},
)


@reader.output_validator
def evidence_must_come_from_the_texts(
    ctx: RunContext[CallToRead], output: ReadSignals
) -> ReadSignals:
    call = ctx.deps
    if call.questioned is not None:
        return call.settled(call.questioned, output)
    signals = without_added_marks(output.signals)
    if problems := evidence_problems(signals, call.texts):
        raise ModelRetry("\n".join(problems))
    output = output.model_copy(update={"signals": signals})
    if in_release := outlook_in_release(signals, call.texts):
        call.questioned, call.in_release = output, in_release
        raise ModelRetry(
            f"{SignalKind.GUIDANCE_CUT}: new_in_call is true, but the release gives the same "
            f"range: {' and '.join(map(repr, in_release))}. If that is the lowered outlook, "
            "answer the same with new_in_call false, even when the release does not call it "
            "lowered. If it is another measure or period, give the same answer again."
        )
    return output


async def read_call(
    texts: CallTexts,
    model: Model,
    model_name: str,
    usage: RunUsage,
    capabilities: Sequence[AbstractCapability[Any]] = (),
) -> tuple[CallReading, int]:
    """The model's Call Reading of one call, and how many values of `lowered` and
    `earlier_outlook` were dropped from it. `usage` counts what it cost, also when it fails;
    raises one of `answering.MODEL_FAILURES` when the model gives no reading."""
    call = CallToRead(texts)
    try:
        result = await reader.run(
            texts.prompt(),
            deps=call,
            model=model,
            instructions=reading_instructions(),
            usage=usage,
            capabilities=list(capabilities),
        )
        output = result.output
    except UnexpectedModelBehavior:
        if call.questioned is None:
            raise
        # Nothing usable followed the question.
        output = call.questioned
    signals, refused = with_checked_reader_fields(output.signals, texts)
    if not texts.can_tell_what_is_new:
        # Nothing to compare with, so no signal may count as new; had_* says why.
        signals = [signal.model_copy(update={"new_in_call": False}) for signal in signals]
    reading = CallReading(
        ticker=texts.ticker,
        fiscal_quarter=texts.fiscal_quarter,
        release_guidance=Guidance.NONE if texts.release is None else output.release_guidance,
        signals=signals,
        model=model_name,
        instructions_hash=instructions_hash(),
        had_previous_call=texts.previous_call is not None,
        had_release=texts.release is not None,
        release_accession=texts.release_accession,
    )
    return reading, output.malformed + refused


class ReadingTracing(Tracing):
    """One Langfuse trace per call or release read, without a word of what was read: transcripts are
    licensed for personal use, and Langfuse Cloud is a third party (ADR 0008)."""

    def __init__(self, settings: LangfuseSettings, span_exporter: SpanExporter | None = None):
        super().__init__(settings, span_exporter)
        self.capability = Instrumentation(
            settings=InstrumentationSettings(tracer_provider=self._provider, include_content=False)
        )

    @asynccontextmanager
    async def trace_reading(
        self, name: str, texts: CallTexts | ReleaseToRead, made_under: str
    ) -> AsyncIterator[None]:
        metadata = {
            "git_commit": git_commit(),
            "ticker": texts.ticker,
            "fiscal_quarter": texts.fiscal_quarter,
            "instructions_hash": made_under,
        }
        failure: BaseException | None = None
        with (
            self._langfuse.start_as_current_observation(name=name) as root,
            propagate_attributes(trace_name=name, metadata=metadata),
        ):
            try:
                yield
            except BaseException as error:
                # Raised again only once the span has ended: a span records the message and
                # stack of an error that leaves it, and those can quote the transcript.
                failure = error
                root.update(level="ERROR", status_message=type(error).__name__)
        if failure is not None:
            raise failure


type Sleep = Callable[[float], Awaitable[None]]
type Clock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Run[Texts: (CallTexts, ReleaseToRead), Reading](ABC):
    """Has texts read a few at a time and keeps each reading as it arrives. Calls and releases
    each have a run of their own, so that a failure of one never costs the other a reading."""

    conn: psycopg.Connection
    model: Model
    model_name: str
    tracing: ReadingTracing | None
    sleep: Sleep
    clock: Clock
    # Named in front of each failure.
    command: str
    usage: RunUsage = field(default_factory=RunUsage)
    read: int = 0
    failed: int = 0
    failed_in_a_row: int = 0
    # Set by the first problem that would meet every other call too.
    stopped: bool = False

    # "call" or "release", for the lines printed.
    noun: ClassVar[str]
    trace_name: ClassVar[str]

    @abstractmethod
    async def ask(
        self, texts: Texts, usage: RunUsage, capabilities: Sequence[AbstractCapability[Any]]
    ) -> tuple[Reading, str]:
        """The reading, and what to print about it. `usage` counts what it cost."""

    @abstractmethod
    def keep(self, texts: Texts, reading: Reading) -> None: ...

    @abstractmethod
    def made_under(self) -> str:
        """The hash of the instructions."""

    @property
    def keeper(self) -> object:
        return "the database"

    def on_unexpected(self, texts: Texts, problem: str) -> None:
        """After an error nobody planned for."""
        self._stop(problem)

    def note_failure(self, texts: Texts) -> None:  # noqa: B027 - only releases are counted
        """Called when the model's answer was paid for and gave no reading."""

    async def read_all(self, calls: Sequence[Texts], concurrency: int) -> None:
        waiting = iter(calls)

        async def work() -> None:
            while not self.stopped and (texts := next(waiting, None)) is not None:
                await self._read_one(texts)

        async with asyncio.TaskGroup() as group:
            for _ in range(concurrency):
                group.create_task(work())

    async def _read_one(self, texts: Texts) -> None:
        try:
            reading, found = await self._reading_with_retries(texts)
        except answering.MODEL_FAILURES as error:
            problem = f"{texts.name}: {first_line(answering.describe_model_failure(error))}"
            if _concerns_one_call(error):
                answered = isinstance(error, UnexpectedModelBehavior)
                self._fail(problem, answered=answered)
                if answered:
                    self.note_failure(texts)
            else:
                self._stop(problem)
            return
        except Exception as error:
            # A bug rather than a failure to expect; its kind is what a report of it needs.
            self.on_unexpected(
                texts, f"{texts.name}: unexpected {type(error).__name__} ({first_line(error)})."
            )
            return
        try:
            self.keep(texts, reading)
        except (psycopg.Error, OSError) as error:
            # Going on would pay for readings that cannot be kept.
            self._stop(f"{texts.name}: {self.keeper} refused its reading ({first_line(error)}).")
            return
        self.read += 1
        self.failed_in_a_row = 0
        print(f"{texts.name}: {found}", flush=True)

    async def _reading_with_retries(self, texts: Texts) -> tuple[Reading, str]:
        for retry in range(REQUEST_RETRIES):
            try:
                return await self._reading(texts)
            except answering.MODEL_FAILURES as error:
                if self.stopped or not _may_pass(error):
                    raise
            # Jitter, so calls refused together do not come back together.
            await self.sleep(FIRST_WAIT_SECONDS * 2**retry * random.uniform(1, 1.5))
        return await self._reading(texts)

    async def _reading(self, texts: Texts) -> tuple[Reading, str]:
        # Counted per attempt: a failed one was paid for as well.
        usage = RunUsage()
        try:
            if self.tracing is None:
                return await self.ask(texts, usage, [])
            async with self.tracing.trace_reading(self.trace_name, texts, self.made_under()):
                return await self.ask(texts, usage, [self.tracing.capability])
        finally:
            self.usage.incr(usage)

    def _fail(self, problem: str, *, answered: bool) -> None:
        """Give up on one call, and on the run when the provider refused the ones before it as
        well. A call the model answered, only not well enough, shows that the provider works."""
        self.failed += 1
        self.failed_in_a_row = 0 if answered else self.failed_in_a_row + 1
        if self.stopped:
            return
        _complain(self.command, problem)
        if self.failed_in_a_row == MAX_FAILURES_IN_A_ROW:
            self._halt(f"{MAX_FAILURES_IN_A_ROW} {self.noun}s in a row were refused.")

    def _stop(self, problem: str) -> None:
        self.failed += 1
        self._halt(problem)

    def _halt(self, reason: str) -> None:
        # Calls already with the model finish; only the first reason is worth a line.
        if not self.stopped:
            _complain(self.command, f"{reason} The run stopped; the readings made so far are kept.")
        self.stopped = True


@dataclass
class CallRun(Run[CallTexts, CallReading]):
    # Where the readings go instead of the database, when set.
    output: Path | None = None
    written: list[CallReading] = field(default_factory=list)

    noun = "call"
    trace_name = TRACE_NAME

    @property
    def keeper(self) -> object:
        return self.output or super().keeper

    def made_under(self) -> str:
        return instructions_hash()

    async def ask(
        self, texts: CallTexts, usage: RunUsage, capabilities: Sequence[AbstractCapability[Any]]
    ) -> tuple[CallReading, str]:
        reading, dropped = await read_call(texts, self.model, self.model_name, usage, capabilities)
        found = [f"{s.kind}{' (new)' if s.new_in_call else ''}" for s in reading.signals]
        # Tells a model that fills these in wrongly from a Company that gave no Earlier Outlook.
        note = f"; dropped {dropped} unusable lowered or earlier_outlook" if dropped else ""
        return reading, f"{', '.join(found) or 'no signals'}{note}"

    def keep(self, texts: CallTexts, reading: CallReading) -> None:
        if self.output is None:
            store.save_reading(self.conn, texts.cik, reading, self.clock())
            return
        # Sorted, so the files of two models can be compared side by side.
        self.written.append(reading)
        self.written.sort(key=lambda r: (r.ticker, r.fiscal_quarter))
        raw = [written.model_dump(mode="json") for written in self.written]
        self.output.write_text(
            yaml.safe_dump(raw, allow_unicode=True, sort_keys=False, width=100), encoding="utf-8"
        )


@dataclass
class ReleaseRun(Run[ReleaseToRead, ReleaseReading]):
    noun = "release"
    trace_name = RELEASE_TRACE_NAME

    def made_under(self) -> str:
        return release_instructions_hash()

    async def ask(
        self, texts: ReleaseToRead, usage: RunUsage, capabilities: Sequence[AbstractCapability[Any]]
    ) -> tuple[ReleaseReading, str]:
        reading = await read_release(
            texts, self.model, self.model_name, usage, capabilities, self.clock
        )
        found = [name.value for name in FigureName if reading.figure(name) is not None]
        outlook = {True: "an outlook", False: "no outlook", None: "outlook not known"}
        refused = f"; refused {', '.join(reading.refused)}" if reading.refused else ""
        return reading, ", ".join([outlook[reading.gives_outlook], *found]) + refused

    def keep(self, texts: ReleaseToRead, reading: ReleaseReading) -> None:
        store.save_release_reading(self.conn, texts.cik, reading)

    def on_unexpected(self, texts: ReleaseToRead, problem: str) -> None:
        # Releases are laid out in every way there is: one the checks cannot take is no reason to
        # leave the others unread.
        self._fail(problem, answered=True)
        self.note_failure(texts)

    def note_failure(self, texts: ReleaseToRead) -> None:
        release = texts.announcement
        try:
            store.add_release_failure(
                self.conn,
                texts.cik,
                release.fiscal_quarter,
                release.accession_number,
                self.model_name,
                self.made_under(),
            )
        except psycopg.Error as error:
            # Going on could pay for the same failures again on every run.
            self._halt(f"{texts.name}: the database refused its failure ({first_line(error)}).")


def _may_pass(error: answering.ModelFailure) -> bool:
    """Whether the same request may succeed a little later."""
    # Of the credentials' failures, only one to reach Google at all.
    return model_failure_passes(error) or isinstance(error, TransportError)


def _concerns_one_call(error: answering.ModelFailure) -> bool:
    """Whether another call may still be read: not after an outage, or a refusal of the
    credentials or the model's name."""
    if isinstance(error, GoogleAuthError):
        return False
    if isinstance(error, ModelHTTPError):
        return not _may_pass(error) and error.status_code not in (401, 403, 404)
    return not _may_pass(error)


def main(
    argv: list[str] | None = None,
    *,
    span_exporter: SpanExporter | None = None,
    sleep: Sleep = asyncio.sleep,
    today: date | None = None,
) -> int:
    """Read the stored calls. Tests replace what `read_stored_calls` lets them replace."""
    args = _parser().parse_args(argv)
    try:
        tickers = [_valid_ticker(ticker) for ticker in args.tickers]
        quarter = valid_quarter(args.quarter)
        for name in ("limit", "concurrency"):
            if (value := getattr(args, name)) is not None and value < 1:
                raise ValueError(f"--{name} must be at least 1")
        if args.output is not None and not _is_local(args.output):
            raise ValueError(f"--output must name a file in {LOCAL_FOLDER}/, which git ignores")
        settings = TracedReadingSettings()
    except ValidationError as error:
        for problem in error.errors():
            _complain(COMMAND, explain(problem))
        return 2
    except (ValueError, Failure) as error:
        _complain(COMMAND, str(error))
        return 2
    return read_stored_calls(
        settings,
        tickers=tickers,
        quarter=quarter,
        limit=args.limit,
        redo=args.redo,
        dry_run=args.dry_run,
        output=args.output,
        concurrency=args.concurrency,
        span_exporter=span_exporter,
        sleep=sleep,
        today=today,
    )


def read_stored_calls(
    settings: TracedReadingSettings,
    *,
    tickers: Sequence[str] = (),
    quarter: FiscalQuarter | None = None,
    limit: int | None = None,
    redo: bool = False,
    dry_run: bool = False,
    output: Path | None = None,
    concurrency: int = DEFAULT_CONCURRENCY,
    estimate_first: bool = False,
    with_releases: bool = False,
    command: str = COMMAND,
    span_exporter: SpanExporter | None = None,
    sleep: Sleep = asyncio.sleep,
    clock: Clock = _utc_now,
    today: date | None = None,
) -> int:
    """Read the stored calls that are ready, as the options of `signals-read` say, and print what
    was done, failures under `command`'s name. `estimate_first` prints the estimated cost before
    the first request. `with_releases` also reads the Earnings Releases of these calls, then the
    newest one of each Company expected soon and the one a quarter before it, then those of the
    calls read before, wherever a Release Reading is missing or outdated. `limit` counts a call and
    its release as one; see `_plan` for who gets how much of it. Returns the exit code.

    Tests replace Langfuse: `span_exporter` receives the traces, and is used only when keys are
    set; `sleep`, which waits before a retry; `clock`; and `today`, whose prices the estimates
    use."""
    today = today or clock().date()
    # The options the lines below name are this command's, whatever command prints them.
    option = "" if command == COMMAND else f"`{COMMAND}` "
    try:
        conn = db.connect(settings.database_url)
    except db.DatabaseUnreachable as error:
        _complain(command, str(error))
        return 2
    with conn:
        # Each reading is then committed as it is saved, and no transaction stays open while
        # the model reads.
        conn.autocommit = True
        try:
            require_tables(conn)
            if dry_run:
                require_verdicts(conn)
            else:
                # Judges the transcripts too, and fails before a reading is paid for that could not
                # be stored.
                store.apply_schema(conn)
            known = stored_calls(conn, quarter)
            missing = _without_transcript(known, tickers, quarter)
            stored = [
                call
                for call in known
                if call.has_transcript and (not tickers or call.ticker in tickers)
            ]
            waiting: set[_Key] = set()
            left_out: list[StoredCall] = []
            if quarter is None:
                stored = [call for call in stored if can_be_validated(call)]
                waiting, never_complete = incomplete_calls(conn, stored)
                left_out = [call for call in stored if _key(call) in never_complete]
                stored = [call for call in stored if _key(call) not in never_complete]
                if output is None:
                    # One read with --quarter needs no more attention.
                    left_out = [call for call in left_out if not call.has_reading]
            unread, outdated = _to_read(conn, stored, settings.signals_model)
            if output is not None:
                # Stored readings do not matter, so two models are given the same calls.
                unread, outdated = stored, []
            to_read = [*unread, *outdated] if redo else unread
            waiting &= {_key(call) for call in to_read}
            ready = _first_deadline_first(
                [call for call in to_read if _key(call) not in waiting], clock()
            )
            plan = _Plan(ready[:limit])
            releases_failed = False
            if with_releases:
                read_before = _newest_first([call for call in known if call.has_reading])
                validated = _newest_first([call for call in known if _is_validated(call)])
                try:
                    if not dry_run:
                        # Fails before a reading is paid for that could not be stored.
                        conn.execute("SELECT FROM earnings.release_reading_log LIMIT 0")
                        conn.execute("SELECT FROM earnings.release_failures LIMIT 0")
                    plan = _plan(
                        conn, ready, read_before, validated, settings.signals_model, limit, clock()
                    )
                except (Failure, psycopg.Error) as error:
                    # The calls are read all the same.
                    _complain(command, f"the releases could not be listed ({first_line(error)})")
                    releases_failed = True
            calls = [_texts(conn, call) for call in plan.calls]
            releases, given_up = plan.releases, plan.given_up
        except Failure as error:
            _complain(command, str(error))
            return 2 if error.setup else 1
        except psycopg.Error as error:
            _complain(
                command, f"the database could not list the stored calls ({first_line(error)})"
            )
            return 1

        for problem in missing:
            _complain(command, problem)
        if waiting:
            print(
                f"{_count(len(waiting), 'call')} {'waits' if len(waiting) == 1 else 'wait'} for "
                f"the previous quarter's transcript; {option}--quarter reads without it, and "
                f"{'the call is' if len(waiting) == 1 else 'the calls are'} read again when the "
                "transcript is stored"
            )
        if left_out:
            print(
                f"{_count(len(left_out), 'call')} left out, as "
                f"{'its previous call is' if len(left_out) == 1 else 'their previous calls are'} "
                f"older than those ingested; {option}--quarter reads without it"
            )
        if outdated and not redo:
            print(
                f"{_count(len(outdated), 'outdated reading')} left as is (another model, other "
                "instructions, a replaced release or an older format); "
                f"{option}--redo reads those calls again"
            )
        if given_up:
            print(
                f"{_count(len(given_up), 'release')} not read again after {MAX_RELEASE_TRIES} "
                f"failures, until the release, the model or the instructions change: "
                f"{', '.join(given_up)}"
            )
        if dry_run:
            print(_estimate(calls, settings.signals_model, today, "Would read"))
            if with_releases:
                print(_estimate_releases(plan, calls, settings.signals_model, today, "Would read"))
                _say_what_is_left(plan, limit, settings.signals_model, today)
            return 1 if missing or releases_failed else 0
        if not calls:
            print("No calls to read.")
        if with_releases:
            _say_what_is_left(plan, limit, settings.signals_model, today)
        if with_releases and not releases:
            print("No releases to read.")
        if not calls and not releases:
            return 1 if missing or releases_failed else 0

        try:
            model = GoogleModel(
                settings.signals_model, provider=answering.google_provider(settings)
            )
        except ValueError as error:
            _complain(command, str(error))
            return 2
        if output is not None:
            try:
                output.parent.mkdir(parents=True, exist_ok=True)
                # Created before anything is paid for, and never over another file.
                output.touch(exist_ok=False)
            except FileExistsError:
                _complain(command, f"{output} already exists; name a new file")
                return 2
            except OSError as error:
                _complain(command, f"cannot write {output} ({error.strerror})")
                return 2
        if (key := settings.missing_langfuse_key) is not None:
            _complain(command, f"{key} is not set, so this run is not traced")
        langfuse = settings.langfuse
        tracing = None if langfuse is None else ReadingTracing(langfuse, span_exporter)
        if estimate_first:
            # Flushed, so that it is seen before the money is spent.
            if calls:
                print(_estimate(calls, settings.signals_model, today, "Reading"), flush=True)
            if releases:
                print(
                    _estimate_releases(plan, calls, settings.signals_model, today, "Reading"),
                    flush=True,
                )
        shared = (conn, model, settings.signals_model, tracing, sleep, clock, command)
        # The calls first: they are the ones with a deadline.
        call_run = CallRun(*shared, output=output)
        asyncio.run(call_run.read_all(calls, concurrency))
        release_run = ReleaseRun(*shared)
        asyncio.run(release_run.read_all(releases, concurrency))

    if calls:
        print(_summary(call_run, len(calls), today))
    if releases:
        print(_summary(release_run, len(releases), today))
    if tracing is not None and not tracing.flush():
        _complain(command, "some traces were not sent to Langfuse; the readings are unaffected")
    return 1 if call_run.failed or release_run.failed or missing or releases_failed else 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=COMMAND,
        description="Read the stored earnings calls with Gemini and store the signals found, "
        "the newest announcement first.",
    )
    parser.add_argument(
        "tickers", nargs="*", metavar="TICKER", help="Companies to read (default: all of them)"
    )
    parser.add_argument("--limit", type=int, metavar="N", help="read at most N calls")
    parser.add_argument(
        "--quarter",
        metavar="2027Q3",
        help="read only this fiscal quarter, also calls the default leaves out: announced before "
        f"{VALIDATED_FROM}, or without a stored announcement or previous call",
    )
    parser.add_argument(
        "--redo",
        action="store_true",
        help="also read again the calls whose reading is outdated: made with another model, "
        "other instructions or a release replaced since, or stored in an older format",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print how many calls would be read and the estimated cost, and read none",
    )
    parser.add_argument(
        "--output",
        type=Path,
        metavar="FILE",
        help="write the readings to a new YAML file instead of the database, whether or not the "
        "calls were read before, to compare models; only in local/, since it quotes transcripts",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=DEFAULT_CONCURRENCY,
        metavar="N",
        help="calls read at the same time (default: %(default)s)",
    )
    return parser


def _valid_ticker(value: str) -> str:
    try:
        return TICKER.validate_python(value)
    except ValidationError:
        raise ValueError(f"{value!r} is not a ticker") from None


type _Key = tuple[str, FiscalQuarter]


def _key(call: StoredCall) -> _Key:
    return call.ticker, call.fiscal_quarter


def _without_transcript(
    known: Sequence[StoredCall], tickers: Sequence[str], quarter: FiscalQuarter | None
) -> list[str]:
    """What to run first for each named Company without a transcript to read."""
    which = f" for {quarter}" if quarter else ""
    problems = []
    for ticker in tickers:
        calls = [call for call in known if call.ticker == ticker]
        if any(call.has_transcript for call in calls):
            continue
        missing, command = (
            ("transcript", "signals-ingest-calls")
            if any(call.announced_at is not None for call in calls)
            else ("announcement", "signals-ingest-announcements")
        )
        problems.append(
            f"{ticker}: no {missing} is stored{which}; run `uv run {command} {ticker}` first"
        )
    return problems


def incomplete_calls(
    conn: psycopg.Connection, calls: Sequence[StoredCall]
) -> tuple[set[_Key], set[_Key]]:
    """The calls that wait for their previous call, and those it will never come for."""
    waiting, never_complete = set(), set()
    for ticker in {call.ticker for call in calls}:
        asked = store.transcript_checks(conn, ticker)
        announced = [a.fiscal_quarter for a in find_announcements(conn, ticker)]
        for call in calls:
            if call.ticker != ticker:
                continue
            state = state_by_previous(call.fiscal_quarter, announced, asked, group_of(ticker))
            if state is CallState.WAITS_FOR_PREVIOUS:
                waiting.add(_key(call))
            elif state is CallState.LEFT_OUT:
                never_complete.add(_key(call))
    return waiting, never_complete


def _to_read(
    conn: psycopg.Connection, stored: Sequence[StoredCall], model_name: str
) -> tuple[list[StoredCall], list[StoredCall]]:
    """The calls to read without being asked, and those only --redo reads again: of the latter no
    reading counts, as it was made by another model, under other instructions, with a release
    replaced since, or in an older format.

    To the former belong the calls read without a text that is stored since, or with a held
    transcript. That happens once: the next reading is made with every text stored that is not
    held, by the same tests as those of its standing, and counts while the right one is missing."""
    chosen = chosen_call_readings(conn, model=model_name)
    unread, outdated = [], []
    for call in stored:
        found = chosen.get(_key(call))
        if found is None or found.standing in READ_AGAIN:
            unread.append(call)
        elif not found.counts:
            outdated.append(call)
    return unread, outdated


def _is_local(path: Path) -> bool:
    return LOCAL_FOLDER.resolve() in path.resolve().parents


def _newest_first(calls: Sequence[StoredCall]) -> list[StoredCall]:
    """By announcement; the calls whose announcement is not stored come last."""
    return sorted(
        calls,
        key=lambda call: (call.announced_at or NEVER_ANNOUNCED, call.fiscal_quarter),
        reverse=True,
    )


def _first_deadline_first(calls: Sequence[StoredCall], now: datetime) -> list[StoredCall]:
    """Those that must be read before a deadline ahead, the first one first and at the same one the
    measured Companies before the Watch Group; then the others, newest first."""
    urgent = [
        (deadline, group_of(call.ticker) is Group.WATCH, place, call)
        for place, call in enumerate(_newest_first(calls))
        if (deadline := _deadline_of(call, now)) is not None
    ]
    first = [call for *_, call in sorted(urgent, key=lambda each: each[:3])]
    return first + [call for call in _newest_first(calls) if call not in first]


def _deadline_of(call: StoredCall, now: datetime) -> datetime | None:
    if call.announced_at is None:
        return None
    return reading_deadline(call.ticker, call.announced_at, now)


def _texts(conn: psycopg.Connection, call: StoredCall) -> CallTexts:
    company = db.find_company(conn, call.ticker)
    transcript = find_transcript(conn, call.ticker, call.fiscal_quarter)
    if company is None or transcript is None:
        raise RuntimeError(f"{call.ticker} {call.fiscal_quarter} was listed but is not stored")
    release = find_release(conn, call.ticker, call.fiscal_quarter)
    return CallTexts(
        cik=company.cik,
        call=transcript,
        previous_call=find_transcript(conn, call.ticker, previous_quarter(call.fiscal_quarter)),
        release=None if release is None else release.release_text,
        release_accession=None if release is None else release.accession_number,
    )


@dataclass(frozen=True)
class _Plan:
    """What one run reads."""

    calls: list[StoredCall]
    releases: list[ReleaseToRead] = field(default_factory=list)
    # How many of the releases are the newest one of a Company expected soon.
    of_expected: int = 0
    # How many are the one a quarter before that.
    of_quarter_before: int = 0
    # How many are read only as the one a quarter before a validated call.
    of_validated: int = 0
    # Those the limit leaves for a later run, and how many of them only for that reason.
    left: list[ReleaseToRead] = field(default_factory=list)
    left_of_validated: int = 0
    # The names of the releases that failed too often to be tried again.
    given_up: list[str] = field(default_factory=list)


def _plan(
    conn: psycopg.Connection,
    ready: Sequence[StoredCall],
    read_before: Sequence[StoredCall],
    validated: Sequence[StoredCall],
    model_name: str,
    limit: int | None,
    now: datetime,
) -> _Plan:
    """Which of the `ready` calls to read, and which releases: those of these calls, then the newest
    of each Company expected soon, then the one a quarter before each, whose outlook the newest is
    compared with (not for an added Company whose newest call does not count itself), then those of
    calls `read_before`, then the one a quarter before each of the `validated` calls, whose outlook
    the baseline compares its EPS with; each without a Release Reading that counts for this model.
    The calls leave up to one in EXPECTED_SHARE of the `limit` to the expected Companies, except
    calls with a deadline ahead. Raises Failure."""
    counting = {
        key for key, c in chosen_release_readings(conn, model=model_name).items() if c.counts
    }
    failures = store.release_failures(conn, model_name, release_instructions_hash())
    given_up: list[str] = []

    def unread(key: _Key) -> ReleaseToRead | None:
        ticker, quarter = key
        release = find_release(conn, ticker, quarter)
        company = db.find_company(conn, ticker)
        if release is None or company is None or key in counting:
            return None
        if failures.get((company.cik, quarter, release.accession_number), 0) >= MAX_RELEASE_TRIES:
            if (name := f"{ticker} {quarter}") not in given_up:
                given_up.append(name)
            return None
        return ReleaseToRead(company.cik, release)

    soon = _expected_soon(conn, now)
    expected = {key: release for key, _ in soon if (release := unread(key))}
    # Useless without the newest one, so not paid for when that is missing or given up.
    before = {
        key: release
        for (ticker, newest), is_compared in soon
        if is_compared
        if (ticker, newest) in expected or (ticker, newest) in counting
        if (release := unread(key := (ticker, previous_quarter(newest))))
    }
    calls = list(ready[:limit])
    if limit is not None:
        share = limit // EXPECTED_SHARE
        read_with_calls = {_key(call) for call in ready[: limit - share]}
        kept = min(share, len((expected.keys() | before.keys()) - read_with_calls))
        calls = [
            call
            for place, call in enumerate(calls)
            if place < limit - kept or _deadline_of(call, now) is not None
        ]

    releases = {key: release for call in calls if (release := unread(key := _key(call)))}
    room = None if limit is None else limit - len(calls)
    called = {_key(call) for call in calls}
    before_validated = [(call.ticker, previous_quarter(call.fiscal_quarter)) for call in validated]
    only_for_validated = set(before_validated) - {*expected, *before, *called}
    only_for_validated -= {_key(call) for call in read_before}
    left: dict[_Key, ReleaseToRead] = {}
    for key in dict.fromkeys([*expected, *before, *map(_key, read_before), *before_validated]):
        if key in called or (release := unread(key)) is None:
            continue
        if room is not None and room <= 0:
            left[key] = release
            continue
        releases[key] = release
        if room is not None:
            room -= 1
    return _Plan(
        calls,
        list(releases.values()),
        of_expected=len(releases.keys() & expected.keys()),
        of_quarter_before=len(releases.keys() & before.keys()),
        of_validated=len(releases.keys() & only_for_validated),
        left=list(left.values()),
        left_of_validated=len(left.keys() & only_for_validated),
        given_up=given_up,
    )


def _is_validated(call: StoredCall) -> bool:
    """Whether the validation can measure the call, read yet or not."""
    in_group = group_of(call.ticker) is Group.VALIDATION
    return in_group and call.has_transcript and can_be_validated(call)


def _expected_soon(conn: psycopg.Connection, now: datetime) -> list[tuple[_Key, bool]]:
    """The newest announced call of each Company of both groups that is expected to announce its
    next one soon, the first estimated day first, each with whether it is from the time from which
    the Company's calls count. Raises Failure."""
    today = eastern_date(now)
    found: list[tuple[date, _Key, bool]] = []
    for ticker in (ticker for group in Group for ticker in companies(group)):
        announcements = find_announcements(conn, ticker)
        estimate = estimate_next(announcements)
        if estimate is not None and estimate.is_within(EXPECTED_DAYS_AHEAD, today):
            newest = max(announcements, key=lambda a: a.fiscal_quarter)
            counts = eastern_date(newest.announced_at) >= counts_from(ticker)
            found.append((estimate.expected_on, (ticker, newest.fiscal_quarter), counts))
    return [(key, counts) for _, key, counts in sorted(found, key=lambda each: each[0])]


def _estimate(calls: Sequence[CallTexts], model_name: str, today: date, verb: str) -> str:
    input_tokens, output_tokens = _call_tokens(calls)
    return (
        f"{verb} {_count(len(calls), 'call')}, "
        f"{sum(call.previous_call is None for call in calls)} without the previous call and "
        f"{sum(call.release is None for call in calls)} without the release.\n"
        f"About {input_tokens:,} input tokens (characters / {CHARACTERS_PER_TOKEN}) and "
        f"{output_tokens:,} output tokens ({OUTPUT_TOKENS_PER_CALL:,} a call), "
        "more if quotes have to be corrected: "
        f"{_cost(model_name, input_tokens, output_tokens, today)}."
    )


def _call_tokens(calls: Sequence[CallTexts]) -> tuple[int, int]:
    characters = sum(len(reading_instructions()) + len(call.prompt()) for call in calls)
    return characters // CHARACTERS_PER_TOKEN, OUTPUT_TOKENS_PER_CALL * len(calls)


def _estimate_releases(
    plan: _Plan,
    calls: Sequence[CallTexts],
    model_name: str,
    today: date,
    verb: str,
) -> str:
    """The cost of the releases, and of the calls and releases together."""
    releases = plan.releases
    expected = (
        f", {plan.of_expected} of {'a Company' if plan.of_expected == 1 else 'Companies'} "
        "expected to announce soon"
        if plan.of_expected
        else ""
    )
    if plan.of_quarter_before:
        expected += (
            f", {plan.of_quarter_before} of the quarter before the newest of "
            f"{'such a Company' if plan.of_quarter_before == 1 else 'such Companies'}"
        )
    expected += _of_validated(plan.of_validated)
    input_tokens, output_tokens = _release_tokens(releases)
    lines = (
        f"{verb} {_count(len(releases), 'release')}{expected}.\n"
        f"About {input_tokens:,} input tokens and {output_tokens:,} output tokens "
        f"({OUTPUT_TOKENS_PER_RELEASE:,} a release): "
        f"{_cost(model_name, input_tokens, output_tokens, today)}."
    )
    if calls and releases:
        call_input, call_output = _call_tokens(calls)
        total = _cost(model_name, input_tokens + call_input, output_tokens + call_output, today)
        lines += f"\nCalls and releases together: {total}."
    return lines


def _of_validated(number: int) -> str:
    if not number:
        return ""
    return f", {number} of the quarter before a validated call"


def _release_tokens(releases: Sequence[ReleaseToRead]) -> tuple[int, int]:
    characters = sum(len(release_instructions()) + len(each.prompt()) for each in releases)
    return characters // CHARACTERS_PER_TOKEN, OUTPUT_TOKENS_PER_RELEASE * len(releases)


def _say_what_is_left(plan: _Plan, limit: int | None, model_name: str, today: date) -> None:
    """The releases beyond the limit, and what they will cost."""
    if not plan.left:
        return
    number, of_validated = len(plan.left), _of_validated(plan.left_of_validated)
    cost = _cost(model_name, *_release_tokens(plan.left), today)
    print(
        f"{number} more {'release' if number == 1 else 'releases'}{of_validated}"
        f"{',' if of_validated else ''} {'waits' if number == 1 else 'wait'} for a later run, as "
        f"--limit is {limit}: {cost}."
    )


def _summary(run: CallRun | ReleaseRun, chosen: int, today: date) -> str:
    usage = run.usage
    # No list of failures is kept: running the command again is the retry.
    is_kept = isinstance(run, ReleaseRun) or run.output is None
    again = (
        f"\n{_count(run.failed, run.noun)} failed; the next run tries "
        f"{'it' if run.failed == 1 else 'them'} again, and pays for "
        f"{'it' if run.failed == 1 else 'them'} again."
        if run.failed and is_kept
        else ""
    )
    return (
        f"Read {run.read} of {_count(chosen, run.noun)}, {run.failed} failed, "
        f"{chosen - run.read - run.failed} not started.\n"
        f"{_count(usage.requests, 'request')}, {usage.input_tokens:,} input tokens and "
        f"{usage.output_tokens:,} output tokens: "
        f"{_cost(run.model_name, usage.input_tokens, usage.output_tokens, today)}.{again}"
    )


def _cost(model_name: str, input_tokens: int, output_tokens: int, today: date) -> str:
    if model_name not in PRICES:
        return f"cost unknown, since the price of {model_name} is not known"
    price = next(price for start, price in PRICES[model_name] if today >= start)
    dollars = (input_tokens * price.input + output_tokens * price.output) / 1_000_000
    return f"about USD {dollars:.2f} (an estimate, at the prices of {model_name} on {today})"


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _complain(command: str, problem: str) -> None:
    print(f"{command}: {problem}", file=sys.stderr)
