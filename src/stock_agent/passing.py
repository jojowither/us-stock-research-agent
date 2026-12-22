"""Whether a failure can clear by waiting, so an Airflow task retries it (ADR 0007)."""

import psycopg
from pydantic_ai.exceptions import (
    ModelConnectionError,
    ModelHTTPError,
    ModelRateLimitError,
    ModelServerError,
    ModelUnavailableError,
)


class Failure(Exception):
    """One Ingestion step failed; the message says why in one line. `passing` says whether
    the same step could succeed later; `setup` that the settings or the database, not the
    Company, are at fault."""

    def __init__(self, message: str, *, passing: bool = False, setup: bool = False) -> None:
        super().__init__(message)
        self.passing = passing
        self.setup = setup


def database_passes(error: psycopg.Error) -> bool:
    """Whether a database error can clear by waiting: the connection failed, as when
    Postgres restarts, rather than the database refusing a statement."""
    return isinstance(error, psycopg.OperationalError)


def status_passes(status: int) -> bool:
    """Whether an HTTP error status can clear by waiting: a rate limit or a server fault."""
    return status == 429 or status >= 500


def model_failure_passes(error: Exception) -> bool:
    """Whether a model request's failure can clear by waiting."""
    if isinstance(
        error, ModelRateLimitError | ModelServerError | ModelUnavailableError | ModelConnectionError
    ):
        return True
    return isinstance(error, ModelHTTPError) and status_passes(error.status_code)
