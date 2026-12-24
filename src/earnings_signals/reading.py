"""`signals-read`: Gemini reads each stored Earnings Call, and its Call Reading is stored once
every quote has been found in the text it is said to come from (ADR 0008)."""

import argparse
import asyncio
import hashlib
import random
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from importlib.resources import files
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
import yaml
from google.auth.exceptions import GoogleAuthError, TransportError
from langfuse import propagate_attributes
from opentelemetry.sdk.trace.export import SpanExporter
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability, Instrumentation
from pydantic_ai.exceptions import (
    ModelConnectionError,
    ModelHTTPError,
    ModelRequestTimeout,
    UnexpectedModelBehavior,
)
from pydantic_ai.models import Model
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.instrumented import InstrumentationSettings
from pydantic_ai.usage import RunUsage

from earnings_signals import store
from earnings_signals.calls import FiscalQuarter, StoredCall, previous_quarter
from earnings_signals.evidence import CallTexts, evidence_problems, without_added_marks
from earnings_signals.settings import ReadingSettings
from earnings_signals.signals import CallReading, CallSignal, Guidance
from stock_agent import answering, db
from stock_agent.error_text import first_line
from stock_agent.facts import Ticker
from stock_agent.revision import git_commit
from stock_agent.settings import LangfuseSettings, Settings, explain
from stock_agent.tracing import Tracing

TRACE_NAME = "signals-read"
EASTERN = ZoneInfo("America/New_York")
# The first announcement date the validation counts, after the model's cutoff (ADR 0008).
# Earlier calls only serve as the previous call.
ANNOUNCED_FROM = date(2026, 4, 1)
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


# Standard prices as of PRICES_DATED, only for the estimates this command prints; the bill is
# Google's.
PRICES_DATED = "2026-12-24"
PRICES = {
    "gemini-helium": Price(input=1.50, output=7.50),
    "gemini-4-neon": Price(input=3.00, output=15.00),
}
CHARACTERS_PER_TOKEN = 4
# A guess, thinking included, for the estimate before a run.
OUTPUT_TOKENS_PER_CALL = 4_000

TICKER = TypeAdapter(Ticker)
QUARTER = TypeAdapter(FiscalQuarter)
NEVER_ANNOUNCED = datetime.min.replace(tzinfo=UTC)


class TracedReadingSettings(ReadingSettings, Settings):
    """What `signals-read` needs, with the Langfuse keys `stock-agent` traces with."""


class ReadSignals(BaseModel):
    """The warnings management gave on the call."""

    release_guidance: Guidance = Field(
        description="What the earnings release does to the company's own outlook; 'none' when "
        "it gives no outlook or no release was given."
    )
    signals: list[CallSignal] = Field(
        description="One entry for each kind found, each kind at most once; empty when none."
    )


# No model or instructions here, as in `stock_agent.agent`: the command passes both.
reader = Agent(
    None,
    name="call-reader",
    deps_type=CallTexts,
    output_type=ReadSignals,
    retries={"output": OUTPUT_RETRIES},
)


@reader.output_validator
def evidence_must_come_from_the_texts(
    ctx: RunContext[CallTexts], output: ReadSignals
) -> ReadSignals:
    signals = without_added_marks(output.signals)
    if problems := evidence_problems(signals, ctx.deps):
        raise ModelRetry("\n".join(problems))
    return output.model_copy(update={"signals": signals})


def reading_instructions() -> str:
    return files("earnings_signals").joinpath("reading_instructions.txt").read_text("utf-8")


def instructions_hash() -> str:
    """Names the current instructions: a reading made under others has another hash."""
    return hashlib.sha256(reading_instructions().encode()).hexdigest()[:12]


async def read_call(
    texts: CallTexts,
    model: Model,
    model_name: str,
    usage: RunUsage,
    capabilities: Sequence[AbstractCapability[Any]] = (),
) -> CallReading:
    """The model's Call Reading of one call. `usage` counts what it cost, also when it fails;
    raises one of `answering.MODEL_FAILURES` when the model gives no reading."""
    result = await reader.run(
        texts.prompt(),
        deps=texts,
        model=model,
        instructions=reading_instructions(),
        usage=usage,
        capabilities=list(capabilities),
    )
    output = result.output
    signals = output.signals
    if not texts.can_tell_what_is_new:
        # Nothing to compare with, so no signal may count as new; had_* says why.
        signals = [signal.model_copy(update={"new_in_call": False}) for signal in signals]
    return CallReading(
        ticker=texts.ticker,
        fiscal_quarter=texts.fiscal_quarter,
        release_guidance=Guidance.NONE if texts.release is None else output.release_guidance,
        signals=signals,
        model=model_name,
        instructions_hash=instructions_hash(),
        had_previous_call=texts.previous_call is not None,
        had_release=texts.release is not None,
    )


