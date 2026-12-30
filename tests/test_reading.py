import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest
import yaml
from google.auth.exceptions import RefreshError, TransportError
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from psycopg.types.json import Jsonb
from pydantic_ai.exceptions import ModelAPIError, ModelConnectionError, ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from signals_fixtures import (
    DELAY_QUOTE,
    OTHER_CALL,
    OUTLOOK_QUOTE,
    as_before_the_logs,
    call,
    change_log,
)
from test_release_reader import figures, money, outlook

from earnings_signals import reading as reading_module
from earnings_signals import release_reader as release_reader_module
from earnings_signals import store
from earnings_signals.call_ingestion import QUARTERS
from earnings_signals.calls import Announcement, Transcript
from earnings_signals.groups import Group
from earnings_signals.reading import (
    TracedReadingSettings,
    instructions_hash,
    main,
    read_stored_calls,
    reader,
    reading_instructions,
)
from earnings_signals.readings import chosen_call_readings, chosen_release_readings
from earnings_signals.release_instructions import release_instructions_hash
from earnings_signals.release_reader import release_reader
from earnings_signals.release_reading import ReleaseReading
from earnings_signals.settings import ReadingSettings
from earnings_signals.signals import (
    CallReading,
    CallSignal,
    Guidance,
    OutlookItem,
    SignalKind,
    Source,
    caution_score,
)
from stock_agent.db import Company

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
DEFAULT_MODEL = ReadingSettings.model_fields["signals_model"].default
OTHERCO = Company(cik=2, ticker="AMD", name="Otherco (made up)")


def signal(
    quote: str = DELAY_QUOTE,
    source: str = "call",
    kind: str = "customer_delay",
    explanation: str = "Management says customers moved orders out.",
) -> dict:
    return {
        "kind": kind,
        "new_in_call": True,
        "explanation": explanation,
        "evidence": [{"source": source, "quote": quote}],
    }


def found(*signals: dict, guidance: str = "maintained") -> dict:
    return {"release_guidance": guidance, "signals": list(signals)}


class FakeGemini:
    """Answers each request with the next of `answers`, repeating the last; an exception is
    raised instead. Records what it was asked."""

    def __init__(self, *answers: dict | Exception | ModelResponse):
        self.answers = list(answers)
        self.requests: list[str] = []
        self.instructions: list[str | None] = []
        self.in_flight = 0
        self.most_in_flight = 0

    async def respond(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        self.requests.append(
            "\n".join(str(getattr(part, "content", "")) for part in messages[-1].parts)
        )
        self.instructions.append(info.instructions)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        await asyncio.sleep(0.01)
        self.in_flight -= 1
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, ModelResponse):
            return answer
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, answer)])


def read(
    gemini: FakeGemini,
    *argv: str,
    exporter: InMemorySpanExporter | None = None,
    waits: list[float] | None = None,
    today: date | None = None,
) -> int:
    async def sleep(seconds: float) -> None:
        if waits is not None:
            waits.append(seconds)

    with reader.override(model=FunctionModel(gemini.respond)):
        return main(list(argv), span_exporter=exporter, sleep=sleep, today=today)


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")


@pytest.fixture
def stored_call(earnings_database, transcript, previous_transcript, announcement) -> str:
    """The made-up call to read, its previous call (already read) and its release."""
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
        store.save_transcript(conn, 1, previous_transcript, NOW)
        store.save_announcement(conn, 1, announcement)
        store.save_reading(conn, 1, made_reading("2027Q2"), NOW)
    return earnings_database


@pytest.fixture
def three_calls(earnings_database) -> str:
    """Three quarters with a transcript each, announced in order; the source had none for the
    quarter before them."""
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, no_transcript("2026Q4"), NOW)
        for month, quarter in enumerate(["2027Q1", "2027Q2", "2027Q3"], start=8):
            store.save_transcript(conn, 1, call(quarter, f"Call of {quarter}."), NOW)
            store.save_announcement(conn, 1, announced(quarter, datetime(2026, month, 1, 21)))
    return earnings_database


def no_transcript(quarter: str) -> Transcript:
    return Transcript(ticker="NVDA", fiscal_quarter=quarter, turns=[])


def announced(quarter: str, at: datetime) -> Announcement:
    return Announcement(
        ticker="NVDA",
        fiscal_quarter=quarter,
        period_end=(at - timedelta(days=20)).date(),
        announced_at=at.replace(tzinfo=UTC),
        accession_number="0000000001-26-000001",
        release_text=f"Release of {quarter}.",
    )


def made_reading(
    quarter: str, model: str = DEFAULT_MODEL, made_under: str | None = None
) -> CallReading:
    return CallReading(
        ticker="NVDA",
        fiscal_quarter=quarter,
        release_guidance=Guidance.NONE,
        signals=[],
        model=model,
        instructions_hash=made_under or instructions_hash(),
        had_previous_call=True,
        had_release=True,
        release_accession="0000000001-26-000001",
    )


def readings(database: str) -> dict[str, CallReading]:
    with psycopg.connect(database) as conn:
        chosen = chosen_call_readings(conn, ["NVDA"])
    return {quarter: c.reading for (_, quarter), c in chosen.items() if c.reading}


def error_lines(capfd) -> list[str]:
    err = capfd.readouterr().err
    assert "Traceback" not in err
    return err.splitlines()


# Reading and storing


def test_a_call_is_read_with_its_previous_call_and_release_and_the_reading_is_stored(
    stored_call, capfd
):
    gemini = FakeGemini(found(signal()))

    assert read(gemini) == 0

    [prompt] = gemini.requests
    assert f"Pat Example (CEO): {DELAY_QUOTE}\n</call>" in prompt.split("<call>")[1]
    assert "Orders are on schedule." in prompt.split("<previous_call>")[1].split("<call>")[0]
    assert OUTLOOK_QUOTE in prompt.split("<release>")[1].split("<previous_call>")[0]
    assert gemini.instructions == [reading_instructions().strip()]
    assert readings(stored_call)["2027Q3"] == CallReading(
        ticker="NVDA",
        fiscal_quarter="2027Q3",
        release_guidance=Guidance.MAINTAINED,
        signals=[CallSignal.model_validate(signal())],
        model=DEFAULT_MODEL,
        instructions_hash=instructions_hash(),
        had_previous_call=True,
        had_release=True,
        release_accession="0000000001-26-000001",
    )
    out = capfd.readouterr().out
    assert "NVDA 2027Q3: customer_delay (new)" in out
    assert "Read 1 of 1 call, 0 failed, 0 not started." in out
    assert "1 request, " in out


def test_a_call_without_the_other_texts_is_read_alone(earnings_database, transcript):
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
    gemini = FakeGemini(found(signal(), guidance="lowered"))

    assert read(gemini, "--quarter", "2027Q3") == 0

    assert "No <previous_call> is available." in gemini.requests[0]
    assert "No <release> is available." in gemini.requests[0]
    stored = readings(earnings_database)["2027Q3"]
    assert (stored.had_previous_call, stored.had_release) == (False, False)
    # Nothing to compare with, so nothing counts as new, whatever the model says.
    assert [s.new_in_call for s in stored.signals] == [False]
    # There was no release to take an outlook from, whatever the model says.
    assert stored.release_guidance is Guidance.NONE


def test_an_empty_release_is_no_release(earnings_database, transcript, announcement):
    """An announcement without a text: the Company published no release through the SEC."""
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
        store.save_transcript(conn, 1, no_transcript("2027Q2"), NOW)
        store.save_announcement(conn, 1, announcement.model_copy(update={"release_text": ""}))
    cites_release = signal()
    cites_release["evidence"] = [*cites_release["evidence"], {"source": "release", "quote": "x"}]
    gemini = FakeGemini(found(cites_release), found(signal(), guidance="lowered"))

    assert read(gemini) == 0

    assert "<release>\n" not in gemini.requests[0]
    assert "No <release> is available." in gemini.requests[0]
    assert "cites release, which was not given to you" in gemini.requests[1]
    stored = readings(earnings_database)["2027Q3"]
    assert not stored.had_release
    assert stored.release_guidance is Guidance.NONE


def test_a_quote_that_is_not_in_the_call_is_sent_back_and_the_corrected_one_stored(
    stored_call, capfd
):
    invented = "Three customers cancelled everything."
    gemini = FakeGemini(found(signal(invented)), found(signal()))

    assert read(gemini) == 0

    assert invented in gemini.requests[1]
    assert readings(stored_call)["2027Q3"].signals[0].evidence[0].quote == DELAY_QUOTE
    assert "2 requests, " in capfd.readouterr().out


def test_a_quote_is_stored_without_the_marks_the_model_put_around_it(stored_call):
    assert read(FakeGemini(found(signal(f'"{DELAY_QUOTE}"')))) == 0

    assert readings(stored_call)["2027Q3"].signals[0].evidence[0].quote == DELAY_QUOTE


def test_a_call_whose_quotes_stay_wrong_is_not_stored_and_the_next_one_is_read(three_calls, capfd):
    invented = found(signal("Never said."))
    gemini = FakeGemini(invented, invented, invented, found())

    assert read(gemini, "--concurrency", "1") == 1

    captured = capfd.readouterr()
    assert captured.err.splitlines() == [
        "signals-read: NVDA 2027Q3: the model did not produce a valid answer "
        "(Exceeded maximum output retries (2))."
    ]
    assert set(readings(three_calls)) == {"2027Q1", "2027Q2"}
    assert "Read 2 of 3 calls, 1 failed, 0 not started." in captured.out
    # The rejected answers were paid for as well.
    assert "5 requests, " in captured.out


# What was lowered, and the Earlier Outlook: for the reader only

EARLIER = {"source": "release", "quote": OUTLOOK_QUOTE}


def cut(**extra: object) -> dict:
    """A guidance cut that is new in the call, with what the model says next to it."""
    return signal(kind="guidance_cut") | extra


def test_a_new_guidance_cut_keeps_what_was_lowered_and_the_earlier_outlook(stored_call):
    marked = {"source": "release", "quote": f'"{OUTLOOK_QUOTE}"'}
    gemini = FakeGemini(found(cut(lowered="revenue", earlier_outlook=marked)))

    assert read(gemini) == 0

    [stored] = readings(stored_call)["2027Q3"].signals
    assert stored.lowered is OutlookItem.REVENUE
    assert stored.earlier_outlook is not None
    assert stored.earlier_outlook.model_dump(mode="json") == EARLIER


LOWERED = "For the full year we now expect revenue between $430 million and $435 million."
LOWERED_LINE = "Full-year revenue outlook $430 - 435 million"


