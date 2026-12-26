"""How far a person's own answers about calls agree with the Call Readings. The answers are given
and locked before the model's signals are shown (ADR 0008)."""

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC
from math import comb
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    Field,
    computed_field,
    model_validator,
)

from earnings_signals.calls import FiscalQuarter
from earnings_signals.signals import (
    CallReading,
    SignalKind,
    is_flagged,
    reaches_flag,
    score_of,
)
from stock_agent.facts import Ticker

# With fewer calls that the model flags, nothing is concluded about flagged calls.
MIN_FLAGGED = 10


class KindAnswer(BaseModel):
    """A person's answer about one kind of signal in one call."""

    in_call: bool
    # New in the Call.
    new: bool

    @model_validator(mode="after")
    def _only_what_is_in_the_call_is_new(self) -> Self:
        if self.new and not self.in_call:
            raise ValueError("what is not in the call cannot be new in it")
        return self


def with_every_kind[Answer](answers: dict[SignalKind, Answer]) -> dict[SignalKind, Answer]:
    if set(answers) != set(SignalKind):
        raise ValueError("a kind is missing")
    return answers


type Answers = Mapping[SignalKind, KindAnswer]


class LockedAnswers(BaseModel):
    """The blind answers about one call."""

    ticker: Ticker
    fiscal_quarter: FiscalQuarter
    texts_hash: str
    answers: Annotated[dict[SignalKind, KindAnswer], AfterValidator(with_every_kind)]
    exported_at: AwareDatetime
    locked_at: AwareDatetime

    @property
    def digest(self) -> str:
        """Without the ticker, which a Company can change."""
        content = {
            "fiscal_quarter": self.fiscal_quarter,
            "texts_hash": self.texts_hash,
            "answers": self.model_dump(mode="json")["answers"],
            "exported_at": self.exported_at.astimezone(UTC).isoformat(),
            "locked_at": self.locked_at.astimezone(UTC).isoformat(),
        }
        return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


class HandCheck(BaseModel):
    """How far a person agreed with the Call Readings of one model and set of instructions."""

    calls: int = Field(
        description="Calls a person judged before seeing the model's signals. They were not "
        "chosen at random: the first ones hold every call that was flagged then."
    )
    agreed: int = Field(
        description="Of these, the calls where the person's answers and the reading lead to the "
        "same flag, flagged or not."
    )
    flagged: int = Field(description="Of `calls`, those that the model's reading flags.")
    flagged_agreed: int = Field(
        description="Of `flagged`, those that the person's answers flag as well."
    )
    missed: int = Field(
        description="Kinds of signal that the person found in these calls and the readings lack, "
        "each kind counted once a call."
    )
    added: int = Field(
        description="Kinds of signal that the readings list and the person did not find, each "
        "kind counted once a call."
    )
    checked_at: AwareDatetime = Field(description="When the latest of the answers were locked.")

    @computed_field(
        description="With fewer `flagged` than this, nothing can be concluded about flagged calls."
    )
    @property
    def flagged_needed(self) -> int:
        return MIN_FLAGGED

    @computed_field(
        description="The calls that somebody who finds no signal in any call would have agreed on. "
        "With few flagged calls it is nearly as high as `agreed`, which then says little."
    )
    @property
    def agreed_by_finding_nothing(self) -> int:
        return self.calls - self.flagged

    @computed_field(description="Lower end of the exact 95% interval of the share agreed, 0 to 1.")
    @property
    def agreed_low(self) -> float:
        return exact_interval(self.agreed, self.calls)[0]

    @computed_field(description="Upper end of the same interval.")
    @property
    def agreed_high(self) -> float:
        return exact_interval(self.agreed, self.calls)[1]


@dataclass(frozen=True)
class CheckedCall:
    """A call that was answered blind, beside the reading of it that counts."""

    answers: Answers
    reading: CallReading

    @property
    def model_flags(self) -> bool:
        return is_flagged(self.reading)

    @property
    def agrees(self) -> bool:
        new_kinds = {kind for kind, answer in self.answers.items() if answer.new}
        return reaches_flag(score_of(new_kinds)) == self.model_flags

    def listed_by_model(self, kind: SignalKind) -> bool:
        return any(signal.kind is kind for signal in self.reading.signals)

    def new_for_model(self, kind: SignalKind) -> bool:
        return any(signal.kind is kind and signal.new_in_call for signal in self.reading.signals)