class ReadingTracing(Tracing):
    """One Langfuse trace per call read, without a word of what was read: transcripts are
    licensed for personal use, and Langfuse Cloud is a third party (ADR 0008)."""

    def __init__(self, settings: LangfuseSettings, span_exporter: SpanExporter | None = None):
        super().__init__(settings, span_exporter)
        self.capability = Instrumentation(
            settings=InstrumentationSettings(tracer_provider=self._provider, include_content=False)
        )

    @asynccontextmanager
    async def trace_call(self, texts: CallTexts) -> AsyncIterator[None]:
        metadata = {
            "git_commit": git_commit(),
            "ticker": texts.ticker,
            "fiscal_quarter": texts.fiscal_quarter,
            "instructions_hash": instructions_hash(),
        }
        failure: BaseException | None = None
        with (
            self._langfuse.start_as_current_observation(name=TRACE_NAME) as root,
            propagate_attributes(trace_name=TRACE_NAME, metadata=metadata),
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


@dataclass
class Run:
    """Reads calls a few at a time and keeps each reading as it arrives."""

    conn: psycopg.Connection
    model: Model
    model_name: str
    tracing: ReadingTracing | None
    # Where the readings go instead of the database, when set.
    output: Path | None
    sleep: Sleep
    written: list[CallReading] = field(default_factory=list)
    usage: RunUsage = field(default_factory=RunUsage)
    read: int = 0
    failed: int = 0
    failed_in_a_row: int = 0
    # Set by the first problem that would meet every other call too.
    stopped: bool = False

    async def read_all(self, calls: Sequence[CallTexts], concurrency: int) -> None:
        waiting = iter(calls)

        async def work() -> None:
            while not self.stopped and (texts := next(waiting, None)) is not None:
                await self._read_one(texts)

        async with asyncio.TaskGroup() as group:
            for _ in range(concurrency):
                group.create_task(work())

    async def _read_one(self, texts: CallTexts) -> None:
        try:
            reading = await self._reading_with_retries(texts)
        except answering.MODEL_FAILURES as error:
            problem = f"{texts.name}: {first_line(answering.describe_model_failure(error))}"
            if _concerns_one_call(error):
                self._fail(problem, answered=isinstance(error, UnexpectedModelBehavior))
            else:
                self._stop(problem)
            return
        except Exception as error:
            # A bug rather than a failure to expect; its kind is what a report of it needs.
            self._stop(f"{texts.name}: unexpected {type(error).__name__} ({first_line(error)}).")
            return
        try:
            self._keep(texts, reading)
        except (psycopg.Error, OSError) as error:
            # Going on would pay for readings that cannot be kept.
            keeper = "the database" if self.output is None else self.output
            self._stop(f"{texts.name}: {keeper} refused its reading ({first_line(error)}).")
            return
        self.read += 1
        self.failed_in_a_row = 0
        found = [f"{s.kind}{' (new)' if s.new_in_call else ''}" for s in reading.signals]
        print(f"{texts.name}: {', '.join(found) or 'no signals'}", flush=True)

    def _keep(self, texts: CallTexts, reading: CallReading) -> None:
        if self.output is None:
            store.save_reading(self.conn, texts.cik, reading, datetime.now(UTC))
            return
        # Sorted, so the files of two models can be compared side by side.
        self.written.append(reading)
        self.written.sort(key=lambda r: (r.ticker, r.fiscal_quarter))
        raw = [written.model_dump(mode="json") for written in self.written]
        self.output.write_text(
            yaml.safe_dump(raw, allow_unicode=True, sort_keys=False, width=100), encoding="utf-8"
        )

    async def _reading_with_retries(self, texts: CallTexts) -> CallReading:
        for retry in range(REQUEST_RETRIES):
            try:
                return await self._reading(texts)
            except answering.MODEL_FAILURES as error:
                if self.stopped or not _may_pass(error):
                    raise
            # Jitter, so calls refused together do not come back together.
            await self.sleep(FIRST_WAIT_SECONDS * 2**retry * random.uniform(1, 1.5))
        return await self._reading(texts)

    async def _reading(self, texts: CallTexts) -> CallReading:
        # Counted per attempt: a failed one was paid for as well.
        usage = RunUsage()
        try:
            if self.tracing is None:
                return await read_call(texts, self.model, self.model_name, usage)
            async with self.tracing.trace_call(texts):
                capabilities = [self.tracing.capability]
                return await read_call(texts, self.model, self.model_name, usage, capabilities)
        finally:
            self.usage.incr(usage)

    def _fail(self, problem: str, *, answered: bool) -> None:
        """Give up on one call, and on the run when the provider refused the ones before it as
        well. A call the model answered, only not well enough, shows that the provider works."""
        self.failed += 1
        self.failed_in_a_row = 0 if answered else self.failed_in_a_row + 1
        if self.stopped:
            return
        _complain(problem)
        if self.failed_in_a_row == MAX_FAILURES_IN_A_ROW:
            self._halt(f"{MAX_FAILURES_IN_A_ROW} calls in a row were refused.")

    def _stop(self, problem: str) -> None:
        self.failed += 1
        self._halt(problem)

    def _halt(self, reason: str) -> None:
        # Calls already with the model finish; only the first reason is worth a line.
        if not self.stopped:
            _complain(f"{reason} The run stopped; the readings made so far are kept.")
        self.stopped = True


def _may_pass(error: answering.ModelFailure) -> bool:
    """Whether the same request may succeed a little later."""
    if isinstance(error, ModelHTTPError):
        return error.status_code in (408, 429) or error.status_code >= 500
    return isinstance(error, ModelConnectionError | ModelRequestTimeout | TransportError)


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
) -> int:
    """Read the stored calls. Tests replace Langfuse: `span_exporter` receives the traces, and
    is used only when keys are set; and `sleep`, which waits before a retry."""
    args = _parser().parse_args(argv)
    try:
        tickers = [_valid(TICKER, ticker, "a ticker") for ticker in args.tickers]
        quarter = args.quarter
        if quarter is not None:
            quarter = _valid(QUARTER, quarter, "a fiscal quarter like 2027Q3")
        for name in ("limit", "concurrency"):
            if (value := getattr(args, name)) is not None and value < 1:
                raise ValueError(f"--{name} must be at least 1")
        if args.output is not None and not _is_local(args.output):
            raise ValueError(f"--output must name a file in {LOCAL_FOLDER}/, which git ignores")
        settings = TracedReadingSettings()
        if ":" in settings.signals_model or not settings.signals_model.strip():
            raise ValueError(
                "SIGNALS_MODEL must be a model name without a provider, like gemini-helium; "
                "STOCK_AGENT_MODEL's prefix picks the provider"
            )
    except ValidationError as error:
        for problem in error.errors():
            _complain(explain(problem))
        return 2
    except ValueError as error:
        _complain(str(error))
        return 2

    try:
        conn = db.connect(settings.database_url)
    except db.DatabaseUnreachable as error:
        _complain(str(error))
        return 2
    with conn:
        # Each reading is then committed as it is saved, and no transaction stays open while
        # the model reads.
        conn.autocommit = True
        try:
            if not store.is_ready(conn):
                _complain(
                    "no earnings calls are stored yet; ingest them with "
                    "`uv run signals-ingest-calls`"
                )
                return 2
            stored = [
                call
                for call in store.stored_calls(conn)
                if call.has_transcript and quarter in (None, call.fiscal_quarter)
            ]
            missing = [t for t in tickers if t not in {call.ticker for call in stored}]
            stored = [call for call in stored if not tickers or call.ticker in tickers]
            waiting: set[tuple[str, str]] = set()
            if quarter is None:
                stored = [call for call in stored if can_be_validated(call)]
                waiting = _waiting(conn, stored)
            unread, outdated = _to_read(conn, stored, settings.signals_model)
            if args.output is not None:
                # Stored readings do not matter, so two models are given the same calls.
                unread, outdated = stored, []
            waiting &= {(call.ticker, call.fiscal_quarter) for call in unread}
            unread, outdated = (
                [call for call in calls if (call.ticker, call.fiscal_quarter) not in waiting]
                for calls in (unread, outdated)
            )
            chosen = _newest_first([*unread, *outdated] if args.redo else unread)
            calls = [_texts(conn, call) for call in chosen[: args.limit]]
        except psycopg.Error as error:
            _complain(f"the database could not list the stored calls ({first_line(error)})")
            return 2

        for ticker in missing:
            which = f" for {quarter}" if quarter else ""
            _complain(f"{ticker}: no transcript is stored{which}")
        if waiting:
            print(
                f"{_count(len(waiting), 'call')} {'waits' if len(waiting) == 1 else 'wait'} for "
                "the previous quarter's transcript; --quarter reads without it"
            )
        if outdated and not args.redo:
            print(
                f"{_count(len(outdated), 'outdated reading')} left as is (another model, other "
                "instructions or an older format); --redo reads those calls again"
            )
        if args.dry_run:
            print(_estimate(calls, settings.signals_model))
            return 1 if missing else 0
        if not calls:
            print("No calls to read.")
            return 1 if missing else 0

        try:
            model = GoogleModel(
                settings.signals_model, provider=answering.google_provider(settings)
            )
        except ValueError as error:
            _complain(str(error))
            return 2
        if args.output is not None:
            try:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                # Created before anything is paid for, and never over another file.
                args.output.touch(exist_ok=False)
            except FileExistsError:
                _complain(f"{args.output} already exists; name a new file")
                return 2
            except OSError as error:
                _complain(f"cannot write {args.output} ({error.strerror})")
                return 2
        if (key := settings.missing_langfuse_key) is not None:
            _complain(f"{key} is not set, so this run is not traced")
        langfuse = settings.langfuse
        tracing = None if langfuse is None else ReadingTracing(langfuse, span_exporter)
        run = Run(conn, model, settings.signals_model, tracing, args.output, sleep)
        asyncio.run(run.read_all(calls, args.concurrency))

    print(_summary(run, len(calls)))
    if tracing is not None and not tracing.flush():
        _complain("some traces were not sent to Langfuse; the readings are unaffected")
    return 1 if run.failed or missing else 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="signals-read",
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
        f"{ANNOUNCED_FROM}, or without a stored announcement or previous call",
    )
    parser.add_argument(
        "--redo",
        action="store_true",
        help="also read again the calls whose reading is outdated: made with another model or "
        "other instructions, or stored in an older format",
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


def _valid(adapter: TypeAdapter[str], value: str, what: str) -> str:
    try:
        return adapter.validate_python(value)
    except ValidationError:
        raise ValueError(f"{value!r} is not {what}") from None


def can_be_validated(call: StoredCall) -> bool:
    """Whether the validation can count the call, by its announcement's date in New York."""
    return (
        call.announced_at is not None
        and call.announced_at.astimezone(EASTERN).date() >= ANNOUNCED_FROM
    )


def _waiting(conn: psycopg.Connection, calls: Sequence[StoredCall]) -> set[tuple[str, str]]:
    """The calls whose previous call was never asked for: what is new in them is judged once,
    with everything there."""
    asked = {ticker: store.transcript_checks(conn, ticker) for ticker in {c.ticker for c in calls}}
    return {
        (call.ticker, call.fiscal_quarter)
        for call in calls
        if previous_quarter(call.fiscal_quarter) not in asked[call.ticker]
    }


def stored_readings(conn: psycopg.Connection) -> dict[tuple[str, str], CallReading | None]:
    """Every stored Call Reading by ticker and Fiscal Quarter; None for one stored in an older
    format, on which store.find_readings fails."""
    rows = conn.execute(
        "SELECT c.ticker, r.fiscal_quarter, r.reading "
        "FROM earnings.readings r JOIN companies c USING (cik) ORDER BY 1, 2"
    ).fetchall()
    readings: dict[tuple[str, str], CallReading | None] = {}
    for ticker, quarter, raw in rows:
        try:
            readings[ticker, quarter] = CallReading.model_validate(raw)
        except ValidationError:
            readings[ticker, quarter] = None
    return readings


def _to_read(
    conn: psycopg.Connection, stored: Sequence[StoredCall], model_name: str
) -> tuple[list[StoredCall], list[StoredCall]]:
    """The calls to read: without a reading, or whose reading missed a text stored since. And
    those read already, but with another model or other instructions, or in an older format."""
    readings = stored_readings(conn)
    current = (model_name, instructions_hash())
    unread, outdated = [], []
    for call in stored:
        reading = readings.get((call.ticker, call.fiscal_quarter))
        if not call.has_reading or (reading is not None and _missed_a_text(conn, reading)):
            unread.append(call)
        elif reading is None or (reading.model, reading.instructions_hash) != current:
            outdated.append(call)
    return unread, outdated


def _missed_a_text(conn: psycopg.Connection, reading: CallReading) -> bool:
    """Whether the release or the previous call the reading was made without is stored now."""
    ticker, quarter = reading.ticker, reading.fiscal_quarter
    return (not reading.had_release and find_release(conn, ticker, quarter) is not None) or (
        not reading.had_previous_call
        and store.find_transcript(conn, ticker, previous_quarter(quarter)) is not None
    )


def find_release(conn: psycopg.Connection, ticker: str, quarter: FiscalQuarter) -> str | None:
    """The stored release; None also when the Company published none through the SEC, which is
    stored as an empty text."""
    texts = {a.fiscal_quarter: a.release_text for a in store.find_announcements(conn, ticker)}
    return texts.get(quarter, "").strip() or None


def _is_local(path: Path) -> bool:
    return LOCAL_FOLDER.resolve() in path.resolve().parents


def _newest_first(calls: Sequence[StoredCall]) -> list[StoredCall]:
    """By announcement; the calls whose announcement is not stored come last."""
    return sorted(
        calls,
        key=lambda call: (call.announced_at or NEVER_ANNOUNCED, call.fiscal_quarter),
        reverse=True,
    )


def _texts(conn: psycopg.Connection, call: StoredCall) -> CallTexts:
    company = db.find_company(conn, call.ticker)
    transcript = store.find_transcript(conn, call.ticker, call.fiscal_quarter)
    if company is None or transcript is None:
        raise RuntimeError(f"{call.ticker} {call.fiscal_quarter} was listed but is not stored")
    return CallTexts(
        cik=company.cik,
        call=transcript,
        previous_call=store.find_transcript(
            conn, call.ticker, previous_quarter(call.fiscal_quarter)
        ),
        release=find_release(conn, call.ticker, call.fiscal_quarter),
    )


def _estimate(calls: Sequence[CallTexts], model_name: str) -> str:
    characters = sum(len(reading_instructions()) + len(call.prompt()) for call in calls)
    input_tokens = characters // CHARACTERS_PER_TOKEN
    output_tokens = OUTPUT_TOKENS_PER_CALL * len(calls)
    return (
        f"Would read {_count(len(calls), 'call')}, "
        f"{sum(call.previous_call is None for call in calls)} without the previous call and "
        f"{sum(call.release is None for call in calls)} without the release.\n"
        f"About {input_tokens:,} input tokens (characters / {CHARACTERS_PER_TOKEN}) and "
        f"{output_tokens:,} output tokens (a guess), more if quotes have to be corrected: "
        f"{_cost(model_name, input_tokens, output_tokens)}."
    )


def _summary(run: Run, chosen: int) -> str:
    usage = run.usage
    # No list of failures is kept: running the command again is the retry.
    again = (
        f"\n{_count(run.failed, 'call')} failed; the next run tries "
        f"{'it' if run.failed == 1 else 'them'} again, and pays for "
        f"{'it' if run.failed == 1 else 'them'} again."
        if run.failed and run.output is None
        else ""
    )
    return (
        f"Read {run.read} of {_count(chosen, 'call')}, {run.failed} failed, "
        f"{chosen - run.read - run.failed} not started.\n"
        f"{_count(usage.requests, 'request')}, {usage.input_tokens:,} input tokens and "
        f"{usage.output_tokens:,} output tokens: "
        f"{_cost(run.model_name, usage.input_tokens, usage.output_tokens)}.{again}"
    )


def _cost(model_name: str, input_tokens: int, output_tokens: int) -> str:
    price = PRICES.get(model_name)
    if price is None:
        return f"cost unknown, since the price of {model_name} is not known"
    dollars = (input_tokens * price.input + output_tokens * price.output) / 1_000_000
    return f"about USD {dollars:.2f} (an estimate, at {model_name}'s prices of {PRICES_DATED})"


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _complain(problem: str) -> None:
    print(f"signals-read: {problem}", file=sys.stderr)