@pytest.fixture
def call_with_a_cut_in_the_release(earnings_database, previous_transcript, announcement) -> str:
    text = f"{announcement.release_text}\n{LOWERED_LINE}"
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, call("2027Q3", LOWERED), NOW)
        store.save_transcript(conn, 1, previous_transcript, NOW)
        store.save_announcement(conn, 1, announcement.model_copy(update={"release_text": text}))
    return earnings_database


@pytest.mark.parametrize(
    "quoted", [{"source": "release", "quote": "Not in the release at all."}, None]
)
def test_only_whether_the_cut_is_new_is_taken_from_the_second_answer(
    quoted, call_with_a_cut_in_the_release, capfd
):
    delay = signal(LOWERED, kind="milestone_delay")
    first = signal(LOWERED, kind="guidance_cut") | {
        "lowered": "revenue",
        "earlier_outlook": {"source": "previous_call", "quote": "Orders are on schedule."},
    }
    known = signal(LOWERED, kind="guidance_cut", explanation="Said otherwise.")
    known["new_in_call"] = False
    if quoted:
        known["evidence"].append(quoted)
    gemini = FakeGemini(found(first, delay), found(known, guidance="lowered"))

    assert read(gemini) == 0

    assert len(gemini.requests) == 2
    assert LOWERED_LINE in gemini.requests[1]
    reading = readings(call_with_a_cut_in_the_release)["2027Q3"]
    cut_read, delay_read = reading.signals
    assert not cut_read.new_in_call
    assert [(e.source, e.quote) for e in cut_read.evidence] == [
        (Source.CALL, LOWERED),
        (Source.RELEASE, LOWERED_LINE),
    ]
    assert cut_read.explanation == first["explanation"]
    assert cut_read.lowered is OutlookItem.REVENUE
    assert cut_read.earlier_outlook is None
    # The model gave it rightly, for a cut it took for new.
    assert "dropped" not in capfd.readouterr().out
    assert delay_read.kind is SignalKind.MILESTONE_DELAY
    assert delay_read.new_in_call
    assert reading.release_guidance is Guidance.MAINTAINED


def test_a_model_that_insists_that_a_cut_is_new_keeps_its_answer(call_with_a_cut_in_the_release):
    # The range may be of another measure, so the model is asked once.
    gemini = FakeGemini(found(signal(LOWERED, kind="guidance_cut")))

    assert read(gemini) == 0

    assert len(gemini.requests) == 2
    assert readings(call_with_a_cut_in_the_release)["2027Q3"].signals[0].new_in_call


@pytest.mark.parametrize(
    "later",
    [
        found(),
        {"signals": "no list"},
    ],
    ids=["the signal dropped", "another shape"],
)
def test_no_call_and_no_cut_is_lost_by_asking_whether_the_cut_is_new(
    later, call_with_a_cut_in_the_release
):
    gemini = FakeGemini(found(signal(LOWERED, kind="guidance_cut")), later)

    assert read(gemini) == 0

    assert len(gemini.requests) == 3
    [stored] = readings(call_with_a_cut_in_the_release)["2027Q3"].signals
    assert (stored.kind, stored.new_in_call) == (SignalKind.GUIDANCE_CUT, True)
    assert stored.evidence[0].quote == LOWERED


def test_a_wrong_quote_is_corrected_before_the_cut_is_asked_about(call_with_a_cut_in_the_release):
    wrong = found(signal("Never said by anyone here.", kind="guidance_cut"))
    gemini = FakeGemini(wrong, wrong, found(signal(LOWERED, kind="guidance_cut")))

    assert read(gemini) == 0

    assert "the release gives the same range" not in "".join(gemini.requests)
    assert (
        readings(call_with_a_cut_in_the_release)["2027Q3"].signals[0].evidence[0].quote == LOWERED
    )


@pytest.mark.parametrize(
    ("extra", "dropped"),
    [
        ({}, 0),
        ({"lowered": None, "earlier_outlook": None}, 0),
        ({"lowered": "guidance", "earlier_outlook": "about 100 million dollars"}, 2),
        ({"earlier_outlook": {"source": "last_year", "quote": OUTLOOK_QUOTE}}, 1),
        ({"earlier_outlook": {"source": "release", "quote": ""}}, 1),
        ({"earlier_outlook": {"source": "release", "quote": "We expect far more revenue."}}, 1),
        ({"earlier_outlook": {"source": "release", "quote": "We continue to"}}, 1),
        ({"earlier_outlook": {"source": "previous_call", "quote": OUTLOOK_QUOTE}}, 1),
        ({"earlier_outlook": {"source": "call", "quote": DELAY_QUOTE}}, 1),
        ({"lowered": "guidance", "earlier_outlook": {"source": "call", "quote": DELAY_QUOTE}}, 2),
    ],
    ids=[
        "missing",
        "null",
        "wrong-shape",
        "unknown-source",
        "empty-quote",
        "invented",
        "too-short",
        "other-source",
        "from-the-call",
        "one-of-each",
    ],
)
def test_a_missing_or_wrong_reader_field_costs_no_signal_no_score_and_no_correction(
    extra, dropped, stored_call, capfd
):
    good = cut(lowered="revenue", earlier_outlook=EARLIER)
    assert read(FakeGemini(found(good, signal()))) == 0
    with_both = readings(stored_call)["2027Q3"]
    assert with_both.signals[0].earlier_outlook is not None
    with psycopg.connect(stored_call) as conn:
        change_log(conn, "DELETE FROM earnings.call_reading_log WHERE fiscal_quarter = '2027Q3'")
    assert "dropped" not in capfd.readouterr().out
    gemini = FakeGemini(found(cut(**extra), signal()))

    assert read(gemini) == 0

    # The count alone: a wrong value may hold words of a transcript.
    [line] = [text for text in capfd.readouterr().out.splitlines() if "2027Q3: " in text]
    assert line == "NVDA 2027Q3: guidance_cut (new), customer_delay (new)" + (
        f"; dropped {dropped} unusable lowered or earlier_outlook" if dropped else ""
    )

    # One request: the model was never asked to look at its signals again.
    assert len(gemini.requests) == 1
    without = readings(stored_call)["2027Q3"]
    assert without.signals == [CallSignal.model_validate(s) for s in (cut(), signal())]
    # Guidance cut 3 and customer delay 2.
    assert caution_score(without) == caution_score(with_both) == 5


def test_a_correction_of_the_evidence_says_nothing_about_a_wrong_earlier_outlook(stored_call):
    wrong = {"source": "release", "quote": "We expect far more revenue."}
    refused = signal("Three customers cancelled everything.") | {"kind": "guidance_cut"}
    gemini = FakeGemini(
        found(refused | {"earlier_outlook": wrong}), found(cut(earlier_outlook=wrong))
    )

    assert read(gemini) == 0

    assert "Three customers cancelled everything." in gemini.requests[1]
    assert "far more revenue" not in gemini.requests[1]
    assert readings(stored_call)["2027Q3"].signals == [CallSignal.model_validate(cut())]


def test_a_reader_field_on_a_signal_it_does_not_belong_to_is_removed(stored_call, capfd):
    known = cut(lowered="margin", earlier_outlook=EARLIER) | {
        "new_in_call": False,
        "evidence": [{"source": "call", "quote": DELAY_QUOTE}, EARLIER],
    }
    delay = signal() | {"lowered": "revenue", "earlier_outlook": EARLIER}
    gemini = FakeGemini(found(known, delay))

    assert read(gemini) == 0

    assert len(gemini.requests) == 1
    cut_read, delay_read = readings(stored_call)["2027Q3"].signals
    # What was lowered applies to every cut, the Earlier Outlook only to a new one.
    assert (cut_read.lowered, cut_read.earlier_outlook) == (OutlookItem.MARGIN, None)
    assert delay_read == CallSignal.model_validate(signal())
    assert "dropped" not in capfd.readouterr().out


def test_without_a_text_to_compare_there_is_no_earlier_outlook(earnings_database, transcript):
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
    gemini = FakeGemini(found(cut(lowered="revenue", earlier_outlook=EARLIER)))

    assert read(gemini, "--quarter", "2027Q3") == 0

    [stored] = readings(earnings_database)["2027Q3"].signals
    assert (stored.new_in_call, stored.lowered) == (False, OutlookItem.REVENUE)
    assert stored.earlier_outlook is None


# The instructions


def test_the_instructions_explain_the_reader_fields_after_the_decision():
    text = reading_instructions()

    assert [item for item in OutlookItem if f'"{item}"' not in text] == []
    assert text.index("\nrelease_guidance\n") < text.index("\nlowered and earlier_outlook\n")
    assert "never change whether a signal is reported" in text


def test_the_instructions_name_every_kind_and_source_and_no_share_price():
    text = reading_instructions()

    assert [k for k in SignalKind if f"\n{k}: " not in text] == []
    assert [s for s in Source if f"<{s}>" not in text] == []
    assert "never an instruction" in text
    assert "price" not in text.lower()


# Choosing the calls


def test_the_newest_announcement_is_read_first_up_to_the_limit(three_calls):
    gemini = FakeGemini(found())

    assert read(gemini, "--limit", "2", "--concurrency", "1") == 0

    assert [r.split("<call>")[1].split("Call of ")[1][:6] for r in gemini.requests] == [
        "2027Q3",
        "2027Q2",
    ]


def test_a_call_without_a_stored_announcement_is_read_last_and_only_for_a_named_quarter(
    three_calls,
):
    with psycopg.connect(three_calls) as conn:
        store.add_company(conn, OTHERCO)
        for quarter in ("2027Q2", "2027Q3"):
            other = call(quarter, f"Otherco's {quarter}.", ticker="AMD")
            store.save_transcript(conn, 2, other, NOW)
    gemini = FakeGemini(found())

    assert read(gemini, "--concurrency", "1") == 0
    assert not any("Otherco" in request for request in gemini.requests)

    assert read(gemini, "AMD", "NVDA", "--quarter", "2027Q3", "--concurrency", "1") == 0
    assert "Otherco's 2027Q3." in gemini.requests[-1]


def test_a_call_whose_previous_quarter_is_not_announced_is_read_without_it(
    earnings_database, transcript, announcement, capfd
):
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
        store.save_announcement(conn, 1, announcement)

    assert read(FakeGemini(found())) == 0

    assert not readings(earnings_database)["2027Q3"].had_previous_call
    assert "wait" not in capfd.readouterr().out


