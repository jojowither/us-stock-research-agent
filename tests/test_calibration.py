from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from stock_agent.calibration import CalibrationAnswer, Label, main, write_calibration_set
from stock_agent.facts import Filing, FinancialFact, FinancialMetric
from stock_agent.filing_text import Passage
from stock_agent.judge import judge
from stock_agent.prices import PriceChange, SharePrice

APPLE_FY2025_REVENUE = FinancialFact(
    ticker="AAPL",
    metric=FinancialMetric.REVENUE,
    fiscal_year=2025,
    period_end=date(2025, 9, 27),
    value=416161000000,
    unit="USD",
    filing=Filing(form="10-K", filed_on=date(2025, 10, 31)),
)


def answer(id: str, text: str, label: Label | None, note: str | None = None):
    return CalibrationAnswer(
        id=id,
        question="What was Apple's revenue in FY2025?",
        answer=text,
        facts=[APPLE_FY2025_REVENUE],
        label=label,
        note=note,
    )


GOOD = answer(
    "aapl-good",
    "Apple's revenue for FY2025 (ended 2025-09-27) was US$416.2 billion.",
    Label.PASS,
)
RAW_DIGITS = answer(
    "aapl-raw-digits",
    "Apple's revenue for FY2025 (ended 2025-09-27) was 416161000000.",
    Label.FAIL,
    note="broken: raw digits",
)


@pytest.fixture
def files(tmp_path, monkeypatch) -> tuple[Path, Path]:
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    judge_file = tmp_path / "judge.txt"
    judge_file.write_text("Test judge instructions.")
    return tmp_path / "calibration.yaml", judge_file


def calibrate(files: tuple[Path, Path]) -> int:
    calibration_set, judge_file = files
    return main([], calibration_set=calibration_set, judge_instructions=judge_file)


def judge_passing_everything(seen: list | None = None) -> FunctionModel:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if seen is not None:
            seen.append(info.instructions)
        verdict = {"passed": True, "reason": "Follows every rule."}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, verdict)])

    return FunctionModel(respond)


def test_prints_the_agreement_rate_and_each_disagreement_with_the_judges_reason(files, capfd):
    write_calibration_set([GOOD, RAW_DIGITS], files[0])
    seen: list = []

    with judge.override(model=judge_passing_everything(seen)):
        exit_code = calibrate(files)

    out = capfd.readouterr().out
    assert exit_code == 0
    assert seen == ["Test judge instructions.", "Test judge instructions."]
    assert "DISAGREE aapl-raw-digits: labelled fail, judge said pass" in out
    assert "  judge's reason: Follows every rule." in out
    assert "  note: broken: raw digits" in out
    assert "aapl-good" not in out
    assert out.rstrip().splitlines()[-1] == "Agreement: 1/2 (50%)"


def must_not_be_called(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    raise AssertionError("the judge was asked despite a setup problem")


def test_an_unlabelled_answer_stops_the_run_before_any_model_request(files, capfd):
    write_calibration_set([GOOD, answer("aapl-unread", "Apple's revenue...", None)], files[0])

    with judge.override(model=FunctionModel(must_not_be_called)):
        exit_code = calibrate(files)

    err = capfd.readouterr().err
    assert exit_code == 2
    assert "not labelled: aapl-unread" in err


def test_a_judge_model_error_is_reported_and_left_out_of_the_agreement_rate(files, capfd):
    write_calibration_set([GOOD], files[0])

    def overloaded(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise ModelHTTPError(503, "gemini-test", {"error": {"message": "The model is overloaded."}})

    with judge.override(model=FunctionModel(overloaded)):
        exit_code = calibrate(files)

    out = capfd.readouterr().out
    assert exit_code == 0
    assert "NOT JUDGED aapl-good: judge error: the model request failed (HTTP 503" in out
    assert out.rstrip().splitlines()[-1] == "Agreement: 0/0, 1 not judged"


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (None, "cannot read the calibration set"),
        ("- id: [unclosed", "is not valid YAML"),
        ("- id: no-answer\n", "is malformed"),
    ],
    ids=["missing", "invalid-yaml", "malformed"],
)
def test_a_calibration_set_that_cannot_be_used_fails_before_any_model_request(
    content, problem, files, capfd
):
    if content is not None:
        files[0].write_text(content)

    with judge.override(model=FunctionModel(must_not_be_called)):
        exit_code = calibrate(files)

    err = capfd.readouterr().err
    assert exit_code == 2
    [line] = err.strip().splitlines()
    assert line.startswith("stock-judge-calibrate: ")
    assert problem in line
    assert str(files[0]) in line


