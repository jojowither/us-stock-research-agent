import os
import subprocess
from pathlib import Path

GIT_COMMIT_VARIABLE = "STOCK_AGENT_GIT_COMMIT"


def git_commit() -> str:
    """The commit this code runs from: set at build time when deployed, read from git in a
    checkout, or "unknown"."""
    if commit := os.environ.get(GIT_COMMIT_VARIABLE):
        return commit
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).parent,
            capture_output=True,
            text=True,
            timeout=2,
            check=True,
        )
    except OSError, subprocess.SubprocessError:
        return "unknown"
    return result.stdout.strip() or "unknown"
