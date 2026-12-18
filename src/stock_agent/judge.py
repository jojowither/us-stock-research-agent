"""The LLM judge: checks an answer's text against the answer rules, which the Financial Facts,
Filing Sections and prices checks cannot see (language, Fiscal Year and period end stated,
readable currency, plain "unavailable", every statement about a 10-K supported by a cited
Passage, and the Trading Day of every price named). `stock-eval` records its verdicts; they
never gate."""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import Model

from stock_agent.facts import FinancialFact
from stock_agent.filing_text import Passage
from stock_agent.prices import PriceChange, SharePrice


class Verdict(BaseModel):
    """The judge's verdict on one answer."""

    passed: bool = Field(description="True only if the answer follows every rule.")
    reason: str = Field(
        description="One or two sentences: the rule the answer breaks, or that it follows all."
    )


# No model or instructions here, as in `stock_agent.agent`: stock-eval passes both at run time.
# Named, so its spans read "invoke_agent judge" whatever the variable is called.
judge = Agent(None, name="judge", output_type=Verdict)


def load_judge_instructions(path: Path) -> str:
    """The judge's instructions at `path`. Raises ValueError when they cannot be read."""
    try:
        return path.read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(
            f"cannot read the judge's instructions {path} ({error.strerror}); "
            "run stock-eval from the repository root"
        ) from error


async def judge_answer(
    question: str,
    answer_text: str,
    facts: Sequence[FinancialFact],
    passages: Sequence[Passage],
    instructions: str,
    model: Model,
    capabilities: Sequence[AbstractCapability[Any]] = (),
    share_prices: Sequence[SharePrice] = (),
    price_changes: Sequence[PriceChange] = (),
) -> Verdict:
    """The judge's verdict on `answer_text`, the answer to `question` that relied on `facts`,
    `share_prices` and `price_changes` and cites `passages`. Raises one of
    `answering.MODEL_FAILURES` when the model cannot give a verdict."""
    listed = "\n".join(f"- {fact.describe()}" for fact in facts) or "none"
    cited = "\n\n".join(f"- {p.describe()}:\n{p.text}" for p in passages) or "none"
    prices = [*share_prices, *price_changes]
    priced = "\n".join(f"- {price.describe()}" for price in prices) or "none"
    prompt = (
        f"Question:\n{question}\n\n"
        f"Answer:\n{answer_text}\n\n"
        f"Financial Facts the answer relied on:\n{listed}\n\n"
        f"Share Prices and Price Changes the answer relied on:\n{priced}\n\n"
        f"Passages the answer cites:\n{cited}"
    )
    result = await judge.run(
        prompt, model=model, instructions=instructions, capabilities=list(capabilities)
    )
    return result.output
