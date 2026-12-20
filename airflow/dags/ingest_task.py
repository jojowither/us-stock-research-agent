"""Runs one step of stock-ingest-task in the package's own environment and turns its exit
code into Airflow's outcome (ADR 0007): 0 succeeds, 75 fails to be retried, anything else
fails for good."""

import subprocess
from datetime import timedelta

from airflow.sdk.exceptions import AirflowFailException

COMMAND = "/opt/stock-agent/.venv/bin/stock-ingest-task"
PASSING = 75

TASK_DEFAULTS = {
    "retries": 3,
    "retry_delay": timedelta(minutes=5),
    # Airflow waits between the base and twice it, the base doubling each retry: 5 to 10,
    # 10 to 20, then 20 to 40 minutes.
    "retry_exponential_backoff": 2.0,
    "execution_timeout": timedelta(minutes=30),
}


def run(*args: str) -> str:
    """Run `stock-ingest-task *args`, logging its output. Returns what it printed."""
    result = subprocess.run([COMMAND, *args], capture_output=True, text=True, check=False)
    print(result.stdout, end="")
    print(result.stderr, end="")
    if result.returncode == 0:
        return result.stdout
    message = result.stderr.strip() or f"stock-ingest-task exited {result.returncode}"
    if result.returncode == PASSING:
        raise RuntimeError(message)
    raise AirflowFailException(message)