def hand_check(calls: Sequence[CheckedCall], checked_at: AwareDatetime) -> HandCheck:
    flagged = [call for call in calls if call.model_flags]
    counts = [_count(kind, calls) for kind in SignalKind]
    return HandCheck(
        calls=len(calls),
        agreed=sum(call.agrees for call in calls),
        flagged=len(flagged),
        flagged_agreed=sum(call.agrees for call in flagged),
        missed=sum(count.person_alone for count in counts),
        added=sum(count.model_alone for count in counts),
        checked_at=checked_at,
    )


@dataclass(frozen=True)
class _KindCount:
    both: int
    model_alone: int
    person_alone: int
    # Found by both, but only one of them calls it new in the call.
    new_differs: int


def _count(kind: SignalKind, calls: Sequence[CheckedCall]) -> _KindCount:
    pairs = [(call.listed_by_model(kind), call.answers[kind].in_call, call) for call in calls]
    both = [call for model, person, call in pairs if model and person]
    return _KindCount(
        both=len(both),
        model_alone=sum(model and not person for model, person, _ in pairs),
        person_alone=sum(person and not model for model, person, _ in pairs),
        new_differs=sum(call.new_for_model(kind) != call.answers[kind].new for call in both),
    )


def agreement_report(calls: Sequence[CheckedCall], check: HandCheck) -> str:
    """What `check` found, and the errors by kind. Holds no word of a transcript."""
    lines = [
        "Would the call be flagged? You and the model agree on:",
        f"  all calls checked:              {_share(check.agreed, check.calls)}",
        "    by finding nothing anywhere:  "
        + _plain_share(check.agreed_by_finding_nothing, check.calls),
        f"  calls the model flags:          {_share(check.flagged_agreed, check.flagged)}",
        "  calls the model does not flag:  "
        + _share(check.agreed - check.flagged_agreed, check.calls - check.flagged),
        "Flagged calls were sought out for the first sheet, so the first line is not the share in "
        "all calls.",
    ]
    if check.flagged < MIN_FLAGGED:
        lines.append(
            f"The model flags only {check.flagged} of these calls, fewer than {MIN_FLAGGED}: "
            "nothing can be concluded about flagged calls yet."
        )
    lines += ["", f"{'Found in calls':<18}{'both':>6}{'model alone':>13}{'you alone':>11}"]
    lines[-1] += f"{'both, but new differs':>23}"
    for kind in SignalKind:
        count = _count(kind, calls)
        lines.append(
            f"{kind:<18}{count.both:>6}{count.model_alone:>13}{count.person_alone:>11}"
            f"{count.new_differs:>23}"
        )
    return "\n".join(lines)


def _plain_share(part: int, whole: int) -> str:
    return f"{part} of {whole} ({_percent(part / whole)})" if whole else "none checked"


def _share(part: int, whole: int) -> str:
    if not whole:
        return "none checked"
    low, high = exact_interval(part, whole)
    return f"{part} of {whole} (95% interval {_percent(low)} to {_percent(high)})"


def _percent(share: float) -> str:
    """Never "100%" or "0%" for a share that only comes close."""
    whole = f"{share:.0%}"
    return f"{share:.1%}" if whole in ("0%", "100%") and 0 < share < 1 else whole


def exact_interval(part: int, whole: int) -> tuple[float, float]:
    """The exact binomial (Clopper-Pearson) 95% interval of a share."""

    def at_most(k: int, p: float) -> float:
        return sum(comb(whole, i) * p**i * (1 - p) ** (whole - i) for i in range(k + 1))

    low = 0.0 if part == 0 else _crossing(lambda p: 1 - at_most(part - 1, p) >= 0.025)
    high = 1.0 if part == whole else _crossing(lambda p: at_most(part, p) <= 0.025)
    return low, high


def _crossing(is_above: Callable[[float], bool]) -> float:
    """Where between 0 and 1 `is_above` turns true, by halving."""
    low, high = 0.0, 1.0
    for _ in range(50):
        middle = (low + high) / 2
        low, high = (low, middle) if is_above(middle) else (middle, high)
    return high