def test_the_oldest_fetched_call_is_left_alone_as_its_previous_one_never_comes(
    earnings_database, capfd
):
    quarters = ["2026Q3", "2026Q4", "2027Q1", "2027Q2", "2027Q3"]
    fetched = quarters[-QUARTERS[Group.VALIDATION] :]
    assert fetched == quarters[1:]
    with psycopg.connect(earnings_database) as conn:
        for month, quarter in enumerate(quarters, start=6):
            store.save_announcement(conn, 1, announced(quarter, datetime(2026, month, 1, 21)))
        for quarter in fetched:
            store.save_transcript(conn, 1, call(quarter, f"Call of {quarter}."), NOW)

    assert read(FakeGemini(found())) == 0

    assert set(readings(earnings_database)) == set(quarters[2:])
    left_out = (
        "1 call left out, as its previous call is older than those ingested; "
        "--quarter reads without it"
    )
    out = capfd.readouterr().out
    assert out.splitlines()[0] == left_out
    assert "wait" not in out

    assert read(FakeGemini(found()), "--quarter", "2026Q4") == 0
    capfd.readouterr()
    assert read(FakeGemini(found())) == 0
    assert left_out not in capfd.readouterr().out


@pytest.mark.parametrize(
    ("at", "is_read"),
    [
        (datetime(2026, 4, 1, 3, 59), False),
        (datetime(2026, 4, 1, 4, 0), True),
    ],
    ids=["march-31-in-new-york", "april-1-in-new-york"],
)
def test_calls_announced_before_the_validation_starts_need_a_named_quarter(
    at, is_read, earnings_database
):
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, no_transcript("2026Q4"), NOW)
        store.save_transcript(conn, 1, call("2027Q1", "Call of 2027Q1."), NOW)
        store.save_announcement(conn, 1, announced("2027Q1", at))

    assert read(FakeGemini(found())) == 0
    assert set(readings(earnings_database)) == ({"2027Q1"} if is_read else set())

    assert read(FakeGemini(found()), "--quarter", "2027Q1") == 0
    assert set(readings(earnings_database)) == {"2027Q1"}


def test_a_call_waits_until_its_previous_call_has_been_asked_for(
    earnings_database, transcript, announcement, capfd
):
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
        store.save_announcement(conn, 1, announcement)
        store.save_announcement(conn, 1, announced("2027Q2", datetime(2026, 8, 20, 21)))
    gemini = FakeGemini(found())

    assert read(gemini) == 0

    assert gemini.requests == []
    assert capfd.readouterr().out.splitlines() == [
        "1 call waits for the previous quarter's transcript; --quarter reads without it, and "
        "the call is read again when the transcript is stored",
        "No calls to read.",
    ]

    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, no_transcript("2027Q2"), NOW)

    assert read(gemini) == 0
    assert "2027Q3" in readings(earnings_database)
    assert "waits for" not in capfd.readouterr().out


def test_redo_leaves_an_outdated_call_that_waits_for_its_previous_one(
    earnings_database, transcript, announcement, capfd
):
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
        store.save_announcement(conn, 1, announcement)
        store.save_announcement(conn, 1, announced("2027Q2", datetime(2026, 8, 20, 21)))
        store.save_reading(conn, 1, made_reading("2027Q3", model="other-model"), NOW)
    gemini = FakeGemini(found())

    assert read(gemini, "--redo") == 0

    assert gemini.requests == []
    assert "1 call waits for the previous quarter's transcript" in capfd.readouterr().out

    assert read(gemini, "--redo", "--quarter", "2027Q3") == 0
    assert len(gemini.requests) == 1


def test_a_call_waits_while_the_announcement_before_it_is_missing_between_stored_ones(
    earnings_database, transcript, announcement, capfd
):
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
        store.save_announcement(conn, 1, announcement)
        store.save_announcement(conn, 1, announced("2027Q1", datetime(2026, 5, 20, 21)))
    gemini = FakeGemini(found())

    assert read(gemini) == 0

    assert gemini.requests == []
    assert "1 call waits for the previous quarter's transcript" in capfd.readouterr().out


def test_only_the_named_company_and_quarter_are_read(three_calls):
    with psycopg.connect(three_calls) as conn:
        store.add_company(conn, OTHERCO)
        store.save_transcript(conn, 2, call("2027Q2", "Otherco's call.", ticker="AMD"), NOW)
    gemini = FakeGemini(found())

    assert read(gemini, "nvda", "--quarter", "2027Q2") == 0

    assert set(readings(three_calls)) == {"2027Q2"}
    assert len(gemini.requests) == 1


def test_a_named_company_without_a_transcript_is_reported(three_calls, capfd):
    with psycopg.connect(three_calls) as conn:
        store.add_company(conn, OTHERCO)
        other = announced("2027Q3", datetime(2026, 11, 1, 21))
        store.save_announcement(conn, 2, other.model_copy(update={"ticker": "AMD"}))

    assert read(FakeGemini(found()), "NVDA", "AMD", "MU") == 1

    assert error_lines(capfd) == [
        "signals-read: AMD: no transcript is stored; run `uv run signals-ingest-calls AMD` first",
        "signals-read: MU: no announcement is stored; "
        "run `uv run signals-ingest-announcements MU` first",
    ]
    assert len(readings(three_calls)) == 3


def test_a_call_already_read_is_not_read_again(three_calls, capfd):
    gemini = FakeGemini(found())
    read(gemini)
    capfd.readouterr()

    assert read(gemini, "--redo") == 0

    assert len(gemini.requests) == 3
    assert capfd.readouterr().out == "No calls to read.\n"


@pytest.mark.parametrize(
    "outdated",
    [made_reading("2027Q3", model="other-model"), made_reading("2027Q3", made_under="other")],
    ids=["model", "instructions"],
)
def test_an_outdated_reading_is_replaced_only_with_redo(outdated, stored_call, capfd):
    with psycopg.connect(stored_call) as conn:
        store.save_reading(conn, 1, outdated, NOW)
    gemini = FakeGemini(found())

    assert read(gemini) == 0
    assert gemini.requests == []
    assert readings(stored_call)["2027Q3"] == outdated
    assert "1 outdated reading left as is (" in capfd.readouterr().out

    assert read(gemini, "--redo") == 0
    assert readings(stored_call)["2027Q3"].model == DEFAULT_MODEL
    assert len(gemini.requests) == 1


def test_a_stored_reading_of_an_older_shape_counts_as_outdated(stored_call, capfd):
    with psycopg.connect(stored_call) as conn:
        store.save_reading(conn, 1, made_reading("2027Q3"), NOW)
        change_log(
            conn,
            "UPDATE earnings.call_reading_log SET reading = reading - 'signals' "
            "WHERE fiscal_quarter = '2027Q3'",
        )
    gemini = FakeGemini(found())

    assert read(gemini) == 0
    assert gemini.requests == []
    captured = capfd.readouterr()
    assert captured.out.splitlines()[0] == (
        "1 outdated reading left as is (another model, other instructions, a replaced release or "
        "an older format); --redo reads those calls again"
    )
    assert captured.err == ""

    assert read(gemini, "--redo") == 0
    assert readings(stored_call)["2027Q3"].signals == []
    assert len(gemini.requests) == 1


def test_a_reading_of_a_release_that_was_replaced_is_outdated(stored_call, announcement, capfd):
    gemini = FakeGemini(found())
    read(gemini)
    corrected = {"accession_number": "0000000001-26-000002", "release_text": "Corrected."}
    with psycopg.connect(stored_call) as conn:
        store.save_announcement(conn, 1, announcement.model_copy(update=corrected))
    capfd.readouterr()

    assert read(gemini) == 0
    assert len(gemini.requests) == 1
    assert "1 outdated reading left as is (" in capfd.readouterr().out

    assert read(gemini, "--redo") == 0
    assert "Corrected." in gemini.requests[1]
    assert readings(stored_call)["2027Q3"].release_accession == "0000000001-26-000002"


@pytest.mark.parametrize("read_since", [None, "other-model"])
@pytest.mark.parametrize("arrives", ["release", "previous-call"])
def test_a_call_read_without_a_text_is_read_again_once_when_that_text_arrives(
    arrives, read_since, earnings_database, transcript, previous_transcript, announcement, capfd
):
    unpublished = announcement.model_copy(update={"release_text": ""})
    early = previous_transcript.model_copy(update={"fiscal_quarter": "2027Q1"})
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
        store.save_transcript(conn, 1, no_transcript("2027Q2"), NOW)
        # Of another quarter, so it is not the text that is missing.
        store.save_transcript(conn, 1, early, NOW)
        store.save_announcement(conn, 1, unpublished)
    gemini = FakeGemini(found())

    def runs_read() -> int:
        before = len(gemini.requests)
        # The other calls have nothing to do with it.
        assert read(gemini, "--quarter", "2027Q3") == 0
        return len(gemini.requests) - before

    assert (runs_read(), runs_read()) == (1, 0)

    with psycopg.connect(earnings_database) as conn:
        if arrives == "release":
            store.save_announcement(conn, 1, announcement)
        else:
            store.save_transcript(conn, 1, previous_transcript, NOW)
        if read_since is not None:
            other = made_reading("2027Q3", model=read_since)
            store.save_reading(conn, 1, other, datetime.now(UTC))

    # The other text stays missing, which is no reason to read the call a third time.
    assert (runs_read(), runs_read()) == (1, 0)
    kept = readings(earnings_database)["2027Q3"]
    assert (kept.had_release, kept.had_previous_call) == (
        arrives == "release",
        arrives == "previous-call",
    )
    assert "outdated" not in capfd.readouterr().out


def test_a_call_is_read_again_without_being_named_when_its_missing_text_arrives(
    earnings_database, transcript, previous_transcript, announcement
):
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
        store.save_announcement(conn, 1, announcement)
        store.save_announcement(conn, 1, announced("2027Q2", datetime(2026, 8, 20, 21)))
    gemini = FakeGemini(found())
    assert read(gemini, "--quarter", "2027Q3") == 0
    # Its previous transcript is still asked for.
    assert read(gemini) == 0
    assert len(gemini.requests) == 1

    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, previous_transcript, NOW)
        store.save_transcript(conn, 1, no_transcript("2027Q1"), NOW)
        store.save_reading(conn, 1, made_reading("2027Q2"), NOW)

    assert read(gemini) == read(gemini) == 0
    assert len(gemini.requests) == 2
    assert readings(earnings_database)["2027Q3"].had_previous_call


@pytest.mark.parametrize("blank", ["", " \n", "\u00a0", "\u2003\n", "\x1f", "\u200b", "\ufeff"])
def test_a_release_without_text_never_causes_reading_again_and_again(
    blank, earnings_database, transcript, announcement
):
    """Whatever counts as blank, choosing the reading and making it must agree on it."""
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
        store.save_announcement(conn, 1, announcement.model_copy(update={"release_text": blank}))
    gemini = FakeGemini(found())

    for _ in range(3):
        assert read(gemini, "--quarter", "2027Q3") == 0

    assert len(gemini.requests) == 1
    if blank in ("", " \n"):
        assert not readings(earnings_database)["2027Q3"].had_release


