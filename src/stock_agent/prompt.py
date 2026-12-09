from importlib.resources import files


def repository_instructions() -> str:
    """The agent's instructions as reviewed in git (ADR 0004): the text pushed to Langfuse,
    and the fallback when Langfuse cannot serve it."""
    return files("stock_agent").joinpath("instructions.txt").read_text(encoding="utf-8")
