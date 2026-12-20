"""Whether a failure can clear by waiting, so an Airflow task retries it (ADR 0007)."""

from pydantic_ai.exceptions import (
    ModelConnectionError,
    ModelHTTPError,
    ModelRateLimitError,
    ModelServerError,
    ModelUnavailableError,
)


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