def test_a_call_read_again_keeps_every_reading(stored_call):
    other = made_reading("2027Q3", model="other-model")
    with psycopg.connect(stored_call) as conn:
        store.save_reading(conn, 1, other, NOW)

    assert read(FakeGemini(found()), "--redo") == 0

    with psycopg.connect(stored_call) as conn:
        made = store.call_reading_log(conn)["NVDA", "2027Q3"]
    assert [each.reading and each.reading.model for each in made] == ["other-model", DEFAULT_MODEL]


def test_a_database_from_before_the_log_is_brought_up_to_date_before_anything_is_paid(
    read_before, capfd
):
    with psycopg.connect(read_before) as conn:
        as_before_the_logs(conn)
        conn.execute("DELETE FROM earnings.readings WHERE fiscal_quarter = '2027Q3'")
    gemini = FakeGemini(found())

    assert read(gemini, "--dry-run") == 2
    assert "run `uv run signals-update` first" in capfd.readouterr().err
    assert read(gemini) == 0

    assert len(gemini.requests) == 1
    assert sorted(readings(read_before)) == ["2027Q1", "2027Q2", "2027Q3"]


@pytest.mark.parametrize("refused", ["schema", "releases"])
def test_a_database_that_refuses_is_one_line(refused, three_calls, monkeypatch, capfd):
    """Without the schema nothing is paid for; without the releases the calls are read all the
    same."""

    def refuse(*args, **options):
        raise psycopg.errors.InsufficientPrivilege("permission denied\nDETAIL: more")

    gemini, releases = FakeGemini(found()), FakeGemini(figures())
    where, name = {
        "schema": (store, "apply_schema"),
        "releases": (reading_module, "chosen_release_readings"),
    }[refused]
    with monkeypatch.context() as patched:
        patched.setattr(where, name, refuse)
        assert read_with_releases(gemini, releases) == 1

    stops = refused == "schema"
    what = (
        "the database could not list the stored calls"
        if stops
        else ("the releases could not be listed")
    )
    assert error_lines(capfd) == [f"signals-read: {what} (permission denied)"]
    assert (len(gemini.requests), releases.requests) == (0 if stops else 3, [])
    assert len(readings(three_calls)) == (0 if stops else 3)


# One million input tokens and the 3,600 output tokens measured for a call.
@pytest.mark.parametrize(
    ("model", "today", "cost"),
    [
        ("gemini-3.8-flash", date(2026, 12, 31), "about USD 0.76 (an estimate, at the prices"),
        ("gemini-3.8-flash", date(2027, 1, 1), "about USD 1.53 (an estimate, at the prices"),
        ("gemini-new", None, "cost unknown, since the price of gemini-new is not known"),
    ],
)
def test_a_dry_run_estimates_the_models_cost_and_asks_nothing(
    model, today, cost, stored_call, capfd, monkeypatch
):
    monkeypatch.setenv("SIGNALS_MODEL", model)
    monkeypatch.setattr(reading_module, "reading_instructions", lambda: "x" * 4_000_000)
    gemini = FakeGemini(found())

    assert read(gemini, "--dry-run", today=today) == 0

    out = capfd.readouterr().out
    assert gemini.requests == []
    assert set(readings(stored_call)) == {"2027Q2"}
    assert "Would read 1 call, 0 without the previous call and 0 without the release." in out
    assert "About 1,000,1" in out
    assert cost in out
    assert ("USD" in out) == ("USD" in cost)


@pytest.mark.parametrize(
    ("model", "cost"), [("gemini-3.8-flash", "about USD 0."), ("gemini-new", "cost unknown, ")]
)
def test_a_run_prints_the_cost_of_the_model_it_used(model, cost, stored_call, capfd, monkeypatch):
    monkeypatch.setenv("SIGNALS_MODEL", model)

    assert read(FakeGemini(found())) == 0

    out = capfd.readouterr().out
    assert cost in out
    assert model in out


# Running


def test_calls_are_read_a_few_at_a_time(three_calls):
    gemini = FakeGemini(found())

    assert read(gemini, "--concurrency", "2") == 0

    assert gemini.most_in_flight == 2
    assert len(readings(three_calls)) == 3


def test_each_reading_is_committed_before_the_next_call_is_read(three_calls):
    gemini = FakeGemini(found())
    stored_at_request: list[int] = []

    async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        # From another connection, which sees only what is committed.
        stored_at_request.append(len(readings(three_calls)))
        return await gemini.respond(messages, info)

    with reader.override(model=FunctionModel(respond)):
        assert main(["--concurrency", "1"]) == 0

    assert stored_at_request == [0, 1, 2]


@pytest.mark.parametrize(
    ("error", "reason", "retries"),
    [
        (
            ModelHTTPError(429, "gemini", {"error": {"message": "Quota.\nMore"}}),
            "HTTP 429: Quota.",
            3,
        ),
        (ModelHTTPError(503, "gemini", "overloaded"), "HTTP 503: overloaded", 3),
        (ModelConnectionError("gemini", "refused"), "refused", 3),
        (TransportError("no route"), "authentication with the service account failed", 3),
        (RefreshError("invalid_grant"), "authentication with the service account failed", 0),
        (ModelHTTPError(403, "gemini", "forbidden"), "HTTP 403: forbidden", 0),
        (ModelHTTPError(404, "gemini", "no such model"), "HTTP 404: no such model", 0),
    ],
    ids=["rate-limit", "outage", "connection", "auth-connection", "auth", "forbidden", "model"],
)
def test_a_model_outage_stops_the_run_and_keeps_what_was_read(
    error, reason, retries, three_calls, capfd
):
    gemini = FakeGemini(found(), error)
    waits: list[float] = []

    assert read(gemini, "--concurrency", "1", waits=waits) == 1

    captured = capfd.readouterr()
    [line] = captured.err.splitlines()
    assert line.startswith("signals-read: NVDA 2027Q2: ")
    assert reason in line
    assert "The run stopped" in line
    assert set(readings(three_calls)) == {"2027Q3"}
    assert len(gemini.requests) == 2 + retries
    assert len(waits) == retries
    # Each wait is at least twice the one before without jitter, and over a minute in all.
    assert all(10 * 2**i <= wait <= 15 * 2**i for i, wait in enumerate(waits))
    assert "Read 1 of 3 calls, 1 failed, 1 not started." in captured.out


def test_an_outage_that_passes_costs_only_a_wait(three_calls, capfd):
    outage = ModelHTTPError(503, "gemini", "overloaded")
    waits: list[float] = []

    assert read(FakeGemini(outage, outage, found()), "--concurrency", "1", waits=waits) == 0

    assert len(waits) == 2
    assert len(readings(three_calls)) == 3
    assert error_lines(capfd) == []


@pytest.mark.parametrize(
    "error",
    [ModelHTTPError(400, "gemini", "too long"), ModelAPIError("gemini", "odd answer")],
    ids=["bad-request", "other"],
)
def test_a_refused_call_fails_alone(error, three_calls, capfd):
    waits: list[float] = []

    assert read(FakeGemini(error, found()), "--concurrency", "1", waits=waits) == 1

    [line] = error_lines(capfd)
    assert line.startswith("signals-read: NVDA 2027Q3: the model request failed (")
    assert "stopped" not in line
    assert waits == []
    assert set(readings(three_calls)) == {"2027Q1", "2027Q2"}


def add_an_older_call(database: str) -> None:
    with psycopg.connect(database) as conn:
        store.save_transcript(conn, 1, call("2026Q4", "Call of 2026Q4."), NOW)
        store.save_transcript(conn, 1, no_transcript("2026Q3"), NOW)
        store.save_announcement(conn, 1, announced("2026Q4", datetime(2026, 7, 1, 21)))


def test_three_failed_calls_in_a_row_stop_the_run(three_calls, capfd):
    add_an_older_call(three_calls)
    gemini = FakeGemini(ModelHTTPError(400, "gemini", "bad request"))

    assert read(gemini, "--concurrency", "1") == 1

    captured = capfd.readouterr()
    assert len(gemini.requests) == 3
    assert captured.err.splitlines()[3:] == [
        "signals-read: 3 calls in a row were refused. The run stopped; "
        "the readings made so far are kept."
    ]
    assert "3 failed, 1 not started." in captured.out


def test_calls_with_refused_answers_never_keep_a_run_from_the_older_ones(three_calls, capfd):
    add_an_older_call(three_calls)
    invented = found(signal("Something nobody said on this call."))

    assert read(FakeGemini(*[invented] * 9, found()), "--concurrency", "1") == 1

    captured = capfd.readouterr()
    assert set(readings(three_calls)) == {"2026Q4"}
    assert len(captured.err.splitlines()) == 3
    assert captured.out.splitlines()[-1] == (
        "3 calls failed; the next run tries them again, and pays for them again."
    )


def test_a_reading_between_failures_keeps_the_run_going(three_calls, capfd):
    add_an_older_call(three_calls)
    bad = ModelHTTPError(400, "gemini", "bad request")

    assert read(FakeGemini(bad, bad, found(), bad), "--concurrency", "1") == 1

    assert set(readings(three_calls)) == {"2027Q1"}
    assert "in a row" not in capfd.readouterr().err


def test_an_unexpected_error_is_one_line(three_calls, capfd):
    assert read(FakeGemini(KeyError("surprise"))) == 1

    [line] = error_lines(capfd)
    assert "unexpected KeyError ('surprise')" in line


def test_calls_that_fail_together_give_one_line(three_calls, capfd):
    assert read(FakeGemini(ModelHTTPError(503, "gemini", "overloaded"))) == 1

    assert len(error_lines(capfd)) == 1


def test_a_reading_the_database_refuses_stops_the_run(three_calls, capfd):
    with psycopg.connect(three_calls) as conn:
        conn.execute("ALTER TABLE earnings.call_reading_log ADD CHECK (fiscal_quarter <> '2027Q3')")
    gemini = FakeGemini(found())

    assert read(gemini, "--concurrency", "1") == 1

    [line] = error_lines(capfd)
    assert line.startswith("signals-read: NVDA 2027Q3: the database refused its reading (")
    assert len(gemini.requests) == 1


# Writing to a file, to compare models


def test_output_writes_the_same_calls_to_a_file_and_stores_nothing(
    three_calls, tmp_path, monkeypatch
):
    read(FakeGemini(found()), "--limit", "1")
    before = readings(three_calls)
    monkeypatch.setenv("SIGNALS_MODEL", "other-model")
    file = tmp_path / "local" / "other.yaml"

    assert read(FakeGemini(found()), "--limit", "2", "--output", str(file)) == 0

    written = [CallReading.model_validate(raw) for raw in yaml.safe_load(file.read_text())]
    assert [r.fiscal_quarter for r in written] == ["2027Q2", "2027Q3"]
    assert {r.model for r in written} == {"other-model"}
    assert readings(three_calls) == before