def test_a_missing_judge_instructions_file_fails_before_any_model_request(files, capfd):
    write_calibration_set([GOOD], files[0])
    files[1].unlink()

    with judge.override(model=FunctionModel(must_not_be_called)):
        exit_code = calibrate(files)

    err = capfd.readouterr().err
    assert exit_code == 2
    assert f"stock-judge-calibrate: cannot read the judge's instructions {files[1]}" in err


def test_missing_model_credentials_fail_before_any_model_request(files, capfd, monkeypatch):
    write_calibration_set([GOOD], files[0])
    monkeypatch.delenv("GOOGLE_API_KEY")

    with judge.override(model=FunctionModel(must_not_be_called)):
        exit_code = calibrate(files)

    err = capfd.readouterr().err
    assert exit_code == 2
    assert "stock-judge-calibrate: GOOGLE_API_KEY is not set" in err
    assert "Traceback" not in err


def test_the_judge_sees_the_text_of_each_passage_a_calibration_answer_cites(files, capfd):
    passage = Passage(
        id="0000320193-26-000026-1A-0",
        ticker="AAPL",
        accession_number="0000320193-26-000026",
        filing=Filing(form="10-K", filed_on=date(2026, 11, 3)),
        section="1A",
        position=0,
        text="The Company faces intense competition in every market it serves.",
    )
    entry = CalibrationAnswer(
        id="aapl-risks",
        question="What are the main risks Apple lists in its latest 10-K?",
        answer="Apple lists intense competition among its risks.",
        facts=[],
        cited_passages=[passage],
        label=Label.PASS,
    )
    write_calibration_set([entry], files[0])
    prompts: list[str] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompts.extend(
            str(part.content) for part in messages[0].parts if isinstance(part, UserPromptPart)
        )
        verdict = {"passed": True, "reason": "Supported by its Passage."}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, verdict)])

    with judge.override(model=FunctionModel(respond)):
        assert calibrate(files) == 0

    assert "The Company faces intense competition in every market it serves." in prompts[0]
    assert "AAPL 10-K filed 2026-11-03, Item 1A Risk Factors" in prompts[0]


def test_the_judge_sees_the_prices_a_calibration_answer_relied_on(files, capfd):
    entry = CalibrationAnswer(
        id="aapl-price",
        question="What did Apple's shares close at on 2026-06-30?",
        answer="Apple's shares closed at US$205.25 on 2026-06-30.",
        facts=[],
        share_prices=[
            SharePrice(
                ticker="AAPL",
                trading_day=date(2026, 6, 30),
                share_price=Decimal("205.25"),
                currency="USD",
            )
        ],
        price_changes=[
            PriceChange(
                ticker="AAPL",
                start_trading_day=date(2026, 6, 26),
                end_trading_day=date(2026, 7, 6),
                start_adjusted_close=Decimal("205"),
                end_adjusted_close=Decimal("205.625"),
                price_change_percent=Decimal("0.30"),
            )
        ],
        label=Label.PASS,
    )
    write_calibration_set([entry], files[0])
    prompts: list[str] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompts.extend(
            str(part.content) for part in messages[0].parts if isinstance(part, UserPromptPart)
        )
        verdict = {"passed": True, "reason": "Names the Trading Day."}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, verdict)])

    with judge.override(model=FunctionModel(respond)):
        assert calibrate(files) == 0

    assert "AAPL Share Price on 2026-06-30: 205.25 USD" in prompts[0]
    assert "AAPL Price Change from 2026-06-26 to 2026-07-06: +0.30%" in prompts[0]


def test_an_answer_without_prices_is_written_without_empty_price_lists(tmp_path):
    path = tmp_path / "calibration.yaml"

    write_calibration_set([GOOD], path)

    text = path.read_text()
    assert "share_prices" not in text
    assert "price_changes" not in text
