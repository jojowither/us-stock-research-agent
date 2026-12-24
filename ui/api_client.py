"""What every page shares: requests to the API, and text escaped for Streamlit's Markdown."""

import os
from collections.abc import Callable
from typing import Any

import httpx

# The API's own database connection gives up after 5 seconds.
READ_TIMEOUT = 15


class ApiFailed(Exception):
    """The API did not give what was asked; the message says why in one line."""


class NothingYet(Exception):
    """The API works but has not computed this yet; the message says what to run."""


def api_url() -> str:
    return os.environ.get("STOCK_API_URL", "http://127.0.0.1:8000")


def send(method: str, path: str, timeout: float, **request: Any) -> httpx.Response:
    """The API's response, whatever its status. Raises ApiFailed when there is none."""
    url = api_url()
    try:
        return httpx.request(
            method, f"{url}{path}", timeout=httpx.Timeout(timeout, connect=5), **request
        )
    except (httpx.ConnectError, httpx.ConnectTimeout) as error:
        raise ApiFailed(f"The API at {url} cannot be reached. Is it running?") from error
    except httpx.TimeoutException as error:
        raise ApiFailed(f"The API gave no answer within {timeout:g} seconds.") from error
    except httpx.TransportError as error:
        raise ApiFailed("The connection to the API was lost.") from error


def body_of[T](response: httpx.Response, parse: Callable[[Any], T]) -> T:
    """`parse` of a successful response's body. Raises ApiFailed with the API's own detail,
    or when the body is not what `parse` expects."""
    try:
        body = response.json()
        if response.is_success:
            return parse(body)
        detail = body["detail"]
        if not isinstance(detail, str):
            raise TypeError("detail is not a sentence")
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise ApiFailed(
            f"The API answered HTTP {response.status_code} with a body this page cannot read."
        ) from error
    raise ApiFailed(detail)


def fetch[T](path: str, parse: Callable[[Any], T], **params: str) -> T:
    """`parse` of what the API serves at `path`. Raises ApiFailed or NothingYet."""
    response = send("GET", path, READ_TIMEOUT, params=params)
    try:
        return body_of(response, parse)
    except ApiFailed as failure:
        if response.status_code != 404:
            raise
        # FastAPI's own words for a path it does not have.
        if str(failure) == "Not Found":
            raise ApiFailed(
                "The API is older than this page and does not serve it. Restart the API."
            ) from failure
        raise NothingYet(str(failure)) from failure


def plain(text: str) -> str:
    """Streamlit's Markdown reads text between two dollar signs as a formula."""
    return text.replace("$", "\\$")


def sentence(message: str) -> str:
    """The API's detail as a sentence: it starts in lower case, for use after a prefix."""
    return plain(message[:1].upper() + message[1:])