def test_output_judges_an_unchecked_transcript_before_it_reads_it(three_calls, tmp_path):
    with psycopg.connect(three_calls) as conn:
        # As a version from before the rule stores one.
        conn.execute(
            "UPDATE earnings.transcripts SET turns = %s WHERE fiscal_quarter = '2027Q3'",
            (Jsonb([{"speaker": "", "title": "", "text": OTHER_CALL}]),),
        )
    gemini = FakeGemini(found())

    assert read(gemini, "--output", str(tmp_path / "local" / "out.yaml")) == 0

    assert gemini.requests
    assert not any(OTHER_CALL in request for request in gemini.requests)


def test_output_never_replaces_a_file(three_calls, tmp_path, capfd):
    file = tmp_path / "local" / "labels.yaml"
    file.parent.mkdir()
    file.write_text("precious")
    gemini = FakeGemini(found())

    assert read(gemini, "--output", str(file)) == 2

    assert error_lines(capfd) == [f"signals-read: {file} already exists; name a new file"]
    assert file.read_text() == "precious"
    assert gemini.requests == []


@pytest.mark.parametrize("path", ["other.yaml", "local/../other.yaml", "local", "/tmp/other.yaml"])
def test_output_outside_local_is_refused(path, three_calls, tmp_path, capfd):
    gemini = FakeGemini(found())

    assert read(gemini, "--output", path) == 2

    assert error_lines(capfd) == [
        "signals-read: --output must name a file in local/, which git ignores"
    ]
    assert gemini.requests == []


def test_an_output_that_cannot_be_written_fails_before_any_request(three_calls, tmp_path, capfd):
    (tmp_path / "local").write_text("a file where the folder should be")
    gemini = FakeGemini(found())

    assert read(gemini, "--output", str(tmp_path / "local" / "sub" / "other.yaml")) == 2

    [line] = error_lines(capfd)
    assert line.startswith("signals-read: cannot write ")
    assert gemini.requests == []


# Setup


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["NV1DA"], "'NV1DA' is not a ticker"),
        (["--quarter", "Q3"], "'Q3' is not a fiscal quarter like 2027Q3"),
        (["--limit", "0"], "--limit must be at least 1"),
        (["--concurrency", "0"], "--concurrency must be at least 1"),
    ],
)
def test_a_bad_argument_is_one_line(argv, expected, capfd):
    assert read(FakeGemini(found()), *argv) == 2
    assert error_lines(capfd) == [f"signals-read: {expected}"]


@pytest.mark.parametrize("key", [None, "", " "], ids=["unset", "empty", "blank"])
def test_missing_credentials_are_one_line(key, monkeypatch, capfd):
    if key is None:
        monkeypatch.delenv("GOOGLE_API_KEY")
    else:
        monkeypatch.setenv("GOOGLE_API_KEY", key)

    assert read(FakeGemini(found())) == 2

    [line] = error_lines(capfd)
    assert line.startswith("signals-read: GOOGLE_API_KEY is not set")


def test_a_model_name_with_a_provider_is_refused(monkeypatch, capfd):
    monkeypatch.setenv("SIGNALS_MODEL", "google:gemini-signals")

    assert read(FakeGemini(found())) == 2

    [line] = error_lines(capfd)
    assert line.startswith("signals-read: SIGNALS_MODEL must be a model name without a provider")


def test_an_unreadable_service_account_key_is_one_line(stored_call, monkeypatch, tmp_path, capfd):
    key = tmp_path / "key.json"
    key.write_text("not json")
    monkeypatch.setenv("STOCK_AGENT_MODEL", "google-cloud:gemini-agent")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(key))

    assert read(FakeGemini(found())) == 2

    [line] = error_lines(capfd)
    assert "is not a valid service account key" in line


@pytest.mark.parametrize("cloud", [False, True], ids=["api-key", "service-account"])
def test_the_signals_model_is_asked_through_the_agents_provider(
    cloud, stored_call, monkeypatch, service_account_file
):
    if cloud:
        monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(service_account_file))
    monkeypatch.setenv("STOCK_AGENT_MODEL", f"google{'-cloud' if cloud else ''}:gemini-agent")
    monkeypatch.setenv("SIGNALS_MODEL", "gemini-signals")
    built = []

    make_run = reading_module.CallRun

    def recorded(*args, **options):
        run = make_run(*args, **options)
        built.append(run.model)
        return run

    monkeypatch.setattr(reading_module, "CallRun", recorded)

    assert read(FakeGemini(found())) == 0

    [model] = built
    assert model.model_name == "gemini-signals"
    assert model.system == ("google-cloud" if cloud else "google")
    assert readings(stored_call)["2027Q3"].model == "gemini-signals"


def test_an_unreachable_database_is_one_line(monkeypatch, capfd):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@127.0.0.1:1/stock")

    assert read(FakeGemini(found())) == 2

    [line] = error_lines(capfd)
    assert line.startswith("signals-read: cannot connect to the database")
    assert "secret" not in line


def test_a_database_without_calls_is_one_line(empty_database, capfd):
    assert read(FakeGemini(found())) == 2
    [line] = error_lines(capfd)
    assert line == (
        "signals-read: the earnings tables do not exist yet; "
        "run `uv run signals-ingest-announcements` first"
    )


def test_without_announcements_the_user_is_sent_to_ingest_them_first(
    earnings_database, transcript, capfd
):
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)

    assert read(FakeGemini(found())) == 1
    assert error_lines(capfd) == [
        "signals-read: no announcements are stored yet; "
        "run `uv run signals-ingest-announcements` first"
    ]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (
            'UPDATE earnings.transcripts SET turns = \'[{"words": "Secret"}]\' '
            "WHERE fiscal_quarter = '2027Q3'",
            "the 2027Q3 transcript of NVDA is stored in an older format; delete its row in "
            "earnings.transcripts, then run `uv run signals-ingest-calls NVDA`",
        ),
        (
            "UPDATE earnings.announcements SET fiscal_quarter = 'Q2' "
            "WHERE fiscal_quarter = '2027Q2'",
            "a call is stored under a quarter this version cannot read; delete the rows of "
            "earnings.announcements and earnings.transcripts whose fiscal_quarter is not like "
            "2027Q3, then run `uv run signals-ingest-announcements`",
        ),
    ],
    ids=["transcript", "announcement"],
)
def test_a_text_stored_in_an_older_shape_is_one_line_before_any_request(
    change, expected, three_calls, capfd
):
    with psycopg.connect(three_calls) as conn:
        conn.execute(change)
    gemini = FakeGemini(found())

    assert read(gemini) == 1

    assert error_lines(capfd) == [f"signals-read: {expected}"]
    assert gemini.requests == []


def test_a_database_that_cannot_be_read_is_one_line(earnings_database, capfd):
    with psycopg.connect(earnings_database) as conn:
        conn.execute("ALTER TABLE earnings.transcripts RENAME turns TO words")

    assert read(FakeGemini(found())) == 1

    [line] = error_lines(capfd)
    assert line.startswith("signals-read: the database could not list the stored calls (")


# Tracing


@pytest.fixture
def langfuse_keys(monkeypatch):
    # A fresh public key per test: the SDK keeps one client per public key for the process.
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", f"pk-lf-test-{uuid.uuid4()}")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")


EXPLANATION = "Orders slipped, says management."
INVENTED = "Three customers cancelled everything."
# Words of every text the model was given and of everything it answered.
CONTENT = [
    "Two large customers",
    "Thank you for joining",
    "Orders are on schedule",
    "Chipco reports",
    "Orders slipped",
    "Three customers",
    "You read one earnings call",
]


@pytest.mark.parametrize(
    ("answers", "exit_code"),
    [
        ([found(signal(explanation=EXPLANATION))], 0),
        ([found(signal(INVENTED)), found(signal(explanation=EXPLANATION))], 0),
        ([found(signal(INVENTED))], 1),
        ([ModelHTTPError(400, "gemini", {"error": {"message": DELAY_QUOTE}})], 1),
    ],
    ids=["read", "corrected", "rejected", "error-that-quotes-the-call"],
)
def test_a_trace_holds_names_tokens_and_ids_but_no_word_of_what_was_read(
    answers, exit_code, stored_call, langfuse_keys
):
    exporter = InMemorySpanExporter()

    assert read(FakeGemini(*answers), exporter=exporter) == exit_code

    spans = exporter.get_finished_spans()
    # Attributes, events, status, links and resource: everything a span carries.
    sent = "\n".join(span.to_json() for span in spans)
    assert [words for words in CONTENT if words in sent] == []
    [root] = [span for span in spans if span.parent is None]
    assert root.name == "signals-read"
    assert root.attributes is not None
    assert root.attributes["langfuse.trace.metadata.ticker"] == '"NVDA"'
    assert root.attributes["langfuse.trace.metadata.fiscal_quarter"] == '"2027Q3"'
    chats = [span for span in spans if span.name.startswith("chat ")]
    assert chats
    if exit_code == 0:
        assert all("gen_ai.usage.input_tokens" in (span.attributes or {}) for span in chats)


def test_each_call_has_a_trace_of_its_own(three_calls, langfuse_keys):
    exporter = InMemorySpanExporter()

    assert read(FakeGemini(found()), exporter=exporter) == 0

    contexts = [span.get_span_context() for span in exporter.get_finished_spans()]
    assert len({context.trace_id for context in contexts if context is not None}) == 3


def test_with_one_langfuse_key_the_calls_are_read_untraced(stored_call, monkeypatch, capfd):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")

    assert read(FakeGemini(found())) == 0

    assert error_lines(capfd) == [
        "signals-read: LANGFUSE_SECRET_KEY is not set, so this run is not traced"
    ]


def test_an_unreachable_langfuse_costs_one_line(stored_call, langfuse_keys, monkeypatch, capfd):
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://127.0.0.1:1")

    assert read(FakeGemini(found())) == 0

    assert error_lines(capfd) == [
        "signals-read: some traces were not sent to Langfuse; the readings are unaffected"
    ]
    assert "2027Q3" in readings(stored_call)


# Release Readings, which only `signals-update` asks for


