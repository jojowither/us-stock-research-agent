"""The two files a person fills in for the hand check: the blind sheet, which shows nothing of what
the model answered, and the quotes sheet, written once the blind answers are locked."""

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Self

import yaml
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    StrictBool,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from earnings_signals.calls import FiscalQuarter
from earnings_signals.hand_check import KindAnswer, with_every_kind
from earnings_signals.signals import CallReading, Evidence, SignalKind
from stock_agent.facts import Ticker

HOW_TO_FILL = """\
# HAND CHECK, STEP 1: your own answers, before you see the model's.
#
# Until these calls are scored, do not open them in the app and do not look at share prices.
#
# For each call:
#   1. Open the file named after "read". It holds three texts: the call, the earnings release,
#      and the call one quarter before.
#   2. For each of the five kinds, write yes or no after in_call:
#      did a manager of the company say this on the call?
#   3. Only after a yes, write yes or no after new:
#        yes  the release and the call before do not say it, or it has clearly become worse.
#        no   the release or the call before already says it, maybe in other words.
#
#   Example:   customer_delay:   {in_call: yes, new: no}
#
# Not sure? Write no. Many calls have none of the five, so five times no is a normal answer.
# Analysts' words do not count, and neither do standard legal warnings.
#
# The five kinds. The company's "outlook" is what it says it expects for the coming months, for
# example its sales next quarter:
#   guidance_cut      The company lowers or withdraws its own outlook.
#                     Not: an outlook that is repeated, or a first one for a new period.
#   cautious_tone     Managers sound more careful about the future than before, but the
#                     outlook stays. Not: a weak past quarter, or risks every company names.
#   customer_delay    Customers postpone, reduce or cancel orders or projects.
#                     Not: a delay that is over, or slow sales with no word about customers.
#   milestone_delay   A step of the company's own comes later than planned: a product launch,
#                     a test, an approval, a new factory. Not: a step that is late but done.
#   funding_pressure  Cash may run out, or the company must raise money to go on.
#                     Not: money for share buybacks, or for buying another company.
#
# The calls of the first export are not a random sample: more of them than usual were flagged by
# the model. This file does not say which. Calls added later are drawn at random.
# Leave the lines "call", "read" and "exported" as they are, and keep this file.
#
# When you are done:   uv run signals-label score
# It locks every call that is filled in completely: after that its answers cannot be changed.
# Then it shows how far you and the model agree. Best finish all calls first.
# This folder holds transcripts: keep it out of git, issues and pull requests.
"""

HOW_TO_JUDGE_QUOTES = """\
# HAND CHECK, STEP 2: are the model's quotes right?
#
# These are the signals that the model found in the calls you have locked. After right, write:
#   yes  if a manager says it in the quote, and it is the kind of signal named in kind.
#   no   if not.
# labels.yaml explains the kinds. Answers in this file can still be changed.
#
# When you are done:   uv run signals-label score
# This folder holds transcripts: keep it out of git, issues and pull requests.
"""


def _spelled_out(value: Any) -> Any:
    # YAML reads yes and no as true and false, but y and n as text.
    return {"y": True, "n": False}.get(value.lower(), value) if isinstance(value, str) else value


# None until the person has answered. Strict, so that 1 or "maybe" is not taken for an answer.
YesNo = Annotated[StrictBool | None, BeforeValidator(_spelled_out)]


class SheetAnswer(BaseModel):
    """The two questions about one kind."""

    model_config = ConfigDict(extra="forbid")

    in_call: YesNo
    new: YesNo

    @model_validator(mode="after")
    def _makes_sense(self) -> Self:
        # Builds the KindAnswer, which refuses what contradicts itself.
        _ = self.final
        return self

    @property
    def final(self) -> KindAnswer | None:
        if self.in_call is None or (self.in_call and self.new is None):
            return None
        return KindAnswer(in_call=self.in_call, new=bool(self.new))


class _Entry(BaseModel):
    """What the entries of both sheets begin with."""

    model_config = ConfigDict(extra="forbid")

    # Ticker and Fiscal Quarter, e.g. "NVDA 2027Q3".
    call: str
    # The file with the call's texts.
    read: str

    @field_validator("call")
    @classmethod
    def _is_a_call(cls, value: str) -> str:
        ticker, _, quarter = value.partition(" ")
        TypeAdapter(Ticker).validate_python(ticker)
        TypeAdapter(FiscalQuarter).validate_python(quarter)
        return value

    @property
    def key(self) -> tuple[Ticker, FiscalQuarter]:
        ticker, quarter = self.call.split(" ")
        return ticker, quarter


class BlindCall(_Entry):
    """One call of the blind sheet."""

    # When the call was put on the sheet.
    exported: AwareDatetime
    answers: Annotated[dict[SignalKind, SheetAnswer], AfterValidator(with_every_kind)]

    @property
    def final(self) -> dict[SignalKind, KindAnswer] | None:
        """The answers, None while one is missing."""
        final = {kind: answer.final for kind, answer in self.answers.items()}
        found = {kind: answer for kind, answer in final.items() if answer is not None}
        return found if len(found) == len(final) else None

    @property
    def begun(self) -> bool:
        return any(a.in_call is not None or a.new is not None for a in self.answers.values())


