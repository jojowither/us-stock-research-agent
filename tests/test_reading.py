import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
import yaml
from google.auth.exceptions import RefreshError
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from signals_fixtures import DELAY_QUOTE, OUTLOOK_QUOTE, call

from earnings_signals import reading as reading_module
from earnings_signals import store
from earnings_signals.calls import Announcement, Transcript
from earnings_signals.reading import (
    CallTexts,
    evidence_problems,
    instructions_hash,
    main,
    reader,
    reading_instructions,
)
from earnings_signals.settings import ReadingSettings
from earnings_signals.signals import CallReading, CallSignal, Evidence, Guidance, SignalKind, Source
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

    def __init__(self, *answers: dict | Exception):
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
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, answer)])


def read(gemini: FakeGemini, *argv: str, exporter: InMemorySpanExporter | None = None) -> int:
    with reader.override(model=FunctionModel(gemini.respond)):
        return main(list(argv), span_exporter=exporter)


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
        instructions_hash=made_under or instructions_hash(reading_instructions()),
        had_previous_call=False,
        had_release=False,
    )


def readings(database: str) -> dict[str, CallReading]:
    with psycopg.connect(database) as conn:
        return {r.fiscal_quarter: r for r in store.find_readings(conn, "NVDA")}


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
        instructions_hash=instructions_hash(reading_instructions()),
        had_previous_call=True,
        had_release=True,
    )
    out = capfd.readouterr().out
    assert "NVDA 2027Q3: customer_delay (new)" in out
    assert "Read 1 of 1 call, 0 failed, 0 not started." in out
    assert "1 request, " in out


def test_a_call_without_the_other_texts_is_read_alone(earnings_database, transcript):
    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, transcript, NOW)
    gemini = FakeGemini(found(guidance="lowered"))

    assert read(gemini, "--quarter", "2027Q3") == 0

    assert "No <previous_call> is available." in gemini.requests[0]
    assert "No <release> is available." in gemini.requests[0]
    stored = readings(earnings_database)["2027Q3"]
    assert (stored.had_previous_call, stored.had_release) == (False, False)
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


# Checking the evidence

TEXTS = CallTexts(
    cik=1,
    ticker="NVDA",
    fiscal_quarter="2027Q3",
    call="Pat (CEO): We\u2019re seeing \u201cpushouts\u201d \u2014 two large\ncustomers  moved.",
    previous_call="Pat (CEO): Orders are on schedule.",
    release=None,
)


def checked(*evidence: tuple[str, str], kinds: int = 1) -> list[str]:
    one = CallSignal(
        kind=SignalKind.CUSTOMER_DELAY,
        new_in_call=True,
        explanation="Made up.",
        evidence=[Evidence(source=Source(source), quote=quote) for source, quote in evidence],
    )
    return evidence_problems([one] * kinds, TEXTS)


@pytest.mark.parametrize(
    "quote",
    [
        "We\u2019re seeing \u201cpushouts\u201d \u2014 two large\ncustomers  moved.",
        'We\'re seeing "pushouts" - two large customers moved.',
    ],
    ids=["exact", "plain-characters"],
)
def test_a_quote_may_differ_in_whitespace_quotes_and_dashes_only(quote):
    assert checked(("call", quote)) == []


@pytest.mark.parametrize(
    "quote",
    ["we're seeing", "We're seeing pushouts", "two big customers", "customers moved!", " "],
    ids=["case", "dropped-quotes", "other-word", "other-punctuation", "blank"],
)
def test_any_other_difference_is_named(quote):
    [problem] = checked(("call", quote))
    assert "customer_delay: this quote is not in call" in problem
    assert repr(quote) in problem


def test_a_quote_must_be_in_the_text_it_names():
    [problem] = checked(("call", "two large customers"), ("previous_call", "two large customers"))
    assert "not in previous_call" in problem


def test_a_text_that_was_not_given_cannot_be_cited():
    [problem] = checked(("call", "two large customers"), ("release", "two large customers"))
    assert "cites release, which was not given" in problem


def test_a_signal_needs_a_quote_from_the_call_itself():
    [problem] = checked(("previous_call", "Orders are on schedule."))
    assert "has no quote from the call" in problem


def test_a_kind_is_listed_once():
    [problem] = checked(("call", "two large customers"), kinds=2)
    assert "customer_delay is listed more than once" in problem


# The instructions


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
    gemini = FakeGemini(found())

    assert read(gemini) == 0

    assert gemini.requests == []
    assert capfd.readouterr().out.splitlines() == [
        "1 call waits for the previous quarter's transcript; --quarter reads without it",
        "No calls to read.",
    ]

    with psycopg.connect(earnings_database) as conn:
        store.save_transcript(conn, 1, no_transcript("2027Q2"), NOW)

    assert read(gemini) == 0
    assert "2027Q3" in readings(earnings_database)
    assert "waits for" not in capfd.readouterr().out


def test_only_the_named_company_and_quarter_are_read(three_calls):
    with psycopg.connect(three_calls) as conn:
        store.add_company(conn, OTHERCO)
        store.save_transcript(conn, 2, call("2027Q2", "Otherco's call.", ticker="AMD"), NOW)
    gemini = FakeGemini(found())

    assert read(gemini, "nvda", "--quarter", "2027Q2") == 0

    assert set(readings(three_calls)) == {"2027Q2"}
    assert len(gemini.requests) == 1