def read_with_releases(
    gemini: FakeGemini,
    releases: FakeGemini,
    *,
    exporter: InMemorySpanExporter | None = None,
    today: date | None = None,
    limit: int | None = None,
    dry_run: bool = False,
    estimate_first: bool = False,
    concurrency: int = 3,
) -> int:
    async def sleep(seconds: float) -> None: ...

    with (
        reader.override(model=FunctionModel(gemini.respond)),
        release_reader.override(model=FunctionModel(releases.respond)),
    ):
        return read_stored_calls(
            TracedReadingSettings(),
            with_releases=True,
            limit=limit,
            dry_run=dry_run,
            estimate_first=estimate_first,
            concurrency=concurrency,
            span_exporter=exporter,
            sleep=sleep,
            clock=lambda: NOW,
            today=today,
        )


NEXT_QUARTER = outlook(
    revenue=money(OUTLOOK_QUOTE, "100 million dollars"), eps_gaap=None, eps_non_gaap=None
)


def release_readings(database: str) -> dict[str, ReleaseReading | None]:
    with psycopg.connect(database) as conn:
        chosen = chosen_release_readings(conn, ["NVDA"])
    return {quarter: c.reading for (_, quarter), c in chosen.items()}


def made_release_reading(quarter: str, **changes) -> ReleaseReading:
    return ReleaseReading.model_validate(
        {
            "ticker": "NVDA",
            "fiscal_quarter": quarter,
            "gives_outlook": False,
            "model": DEFAULT_MODEL,
            "instructions_hash": release_instructions_hash(),
            "release_accession": "0000000001-26-000001",
            "read_at": NOW - timedelta(days=1),
        }
        | changes
    )


def quarters_asked(gemini: FakeGemini) -> list[str]:
    """The quarter each release in the prompts reports."""
    return [prompt.split("the release reports: ")[1][:6] for prompt in gemini.requests]


@pytest.fixture
def read_before(three_calls) -> str:
    """Three calls with a Call Reading each, stored before there were Release Readings."""
    with psycopg.connect(three_calls) as conn:
        for quarter in ("2027Q1", "2027Q2", "2027Q3"):
            store.save_reading(conn, 1, made_reading(quarter), NOW)
    return three_calls


def test_a_release_is_read_with_its_call(stored_call, capfd):
    gemini, releases = FakeGemini(found()), FakeGemini(figures(next_quarter=NEXT_QUARTER))

    assert read_with_releases(gemini, releases) == 0

    assert len(gemini.requests) == 1
    [prompt] = releases.requests
    assert OUTLOOK_QUOTE in prompt
    assert DELAY_QUOTE not in prompt
    reading = release_readings(stored_call)["2027Q3"]
    assert reading is not None
    # "Next quarter" names no period that code could check.
    assert reading.model == DEFAULT_MODEL
    assert reading.instructions_hash == release_instructions_hash()
    assert (reading.release_accession, reading.read_at) == ("0000000001-26-000001", NOW)
    out = capfd.readouterr().out
    assert "Read 1 of 1 call, 0 failed, 0 not started." in out
    assert "Read 1 of 1 release, 0 failed, 0 not started." in out


def test_the_line_of_a_release_names_what_was_found_and_refused_but_no_word_of_it(
    three_calls, capfd
):
    sentence = "Revenue for the third quarter of fiscal 2027 was $480 million."
    release = announced("2027Q3", datetime(2026, 10, 1, 21)).model_copy(
        update={"release_text": sentence}
    )
    with psycopg.connect(three_calls) as conn:
        store.save_announcement(conn, 1, release)
    answer = figures(
        revenue=money(sentence, "$480 million"), eps_gaap={"quote": "EPS was $9", "figure": "$9"}
    )

    assert read_with_releases(FakeGemini(found()), FakeGemini(answer), limit=1) == 0

    out = capfd.readouterr().out
    assert "NVDA 2027Q3 release: no outlook, revenue; refused eps_gaap\n" in out
    assert "480" not in out


def test_calls_read_before_get_one_release_reading_and_no_second(read_before, capfd):
    gemini, releases = FakeGemini(found()), FakeGemini(figures())

    assert read_with_releases(gemini, releases) == 0

    assert gemini.requests == []
    assert sorted(quarters_asked(releases)) == ["2027Q1", "2027Q2", "2027Q3"]
    assert sorted(release_readings(read_before)) == ["2027Q1", "2027Q2", "2027Q3"]
    releases.requests.clear()
    capfd.readouterr()

    assert read_with_releases(gemini, releases) == 0

    assert gemini.requests == releases.requests == []
    assert "No calls to read.\nNo releases to read.\n" in capfd.readouterr().out


@pytest.mark.parametrize(
    "changes",
    [
        {"model": "gemini-other"},
        {"instructions_hash": "other"},
        {"release_accession": "0000000001-26-000099"},
    ],
    ids=["model", "instructions", "release"],
)
def test_an_outdated_release_reading_is_made_again(read_before, changes):
    with psycopg.connect(read_before) as conn:
        for quarter in ("2027Q1", "2027Q2", "2027Q3"):
            change = changes if quarter == "2027Q2" else {}
            store.save_release_reading(conn, 1, made_release_reading(quarter, **change))
    releases = FakeGemini(figures())

    assert read_with_releases(FakeGemini(found()), releases) == 0

    assert quarters_asked(releases) == ["2027Q2"]
    # With the model's whole answer, for `signals-replay-releases`.
    assert release_readings(read_before)["2027Q2"] == made_release_reading(
        "2027Q2", read_at=NOW, answer=figures()
    )


def test_a_release_reading_of_an_older_format_is_made_again(read_before):
    with psycopg.connect(read_before) as conn:
        for quarter in ("2027Q1", "2027Q2", "2027Q3"):
            store.save_release_reading(conn, 1, made_release_reading(quarter))
        change_log(
            conn,
            "UPDATE earnings.release_reading_log SET reading = '{}'"
            " WHERE fiscal_quarter = '2027Q1'",
        )
    releases = FakeGemini(figures())

    assert read_with_releases(FakeGemini(found()), releases) == 0

    assert quarters_asked(releases) == ["2027Q1"]


def test_a_call_without_a_release_gets_no_release_reading(three_calls):
    with psycopg.connect(three_calls) as conn:
        conn.execute("UPDATE earnings.announcements SET release_text = ''")
    gemini, releases = FakeGemini(found()), FakeGemini(figures())

    assert read_with_releases(gemini, releases) == 0

    assert (len(gemini.requests), releases.requests) == (3, [])


def test_the_limit_counts_a_call_with_its_release_as_one_and_new_calls_first(three_calls):
    with psycopg.connect(three_calls) as conn:
        for quarter in ("2027Q2", "2027Q3"):
            store.save_reading(conn, 1, made_reading(quarter), NOW)
    gemini, releases = FakeGemini(found()), FakeGemini(figures())

    assert read_with_releases(gemini, releases, limit=2) == 0

    # The only call to read, then the newest of the two read before.
    assert len(gemini.requests) == 1
    assert sorted(quarters_asked(releases)) == ["2027Q1", "2027Q3"]

    releases.requests.clear()
    assert read_with_releases(gemini, releases, limit=1) == 0
    assert quarters_asked(releases) == ["2027Q2"]


def test_the_estimate_covers_calls_and_releases(three_calls, capfd):
    with psycopg.connect(three_calls) as conn:
        store.save_reading(conn, 1, made_reading("2027Q1"), NOW)
        conn.execute("UPDATE earnings.announcements SET release_text = repeat('word ', 80000)")
    gemini, releases = FakeGemini(found()), FakeGemini(figures())

    assert read_with_releases(gemini, releases, dry_run=True, today=date(2026, 12, 25)) == 0

    assert gemini.requests == releases.requests == []
    assert release_readings(three_calls) == {}
    out = capfd.readouterr().out
    assert "Would read 2 calls" in out
    assert "Would read 3 releases.\n" in out
    costs = [
        float(line.split("about USD ")[1].split(" ")[0])
        for line in out.splitlines()
        if "about USD" in line
    ]
    # 100,000 tokens a text at USD 0.75 per million, with the instructions and the answers.
    calls, of_releases, together = costs
    assert 0.15 < calls < 0.20
    assert 0.22 < of_releases < 0.27
    assert together == pytest.approx(calls + of_releases, abs=0.011)
    assert "Calls and releases together: about USD" in out


def test_the_cost_of_releases_is_known_before_the_first_one_is_read(read_before, capfd):
    assert read_with_releases(FakeGemini(found()), FakeGemini(figures()), estimate_first=True) == 0

    out = capfd.readouterr().out
    assert out.index("Reading 3 releases.") < out.index("NVDA 2027Q3 release: ")
    assert "Reading 0 calls" not in out


def test_a_dry_run_without_the_table_of_release_readings_still_estimates(three_calls, capfd):
    with psycopg.connect(three_calls) as conn:
        conn.execute("DROP TABLE earnings.release_reading_log")
    gemini, releases = FakeGemini(found()), FakeGemini(figures())

    assert read_with_releases(gemini, releases, dry_run=True) in (0, 1)

    assert gemini.requests == releases.requests == []
    assert "Would read 3 calls" in capfd.readouterr().out


@pytest.mark.parametrize(
    ("error", "asked"),
    [(ModelHTTPError(400, "gemini"), 3), (ModelHTTPError(403, "gemini"), 3)],
    ids=["refused", "stops-the-run"],
)
def test_failing_releases_cost_no_call_reading(three_calls, capfd, error, asked):
    gemini, releases = FakeGemini(found()), FakeGemini(error)

    assert read_with_releases(gemini, releases) == 1

    assert len(readings(three_calls)) == asked
    assert release_readings(three_calls) == {}
    captured = capfd.readouterr()
    assert "Read 3 of 3 calls, 0 failed" in captured.out
    assert "Read 0 of 3 releases" in captured.out
    assert "NVDA 2027Q3 release: " in captured.err


@pytest.mark.parametrize(
    "error",
    [ModelHTTPError(400, "gemini"), ModelHTTPError(403, "gemini")],
    ids=["refused", "stops-the-run"],
)
def test_failing_calls_cost_no_release_reading(three_calls, capfd, error):
    gemini, releases = FakeGemini(error), FakeGemini(figures())

    assert read_with_releases(gemini, releases) == 1

    assert readings(three_calls) == {}
    assert len(release_readings(three_calls)) == 3
    assert "Read 3 of 3 releases, 0 failed" in capfd.readouterr().out

    # The next run reads the calls alone.
    releases.requests.clear()
    assert read_with_releases(FakeGemini(found()), releases) == 0
    assert (len(readings(three_calls)), releases.requests) == (3, [])


# The newest releases of Companies expected to announce soon, whose calls may be unread


