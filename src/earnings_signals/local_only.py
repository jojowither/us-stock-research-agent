"""Routes that only a page served by this API on this machine may use. The API has no login, and
any website open in the same browser can send requests to localhost."""

import re
from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

# A website whose name is made to point at 127.0.0.1 (DNS rebinding) passes for the API's own
# page in the browser, but its requests still carry its name here.
_THIS_MACHINE = re.compile(r"(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?")
# Several times the longest note, however its characters are escaped.
MAX_BODY_BYTES = 10_000


class LocalRoute(APIRoute):
    """Refuses a request before its body is read."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def checked(request: Request) -> Response:
            _check(request)
            try:
                return await handle(request)
            except RequestValidationError as error:
                # Without what was sent: half an emoji, as a cut text can end in, cannot be sent
                # back and would turn this answer into a 500.
                raise RequestValidationError(
                    [{k: v for k, v in one.items() if k != "input"} for one in error.errors()]
                ) from None

        return checked


def _check(request: Request) -> None:
    host = request.headers.get("host", "").lower()
    if not _THIS_MACHINE.fullmatch(host):
        raise HTTPException(403, "this is served to this machine only, as localhost or 127.0.0.1")
    if request.method in ("GET", "HEAD"):
        return
    # Every browser names the page's origin when it writes; a command on this machine need not.
    origin = request.headers.get("origin")
    if origin is not None and origin.lower() not in (f"http://{host}", f"https://{host}"):
        raise HTTPException(403, "another website may not write here")
    # A form or a plain-text request could be sent from another website without being asked first.
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/json":
        raise HTTPException(415, "send this as application/json")
    length = request.headers.get("content-length", "")
    # A body sent in chunks is read to its end, whatever length is named beside it.
    if "transfer-encoding" in request.headers or not length.isascii() or not length.isdigit():
        raise HTTPException(411, "send the length of the body")
    if int(length) > MAX_BODY_BYTES:
        raise HTTPException(413, f"the body is longer than {MAX_BODY_BYTES:,} bytes")
