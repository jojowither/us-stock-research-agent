"""What the two earnings pages say when the API fails."""

import pytest
from ui_fixtures import (
    APP,
    SIGNALS,
    VALIDATION,
    open_page,
)


@pytest.mark.parametrize("page", [SIGNALS, VALIDATION])
def test_an_api_that_is_not_running_is_explained(monkeypatch, page):
    monkeypatch.setenv("STOCK_API_URL", "http://127.0.0.1:1")

    opened = open_page(page)

    assert not opened.exception
    assert "cannot be reached" in opened.error[0].value


@pytest.mark.parametrize("page", [SIGNALS, VALIDATION])
def test_an_api_that_never_answers_is_given_up_on(monkeypatch, silent_server, page):
    monkeypatch.setenv("STOCK_API_URL", silent_server)
    monkeypatch.syspath_prepend(APP.parent)
    monkeypatch.setattr("api_client.READ_TIMEOUT", 0.3)

    opened = open_page(page)

    assert not opened.exception
    assert "no answer within 0.3 seconds" in opened.error[0].value


@pytest.mark.parametrize(
    ("status", "content", "expected"),
    [
        (503, b'{"detail": "no data; run `uv run signals-read`"}', "No data; run `uv run"),
        (404, b'{"detail": "Not Found"}', "older than this page"),
        (500, b"Internal Server Error", "HTTP 500"),
        (422, b'{"detail": [{"msg": "bad group"}]}', "HTTP 422"),
        (200, b"<html></html>", "cannot read"),
        (200, b"[]", "cannot read"),
        (200, b'{"calls": [{}], "results": [{}]}', "cannot read"),
    ],
)
@pytest.mark.parametrize(
    ("page", "path"), [(SIGNALS, "/signals/calls"), (VALIDATION, "/signals/validation")]
)
def test_a_failure_is_explained(api, page, path, status, content, expected):
    api.replies[path] = (status, content)

    opened = open_page(page)

    assert not opened.exception
    assert expected in opened.error[0].value


def test_no_validation_yet_says_what_to_run(api):
    api.serve("/signals/validation", {"detail": "none yet; run `uv run signals-validate`"}, 404)

    page = open_page(VALIDATION)

    assert not page.error
    assert "signals-validate" in page.info[0].value