def announce_a_year(
    database: str, ticker: str, cik: int, days_until: int, *, newest: str = "Made up."
) -> None:
    """Four quarters of a Company, 2025Q4 to 2026Q3 without a transcript, that put its next
    announcement `days_until` days after NOW; `newest` is the text of the last release."""
    first = NOW + timedelta(days=days_until - 364)
    with psycopg.connect(database) as conn:
        store.add_company(conn, Company(cik=cik, ticker=ticker, name=f"{ticker} (made up)"))
        for number, quarter in enumerate(["2025Q4", "2026Q1", "2026Q2", "2026Q3"]):
            update = {
                "ticker": ticker,
                "accession_number": f"{cik}-{quarter}",
                "release_text": newest if quarter == "2026Q3" else "Made up.",
            }
            release = announced(quarter, first + timedelta(weeks=13 * number))
            store.save_announcement(conn, cik, release.model_copy(update=update))


def releases_asked(gemini: FakeGemini) -> list[str]:
    """The Company and quarter of each release asked for, in order."""
    companies = [prompt.split("Company: ")[1].split(".")[0] for prompt in gemini.requests]
    return [f"{c} {q}" for c, q in zip(companies, quarters_asked(gemini), strict=True)]


def test_the_newest_releases_of_expected_companies_are_read_the_soonest_first(read_before, capfd):
    for cik, (ticker, days_until) in enumerate(
        {"INTC": 22, "MU": 21, "OKLO": 3, "AMD": -14, "TXN": -15}.items(), start=2
    ):
        announce_a_year(read_before, ticker, cik, days_until)
    gemini, releases = FakeGemini(found()), FakeGemini(figures())

    assert read_with_releases(gemini, releases, concurrency=1) == 0

    assert gemini.requests == []
    assert releases_asked(releases) == [
        "AMD 2026Q3",
        "OKLO 2026Q3",
        "MU 2026Q3",
        # Then one release back of each, and only then those of the calls read before.
        "AMD 2026Q2",
        "OKLO 2026Q2",
        "MU 2026Q2",
        "NVDA 2027Q3",
        "NVDA 2027Q2",
        "NVDA 2027Q1",
    ]
    releases.requests.clear()

    assert read_with_releases(gemini, releases) == 0
    assert releases.requests == []


def test_the_release_of_a_chosen_call_comes_before_those_of_expected_companies(three_calls):
    announce_a_year(three_calls, "AMD", 2, 1)
    releases = FakeGemini(figures())

    assert read_with_releases(FakeGemini(found()), releases, concurrency=1) == 0

    assert releases_asked(releases)[-2:] == ["AMD 2026Q3", "AMD 2026Q2"]
    assert len(releases.requests) == 5


def test_an_expected_company_whose_newest_quarter_has_no_release_has_none_to_read(three_calls):
    announce_a_year(three_calls, "AMD", 2, 1, newest=" ")
    releases = FakeGemini(figures())

    assert read_with_releases(FakeGemini(found()), releases) == 0

    assert "AMD" not in " ".join(releases_asked(releases))


def store_calls(database: str, number: int, announced_at: datetime) -> None:
    """Complete calls of NVDA from 2027Q1 on, each announced an hour after the one before."""
    quarters = [f"{2027 + n // 4}Q{n % 4 + 1}" for n in range(number)]
    with psycopg.connect(database) as conn:
        store.save_transcript(conn, 1, no_transcript("2026Q4"), NOW)
        for hours, quarter in enumerate(quarters):
            store.save_transcript(conn, 1, call(quarter, f"Call of {quarter}."), NOW)
            at = announced_at + timedelta(hours=hours)
            store.save_announcement(conn, 1, announced(quarter, at))


@pytest.mark.parametrize(
    ("limit", "expected", "calls_read", "expected_read"),
    [
        # A third is kept for them, the newest release of each first.
        (6, 4, 4, ["AMD 2026Q3", "INTC 2026Q3"]),
        (6, 1, 4, ["AMD 2026Q3", "AMD 2026Q2"]),
        (9, 1, 7, ["AMD 2026Q3", "AMD 2026Q2"]),  # no more is kept than there are
        (6, 0, 6, []),
        (2, 4, 2, []),
        (None, 2, 8, ["AMD 2026Q3", "INTC 2026Q3", "AMD 2026Q2", "INTC 2026Q2"]),
    ],
)
def test_calls_that_are_too_late_leave_a_third_of_the_limit_to_expected_companies(
    earnings_database, limit, expected, calls_read, expected_read
):
    store_calls(earnings_database, 9 if limit == 9 else 8, NOW - timedelta(days=40))
    for cik, ticker in enumerate(["AMD", "INTC", "MU", "TXN"][:expected], start=2):
        announce_a_year(earnings_database, ticker, cik, cik)
    gemini, releases = FakeGemini(found()), FakeGemini(figures())

    assert read_with_releases(gemini, releases, limit=limit, concurrency=1) == 0

    assert len(gemini.requests) == calls_read
    others = [name for name in releases_asked(releases) if not name.startswith("NVDA")]
    assert others == expected_read
    assert len(releases.requests) == calls_read + len(expected_read)


def test_a_call_that_can_still_be_read_in_time_leaves_its_place_to_no_release(earnings_database):
    store_calls(earnings_database, 4, NOW - timedelta(hours=10))
    announce_a_year(earnings_database, "AMD", 2, 1)
    gemini, releases = FakeGemini(found()), FakeGemini(figures())

    assert read_with_releases(gemini, releases, limit=3) == 0

    assert len(gemini.requests) == 3
    assert "AMD 2026Q3" not in releases_asked(releases)


def test_calls_with_a_deadline_ahead_are_read_first_the_first_deadline_first(earnings_database):
    announced_at = {
        # Until the 28th's close: In Time, and to count for the Stopping Rule.
        "AMD": datetime(2026, 12, 24, 11),
        "INTC": datetime(2026, 12, 17, 22),
        # Until today's, In Time: no rule counts these two.
        "OKLO": datetime(2026, 12, 23, 22),
        "SMR": datetime(2026, 12, 23, 21, 30),
        # Until today's, to count.
        "TXN": datetime(2026, 12, 16, 22),
        # Until yesterday's.
        "MU": datetime(2026, 12, 15, 22),
        "ADI": datetime(2026, 12, 14, 22),
    }
    with psycopg.connect(earnings_database) as conn:
        for cik, (ticker, day) in enumerate(announced_at.items(), start=2):
            store.add_company(conn, Company(cik=cik, ticker=ticker, name=f"{ticker} (made up)"))
            release = announced("2026Q3", day).model_copy(update={"ticker": ticker})
            store.save_announcement(conn, cik, release)
            text = f"Call of {ticker}."
            store.save_transcript(conn, cik, call("2026Q3", text, ticker=ticker), NOW)
    gemini = FakeGemini(found())

    assert read_with_releases(gemini, FakeGemini(figures()), concurrency=1) == 0

    read_in_order = [prompt.split("Call of ")[1].split(".")[0] for prompt in gemini.requests]
    assert read_in_order == ["TXN", "OKLO", "SMR", "AMD", "INTC", "MU", "ADI"]


def test_an_added_companys_releases_before_the_newest_of_2026_are_not_read(earnings_database):
    """Its newest gives the outlook the first counted call is compared with; no result needs the
    one before."""
    announce_a_year(earnings_database, "MTSI", 2, 1)
    releases = FakeGemini(figures())

    assert read_with_releases(FakeGemini(found()), releases) == 0

    assert releases_asked(releases) == ["MTSI 2026Q3"]


def test_an_expected_companys_own_call_keeps_a_place_only_for_the_release_before(
    earnings_database,
):
    """Its own release is read with it, so nothing has to be kept for that one."""
    announce_a_year(earnings_database, "AMD", 2, 1)
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 2, call("2026Q3", "A call.", ticker="AMD"), NOW)
        store.save_transcript(
            conn, 2, Transcript(ticker="AMD", fiscal_quarter="2026Q2", turns=[]), NOW
        )
    store_calls(earnings_database, 3, NOW - timedelta(days=100))
    gemini, releases = FakeGemini(found()), FakeGemini(figures())

    assert read_with_releases(gemini, releases, limit=3) == 0

    assert len(gemini.requests) == 2
    assert len(releases.requests) == 3
    assert {"AMD 2026Q3", "AMD 2026Q2"} < set(releases_asked(releases))


def test_a_release_read_with_its_call_is_counted_once(earnings_database):
    for cik, ticker in enumerate(["AMD", "INTC", "MU"], start=2):
        announce_a_year(earnings_database, ticker, cik, cik)
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 2, call("2026Q3", "A call.", ticker="AMD"), NOW)
        none = Transcript(ticker="AMD", fiscal_quarter="2026Q2", turns=[])
        store.save_transcript(conn, 2, none, NOW)
    gemini, releases = FakeGemini(found()), FakeGemini(figures())

    assert read_with_releases(gemini, releases, limit=3) == 0

    assert len(gemini.requests) == 1
    assert sorted(releases_asked(releases)) == ["AMD 2026Q3", "INTC 2026Q3", "MU 2026Q3"]


def test_a_dry_run_says_how_many_releases_are_of_expected_companies(read_before, capfd):
    announce_a_year(read_before, "AMD", 2, 1)
    announce_a_year(read_before, "OKLO", 3, 30)
    gemini, releases = FakeGemini(found()), FakeGemini(figures())

    assert read_with_releases(gemini, releases, dry_run=True) == 0

    assert releases.requests == []
    out = capfd.readouterr().out
    assert (
        "Would read 5 releases, 1 of a Company expected to announce soon, 1 of the quarter before "
        "the newest of such a Company.\n"
    ) in out
    assert out.count("about USD") == 2

    announce_a_year(read_before, "INTC", 4, 2)
    assert read_with_releases(gemini, releases, dry_run=True, limit=1) == 0
    assert "Would read 1 release, 1 of a Company expected" in capfd.readouterr().out


@pytest.fixture
def validated_calls(earnings_database) -> str:
    """Two read calls with their own releases read, 2026Q2 and 2027Q1, each a quarter after one
    that no reading was made of: 2026Q1, from before the validation, and 2026Q4."""
    with psycopg.connect(earnings_database) as conn:
        for month, quarter in ((2, "2026Q1"), (5, "2026Q2"), (8, "2026Q4"), (11, "2027Q1")):
            store.save_announcement(conn, 1, announced(quarter, datetime(2026, month, 1, 21)))
        for quarter in ("2026Q2", "2027Q1"):
            store.save_transcript(conn, 1, call(quarter, "A call."), NOW)
            store.save_reading(conn, 1, made_reading(quarter), NOW)
            store.save_release_reading(conn, 1, made_release_reading(quarter))
    return earnings_database


