"""`stock-judge-calibrate`: how far the LLM judge can be trusted. Runs the judge over the
calibration set, answers the developer labelled pass or fail, and prints where they disagree.
Run by hand after changing the judge's instructions; never in CI."""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from pydantic_ai.models import Model

from stock_agent import answering
from stock_agent.error_text import first_line
from stock_agent.facts import FinancialFact
from stock_agent.filing_text import Passage
from stock_agent.judge import Verdict, judge_answer, load_judge_instructions
from stock_agent.prices import PriceChange, SharePrice
from stock_agent.settings import Settings, explain

# Relative to the working directory, as for stock-eval: run from a checkout's root.
DEFAULT_CALIBRATION_SET = Path("evals/calibration.yaml")
DEFAULT_JUDGE_INSTRUCTIONS = Path("evals/judge.txt")


class Label(StrEnum):
    PASS = "pass"
    FAIL = "fail"


class CalibrationAnswer(BaseModel):
    """One answer of the calibration set, with the developer's verdict on it."""

    id: str
    question: str
    answer: str
    facts: list[FinancialFact]
    # The Passages the answer cites, with their text, so its claims can be checked.
    cited_passages: list[Passage] = Field(default_factory=list)
    # The prices the answer relied on, so the judge can tell which Trading Days to expect.
    share_prices: list[SharePrice] = Field(default_factory=list)
    price_changes: list[PriceChange] = Field(default_factory=list)
    # None until the developer has read the answer and labelled it.
    label: Label | None
    # What a deliberately broken answer breaks, for the developer reading the set.
    note: str | None = None


CALIBRATION_SET = TypeAdapter(list[CalibrationAnswer])


@dataclass(frozen=True)
class Judged:
    """The judge's verdict on one calibration answer."""

    entry: CalibrationAnswer
    verdict: Verdict

    @property
    def given(self) -> Label:
        return Label.PASS if self.verdict.passed else Label.FAIL

    @property
    def agrees(self) -> bool:
        return self.given == self.entry.label


@dataclass(frozen=True)
class NotJudged:
    """Why the judge gave no verdict on one calibration answer, e.g. its model's error."""

    entry: CalibrationAnswer
    error: str


def main(
    argv: list[str] | None = None,
    *,
    calibration_set: Path = DEFAULT_CALIBRATION_SET,
    judge_instructions: Path = DEFAULT_JUDGE_INSTRUCTIONS,
) -> int:
    parser = argparse.ArgumentParser(
        prog="stock-judge-calibrate",
        description="Run the LLM judge over the labelled calibration set and show where it "
        "disagrees with the labels.",
    )
    parser.parse_args(argv)

    try:
        settings = Settings()
    except ValidationError as error:
        for problem in error.errors():
            print(f"stock-judge-calibrate: {explain(problem)}", file=sys.stderr)
        return 2
    try:
        model = answering.build_model(settings)
        entries = load_calibration_set(calibration_set)
        instructions = load_judge_instructions(judge_instructions)
    except ValueError as error:
        print(f"stock-judge-calibrate: {error}", file=sys.stderr)
        return 2
    if unlabelled := [entry.id for entry in entries if entry.label is None]:
        print(
            f"stock-judge-calibrate: label every answer pass or fail first; "
            f"not labelled: {', '.join(unlabelled)}",
            file=sys.stderr,
        )
        return 2

    print(report(asyncio.run(_judge_all(entries, instructions, model))))
    return 0


def load_calibration_set(path: Path) -> list[CalibrationAnswer]:
    """The calibration set at `path`. Raises ValueError saying what is wrong with it."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ValueError(f"cannot read the calibration set {path} ({error.strerror})") from error
    except yaml.YAMLError as error:
        raise ValueError(
            f"the calibration set {path} is not valid YAML ({first_line(error)})"
        ) from error
    try:
        return CALIBRATION_SET.validate_python(raw)
    except ValidationError as error:
        raise ValueError(
            f"the calibration set {path} is malformed ({first_line(error)})"
        ) from error


def write_calibration_set(entries: Sequence[CalibrationAnswer], path: Path) -> None:
    """Write `entries` to `path` in the calibration set's format, answers as text blocks so
    the developer can read them while labelling."""
    # Most answers cite nothing or carry no price; leave those empty lists out.
    optional = ("cited_passages", "share_prices", "price_changes")
    raw = [
        entry.model_dump(
            mode="json", exclude={name for name in optional if not getattr(entry, name)}
        )
        for entry in entries
    ]
    path.write_text(
        yaml.dump(raw, Dumper=_BlockDumper, allow_unicode=True, sort_keys=False, width=100),
        encoding="utf-8",
    )


class _BlockDumper(yaml.SafeDumper):
    pass


def _represent_str(dumper: yaml.SafeDumper, text: str) -> Any:
    style = "|" if "\n" in text else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", text, style=style)


_BlockDumper.add_representer(str, _represent_str)


async def _judge_all(
    entries: Sequence[CalibrationAnswer], instructions: str, model: Model
) -> list[Judged | NotJudged]:
    judged: list[Judged | NotJudged] = []
    # One at a time, as stock-eval asks its questions: the quota is shared.
    for entry in entries:
        try:
            verdict = await judge_answer(
                entry.question,
                entry.answer,
                entry.facts,
                entry.cited_passages,
                instructions,
                model,
                share_prices=entry.share_prices,
                price_changes=entry.price_changes,
            )
        except answering.MODEL_FAILURES as error:
            # Not retried: a model error is a result to report.
            judged.append(
                NotJudged(entry, f"judge error: {answering.describe_model_failure(error)}")
            )
        else:
            judged.append(Judged(entry, verdict))
    return judged


def report(judged: list[Judged | NotJudged]) -> str:
    lines = []
    for item in judged:
        entry = item.entry
        if isinstance(item, NotJudged):
            lines.append(f"NOT JUDGED {entry.id}: {item.error}")
        elif not item.agrees:
            lines.append(f"DISAGREE {entry.id}: labelled {entry.label}, judge said {item.given}")
            lines.append(f"  judge's reason: {item.verdict.reason}")
            if entry.note:
                lines.append(f"  note: {entry.note}")
    verdicts = [item for item in judged if isinstance(item, Judged)]
    agreed = sum(item.agrees for item in verdicts)
    line = f"Agreement: {agreed}/{len(verdicts)}"
    if verdicts:
        line += f" ({agreed / len(verdicts):.0%})"
    if unjudged := len(judged) - len(verdicts):
        line += f", {unjudged} not judged"
    lines.append(line)
    return "\n".join(lines)