class JudgedSignal(BaseModel):
    """One Call Signal as the model gave it, with the person's answer."""

    model_config = ConfigDict(extra="forbid")

    kind: SignalKind
    new_in_call: bool
    explanation: str
    evidence: list[Evidence]
    right: YesNo = None


class JudgedCall(_Entry):
    """The signals of one Call Reading."""

    signals: list[JudgedSignal]

    def is_about(self, reading: CallReading) -> bool:
        fields = {"kind", "new_in_call", "explanation", "evidence"}
        return [signal.model_dump(include=fields) for signal in self.signals] == [
            signal.model_dump(include=fields) for signal in reading.signals
        ]


def blind_entry(call: str, texts: Path, exported: datetime) -> str:
    """The lines for one call, with nothing answered."""
    width = max(map(len, SignalKind)) + 2
    return "\n".join(
        [
            f"- call: {call}",
            "  " + yaml.safe_dump({"read": str(texts)}, allow_unicode=True, width=10_000).strip(),
            f"  exported: {exported.isoformat(sep=' ')}",
            "  answers:",
            *(f"    {f'{kind}:':<{width}}{{in_call: , new: }}" for kind in SignalKind),
            "",
        ]
    )


def quotes_entry(call: str, texts: Path, reading: CallReading) -> str:
    judged = JudgedCall(
        call=call,
        read=str(texts),
        signals=[
            JudgedSignal(
                kind=signal.kind,
                new_in_call=signal.new_in_call,
                explanation=signal.explanation,
                evidence=signal.evidence,
            )
            for signal in reading.signals
        ],
    )
    return yaml.dump(
        [judged.model_dump(mode="json")],
        Dumper=_EmptyForNone,
        allow_unicode=True,
        sort_keys=False,
        width=100,
    )


class _EmptyForNone(yaml.SafeDumper):
    """Writes an unanswered field as empty rather than `null`."""


def _represent_none(dumper: yaml.SafeDumper, _: None) -> Any:
    return dumper.represent_scalar("tag:yaml.org,2002:null", "")


_EmptyForNone.add_representer(type(None), _represent_none)


def with_entries(sheet: str, entries: Sequence[str]) -> str:
    """The sheet's text with entries added below. What is there stays as the person left it."""
    return "\n".join([sheet.rstrip("\n") + "\n", *entries]) if entries else sheet


def parse_blind_sheet(text: str, path: Path) -> list[BlindCall]:
    """The blind sheet read from `path`. Raises ValueError saying where it is wrong, without
    quoting it."""
    raw = _parsed_yaml(text, path)
    if isinstance(raw, list) and any(isinstance(e, dict) and "signals" in e for e in raw):
        raise ValueError(
            f"{path} is in the old form, which showed the model's answers; delete it or move it "
            "away, then run `uv run signals-label export`"
        )
    return _validated(TypeAdapter(list[BlindCall]), raw, path)


def parse_quotes_sheet(text: str, path: Path) -> list[JudgedCall]:
    """The same for the quotes sheet."""
    return _validated(TypeAdapter(list[JudgedCall]), _parsed_yaml(text, path), path)


def _parsed_yaml(text: str, path: Path) -> object:
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = "" if mark is None else f" (line {mark.line + 1})"
        raise ValueError(f"{path} is not valid YAML{where}") from error


def _validated[Entry: _Entry](
    sheet: TypeAdapter[list[Entry]], raw: object, path: Path
) -> list[Entry]:
    try:
        calls = sheet.validate_python(raw)
    except ValidationError as error:
        problem = error.errors()[0]
        raise ValueError(f"{path}: {_explain_entry(raw, problem['loc'], problem['msg'])}") from None
    names = [call.call for call in calls]
    if twice := [name for name in dict.fromkeys(names) if names.count(name) > 1]:
        raise ValueError(f"{path}: {', '.join(twice)} is there more than once; keep one")
    return calls


def _explain_entry(raw: object, loc: tuple[int | str, ...], message: str) -> str:
    """Which field of which call is wrong, e.g. "entry 2 (NVDA 2027Q3), signal 1: right must..."."""
    if not loc or not isinstance(raw, list) or not isinstance(loc[0], int):
        return "it is not a list of calls"
    entry = raw[loc[0]]
    where = f"entry {loc[0] + 1}"
    if isinstance(entry, dict) and "call" in entry:
        where += f" ({entry['call']})"
    match loc[1:]:
        case ("call", *_):
            return f"{where}: call must be a ticker and a fiscal quarter, like NVDA 2027Q3"
        case ("exported", *_):
            return f"{where}: exported must stay as `signals-label export` wrote it"
        case ("answers", kind, *_) if kind in list(SignalKind):
            return (
                f"{where}: {kind} must look like {{in_call: yes, new: no}}, with a space after "
                "each colon; new stays empty when in_call is no"
            )
        case ("answers", *_):
            return f"{where}: answers must have one line for each of {', '.join(SignalKind)}"
        case ("signals", int(number), "right", *_):
            return f"{where}, signal {number + 1}: right must be yes or no, or empty"
        case ("signals", int(number), name, *_):
            return f"{where}, signal {number + 1}: {name}: {message}"
        case (name, *_):
            return f"{where}: {name}: {message}"
        case _:
            return f"{where}: {message}"