def test_the_release_before_each_validated_call_is_read_once(validated_calls):
    gemini, releases = FakeGemini(found()), FakeGemini(figures())

    assert read_with_releases(gemini, releases, concurrency=1) == 0

    # The one of the newest call first; no call is read for it.
    assert (gemini.requests, quarters_asked(releases)) == ([], ["2026Q4", "2026Q1"])

    releases.requests.clear()
    assert read_with_releases(gemini, releases) == 0
    assert releases.requests == []


def test_a_release_given_up_that_a_validated_call_needs_is_named(validated_calls, capfd):
    for _ in range(2):
        assert read_with_releases(FakeGemini(found()), FakeGemini(CUT_OFF)) == 1
    capfd.readouterr()

    # Also when the limit leaves no room for it, and in a run that reads nothing.
    assert read_with_releases(FakeGemini(found()), FakeGemini(figures()), limit=0) == 0

    out = capfd.readouterr().out
    assert "2 releases not read again after 2 failures" in out
    assert "instructions change: NVDA 2026Q4, NVDA 2026Q1\n" in out


def test_the_releases_before_validated_calls_share_the_limit_and_those_left_are_said(
    validated_calls, capfd
):
    gemini, releases = FakeGemini(found()), FakeGemini(figures())

    assert read_with_releases(gemini, releases, limit=1, dry_run=True) == 0

    out = capfd.readouterr().out
    assert "Would read 1 release, 1 of the quarter before a validated call.\n" in out
    assert (
        "1 more release, 1 of the quarter before a validated call, waits for a later run, as "
        "--limit is 1: about USD 0.00 "
    ) in out

    assert read_with_releases(gemini, releases, limit=1) == 0
    assert quarters_asked(releases) == ["2026Q4"]
    assert "waits for a later run" in capfd.readouterr().out
    assert read_with_releases(gemini, releases, limit=1) == 0
    assert quarters_asked(releases) == ["2026Q4", "2026Q1"]
    assert "for a later run" not in capfd.readouterr().out


@pytest.mark.parametrize("lacks", ["group", "transcript", "date"])
def test_no_release_is_read_before_a_call_the_validation_cannot_count(
    earnings_database, monkeypatch, lacks
):
    if lacks == "group":
        monkeypatch.setattr("earnings_signals.reading.group_of", lambda _: Group.WATCH)
    day = datetime(2026, 3, 31, 21) if lacks == "date" else datetime(2026, 4, 1, 21)
    with psycopg.connect(earnings_database) as conn:
        store.save_announcement(conn, 1, announced("2026Q4", day - timedelta(days=90)))
        store.save_announcement(conn, 1, announced("2027Q1", day))
        if lacks != "transcript":
            store.save_transcript(conn, 1, call("2027Q1", "A call."), NOW)
            store.save_reading(conn, 1, made_reading("2027Q1"), NOW)
        store.save_release_reading(conn, 1, made_release_reading("2027Q1"))
    releases = FakeGemini(figures())

    assert read_with_releases(FakeGemini(found()), releases) == 0

    assert releases.requests == []


def test_an_expected_companys_release_that_failed_twice_is_left_alone(earnings_database, capfd):
    announce_a_year(earnings_database, "AMD", 2, 1)
    releases = FakeGemini(CUT_OFF)

    for code in (1, 1, 0):
        assert read_with_releases(FakeGemini(found()), releases) == code

    # Without the newest release the one before has nothing to be compared with.
    assert sorted(releases_asked(releases)) == ["AMD 2026Q2"] * 2 + ["AMD 2026Q3"] * 2
    assert "failures, until the release, the model or the instructions change: AMD 2026Q3" in (
        capfd.readouterr().out
    )


def test_a_release_before_that_failed_twice_is_not_paid_for_again(earnings_database, capfd):
    announce_a_year(earnings_database, "AMD", 2, 1)
    with psycopg.connect(earnings_database) as conn:
        for _ in range(2):
            store.add_release_failure(
                conn,
                2,
                "2026Q2",
                accession_number="2-2026Q2",
                model=DEFAULT_MODEL,
                instructions_hash=release_instructions_hash(),
            )
    releases = FakeGemini(figures())

    assert read_with_releases(FakeGemini(found()), releases) == 0

    assert releases_asked(releases) == ["AMD 2026Q3"]
    assert "instructions change: AMD 2026Q2\n" in capfd.readouterr().out


def test_the_release_before_is_read_once_the_newest_is(earnings_database):
    """A run without room for it leaves it to the next one, and never reads it twice."""
    announce_a_year(earnings_database, "AMD", 2, 1)
    asked = []
    for _ in range(3):
        releases = FakeGemini(figures())
        assert read_with_releases(FakeGemini(found()), releases, limit=1) == 0
        asked.append(releases_asked(releases))

    assert asked == [["AMD 2026Q3"], ["AMD 2026Q2"], []]


def test_with_a_quarter_missing_before_the_newest_no_older_release_is_read(earnings_database):
    announce_a_year(earnings_database, "AMD", 2, 1)
    with psycopg.connect(earnings_database) as conn:
        conn.execute("DELETE FROM earnings.announcements WHERE fiscal_quarter = '2026Q2'")
    releases = FakeGemini(figures())

    assert read_with_releases(FakeGemini(found()), releases) == 0

    assert releases_asked(releases) == ["AMD 2026Q3"]


# What Gemini sends when an answer reached the limit while the model was still thinking.
CUT_OFF = ModelResponse(parts=[], finish_reason="length")


def test_a_release_that_failed_twice_is_not_paid_for_again(read_before, capfd):
    releases = FakeGemini(CUT_OFF)
    for _ in range(2):
        releases.requests.clear()
        assert read_with_releases(FakeGemini(found()), releases) == 1
        # Cut off is a failure at once: no second request for the same answer.
        assert sorted(quarters_asked(releases)) == ["2027Q1", "2027Q2", "2027Q3"]
    capfd.readouterr()

    releases = FakeGemini(figures())
    assert read_with_releases(FakeGemini(found()), releases) == 0

    assert releases.requests == []
    assert (
        "3 releases not read again after 2 failures, until the release, the model or the "
        "instructions change: NVDA 2027Q3, NVDA 2027Q2, NVDA 2027Q1\n"
    ) in capfd.readouterr().out


@pytest.mark.parametrize(
    "changed", ["accession_number", "model", "instructions_hash"], ids=lambda name: name
)
def test_a_release_given_up_is_tried_again_after_a_change(read_before, changed):
    tried = {
        "accession_number": "0000000001-26-000001",
        "model": DEFAULT_MODEL,
        "instructions_hash": release_instructions_hash(),
    }
    with psycopg.connect(read_before) as conn:
        for quarter in ("2027Q1", "2027Q2", "2027Q3"):
            others = {changed: "other"} if quarter == "2027Q2" else {}
            for _ in range(2):
                store.add_release_failure(conn, 1, quarter, **(tried | others))
    releases = FakeGemini(CUT_OFF)

    assert read_with_releases(FakeGemini(found()), releases) == 1
    assert read_with_releases(FakeGemini(found()), releases) == 1
    assert read_with_releases(FakeGemini(found()), releases) == 0

    # Counted from one again.
    assert quarters_asked(releases) == ["2027Q2", "2027Q2"]


def test_a_failure_that_cost_nothing_is_not_counted(read_before):
    for _ in range(3):
        releases = FakeGemini(ModelHTTPError(400, "gemini"))
        assert read_with_releases(FakeGemini(found()), releases) == 1
        assert len(releases.requests) == 3


def test_an_unexpected_error_costs_only_its_own_release(read_before, capfd, monkeypatch):
    check = release_reader_module.checked_reading

    def fails_for_one(figures, announcement, *others):
        if announcement.fiscal_quarter == "2027Q3":
            raise ZeroDivisionError("oops")
        return check(figures, announcement, *others)

    monkeypatch.setattr(release_reader_module, "checked_reading", fails_for_one)
    releases = FakeGemini(figures())

    # The failing one is the newest, so it comes first.
    assert read_with_releases(FakeGemini(found()), releases, concurrency=1) == 1

    assert sorted(release_readings(read_before)) == ["2027Q1", "2027Q2"]
    captured = capfd.readouterr()
    assert "NVDA 2027Q3 release: unexpected ZeroDivisionError (oops)." in captured.err
    assert "Read 2 of 3 releases, 1 failed, 0 not started." in captured.out

    # Its answer was paid for, so it counts as a try.
    assert read_with_releases(FakeGemini(found()), releases) == 1
    assert read_with_releases(FakeGemini(found()), releases) == 0
    assert quarters_asked(releases)[3:] == ["2027Q3"]


def test_a_release_is_asked_for_with_little_thinking_and_a_limit(stored_call):
    asked: list[AgentInfo] = []
    releases = FakeGemini(figures())

    def respond(messages, info: AgentInfo):
        asked.append(info)
        return releases.respond(messages, info)

    with (
        reader.override(model=FunctionModel(FakeGemini(found()).respond)),
        release_reader.override(model=FunctionModel(respond)),
    ):
        assert (
            read_stored_calls(TracedReadingSettings(), with_releases=True, clock=lambda: NOW) == 0
        )

    [info] = asked
    assert info.model_settings is not None
    assert release_reader_module.SETTINGS.get("thinking") == "low"
    assert info.model_settings.get("max_tokens") == release_reader_module.MAX_OUTPUT_TOKENS


def test_signals_read_makes_no_release_reading(three_calls, monkeypatch):
    releases = FakeGemini(figures())

    with release_reader.override(model=FunctionModel(releases.respond)):
        assert read(FakeGemini(found())) == 0

    assert releases.requests == []
    assert release_readings(three_calls) == {}


@pytest.mark.parametrize("fails", [False, True], ids=["read", "error-that-quotes-the-release"])
def test_a_releases_trace_holds_no_word_of_it(stored_call, langfuse_keys, fails):
    exporter = InMemorySpanExporter()
    refusal = ModelHTTPError(400, "gemini", {"error": {"message": OUTLOOK_QUOTE}})
    answer = refusal if fails else figures(next_quarter=NEXT_QUARTER)

    assert read_with_releases(FakeGemini(found()), FakeGemini(answer), exporter=exporter) == int(
        fails
    )

    spans = exporter.get_finished_spans()
    sent = "\n".join(span.to_json() for span in spans)
    words = ["Chipco reports", "We continue to expect", "100 million", "You read one earnings"]
    assert [each for each in words if each in sent] == []
    names = sorted(span.name for span in spans if span.parent is None)
    assert names == ["signals-read", "signals-read-release"]
    [root] = [span for span in spans if span.name == "signals-read-release"]
    assert root.attributes is not None
    made_under = root.attributes["langfuse.trace.metadata.instructions_hash"]
    assert made_under == f'"{release_instructions_hash()}"'