def test_a_named_company_without_a_transcript_is_reported(three_calls, capfd):
    assert read(FakeGemini(found()), "NVDA", "AMD") == 1

    assert error_lines(capfd) == ["signals-read: AMD: no transcript is stored"]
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
        conn.execute(
            "UPDATE earnings.readings SET reading = reading - 'signals' "
            "WHERE fiscal_quarter = '2027Q3'"
        )
    gemini = FakeGemini(found())

    assert read(gemini) == 0
    assert gemini.requests == []
    captured = capfd.readouterr()
    assert captured.out.splitlines()[0] == (
        "1 outdated reading left as is (another model, other instructions or an older format); "
        "--redo reads those calls again"
    )
    assert captured.err == ""

    assert read(gemini, "--redo") == 0
    assert readings(stored_call)["2027Q3"].signals == []
    assert len(gemini.requests) == 1


# One million input tokens and the 4,000 output tokens guessed for a call.
@pytest.mark.parametrize(
    ("model", "cost"),
    [
        ("gemini-helium", "about USD 1.53 (an estimate, at gemini-helium's prices of 2026-12-24)"),
        ("gemini-4-neon", "about USD 3.06 (an estimate, at gemini-4-neon's prices of 2026-12-24)"),
        ("gemini-new", "cost unknown, since the price of gemini-new is not known"),
    ],
)
def test_a_dry_run_estimates_the_models_cost_and_asks_nothing(
    model, cost, stored_call, capfd, monkeypatch
):
    monkeypatch.setenv("SIGNALS_MODEL", model)
    monkeypatch.setattr(reading_module, "reading_instructions", lambda: "x" * 4_000_000)
    gemini = FakeGemini(found())

    assert read(gemini, "--dry-run") == 0

    out = capfd.readouterr().out
    assert gemini.requests == []
    assert set(readings(stored_call)) == {"2027Q2"}
    assert "Would read 1 call, 0 without the previous call and 0 without the release." in out
    assert "About 1,000,1" in out
    assert cost in out
    assert ("USD" in out) == ("USD" in cost)


@pytest.mark.parametrize(
    ("model", "cost"), [("gemini-4-neon", "about USD 0."), ("gemini-new", "cost unknown, ")]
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
    ("error", "reason"),
    [
        (ModelHTTPError(429, "gemini", {"error": {"message": "Quota.\nMore"}}), "HTTP 429: Quota."),
        (ModelHTTPError(503, "gemini", "overloaded"), "HTTP 503: overloaded"),
        (RefreshError("invalid_grant"), "authentication with the service account failed"),
    ],
    ids=["rate-limit", "outage", "auth"],
)
def test_a_model_outage_stops_the_run_and_keeps_what_was_read(error, reason, three_calls, capfd):
    gemini = FakeGemini(found(), error)

    assert read(gemini, "--concurrency", "1") == 1

    captured = capfd.readouterr()
    [line] = captured.err.splitlines()
    assert line.startswith("signals-read: NVDA 2027Q2: ")
    assert reason in line
    assert "The run stopped" in line
    assert set(readings(three_calls)) == {"2027Q3"}
    assert len(gemini.requests) == 2
    assert "Read 1 of 3 calls, 1 failed, 1 not started." in captured.out


def test_calls_that_fail_together_give_one_line(three_calls, capfd):
    assert read(FakeGemini(ModelHTTPError(503, "gemini", "overloaded"))) == 1

    assert len(error_lines(capfd)) == 1


def test_a_reading_the_database_refuses_stops_the_run(three_calls, capfd):
    with psycopg.connect(three_calls) as conn:
        conn.execute("ALTER TABLE earnings.readings ADD CHECK (fiscal_quarter <> '2027Q3')")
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
    monkeypatch.setenv("SIGNALS_MODEL", "gemini-4-neon")
    file = tmp_path / "local" / "neon.yaml"

    assert read(FakeGemini(found()), "--limit", "2", "--output", str(file)) == 0

    written = [CallReading.model_validate(raw) for raw in yaml.safe_load(file.read_text())]
    assert [r.fiscal_quarter for r in written] == ["2027Q2", "2027Q3"]
    assert {r.model for r in written} == {"gemini-4-neon"}
    assert readings(three_calls) == before


def test_output_never_replaces_a_file(three_calls, tmp_path, capfd):
    file = tmp_path / "labels.yaml"
    file.write_text("precious")
    gemini = FakeGemini(found())

    assert read(gemini, "--output", str(file)) == 2

    assert error_lines(capfd) == [f"signals-read: {file} already exists; name a new file"]
    assert file.read_text() == "precious"
    assert gemini.requests == []


def test_an_output_that_cannot_be_written_fails_before_any_request(three_calls, tmp_path, capfd):
    (tmp_path / "local").write_text("a file where the folder should be")
    gemini = FakeGemini(found())

    assert read(gemini, "--output", str(tmp_path / "local" / "sub" / "neon.yaml")) == 2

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


def test_missing_credentials_are_one_line(monkeypatch, capfd):
    monkeypatch.delenv("GOOGLE_API_KEY")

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

    make_run = reading_module.Run

    def recorded(*args):
        run = make_run(*args)
        built.append(run.model)
        return run

    monkeypatch.setattr(reading_module, "Run", recorded)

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
    assert line.startswith("signals-read: no earnings calls are stored yet")


def test_a_database_that_cannot_be_read_is_one_line(earnings_database, capfd):
    with psycopg.connect(earnings_database) as conn:
        conn.execute("DROP TABLE earnings.transcripts")

    assert read(FakeGemini(found())) == 2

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
