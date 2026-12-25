"""What a Release Reading is made with. Loads neither the model nor tracing, so that the validation
can tell current readings from others."""

import hashlib
from importlib.resources import files


def release_instructions() -> str:
    return files("earnings_signals").joinpath("release_instructions.txt").read_text("utf-8")


def release_instructions_hash() -> str:
    """Names the current instructions: a reading made under others has another hash."""
    return hashlib.sha256(release_instructions().encode()).hexdigest()[:12]
