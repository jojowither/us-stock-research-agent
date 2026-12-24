import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

PAGE = Path(__file__).parents[1] / "ui" / "app.py"


@pytest.fixture
def api(monkeypatch):
    """A stand-in API: answers every question with `reply`, and records the questions."""

    class Api(BaseHTTPRequestHandler):
        reply: tuple[int, bytes] = (200, b"{}")
        questions: list[str] = []

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            Api.questions.append(json.loads(body)["question"])
            status, content = Api.reply
            self.send_response(status)
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("STOCK_API_URL", f"http://127.0.0.1:{server.server_port}")
    yield Api
    server.shutdown()
    server.server_close()


def ask(question: str) -> AppTest:
    page = AppTest.from_file(str(PAGE), default_timeout=20).run()
    page.text_input[0].set_value(question)
    return page.button[0].click().run()


def test_an_answer_is_shown_with_its_sources_and_dollar_signs_as_written(api):
    text = "Revenue rose from US$391.0 billion to US$416.2 billion."
    reply = {"answer": {"text": text}, "sources": ["AAPL revenue FY2025: 416,161,000,000 USD"]}
    api.reply = (200, json.dumps(reply).encode())

    page = ask("What was Apple's revenue?")

    assert not page.exception
    assert api.questions == ["What was Apple's revenue?"]
    assert page.markdown[0].value == text.replace("$", "\\$")
    assert page.markdown[1].value == "- AAPL revenue FY2025: 416,161,000,000 USD"


@pytest.mark.parametrize(
    ("status", "content", "expected"),
    [
        (502, b'{"detail": "the model request failed"}', "the model request failed"),
        (503, b'{"detail": "no Companies are stored yet"}', "no Companies are stored yet"),
        (422, b'{"detail": [{"msg": "too long"}]}', "refused the question"),
        (500, b"Internal Server Error", "HTTP 500"),
        (200, b"<html></html>", "cannot read"),
        (200, b"{}", "cannot read"),
    ],
)
def test_a_failure_is_explained(api, status, content, expected):
    api.reply = (status, content)

    page = ask("What was Apple's revenue?")

    assert not page.exception
    assert expected in page.error[0].value


def test_an_api_that_is_not_running_is_explained(monkeypatch):
    monkeypatch.setenv("STOCK_API_URL", "http://127.0.0.1:1")

    page = ask("What was Apple's revenue?")

    assert not page.exception
    assert "cannot be reached" in page.error[0].value


def test_a_lost_connection_is_explained(monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as server:

        def hang_up():
            server.accept()[0].close()

        threading.Thread(target=hang_up, daemon=True).start()
        monkeypatch.setenv("STOCK_API_URL", f"http://127.0.0.1:{server.getsockname()[1]}")
        page = ask("What was Apple's revenue?")

    assert not page.exception
    assert "connection to the API was lost" in page.error[0].value


def test_an_api_that_never_answers_is_given_up_on(monkeypatch, silent_server):
    monkeypatch.setenv("STOCK_API_URL", silent_server)
    monkeypatch.setenv("STOCK_API_TIMEOUT", "0.3")

    page = ask("What was Apple's revenue?")

    assert not page.exception
    assert "no answer within 0.3 seconds" in page.error[0].value


def test_a_blank_question_is_not_sent(api):
    page = ask("   ")

    assert api.questions == []
    assert page.warning[0].value == "Type a question first."


def test_the_page_says_that_earnings_calls_have_their_own_page(api):
    page = AppTest.from_file(str(PAGE), default_timeout=20).run()

    assert "Earnings calls are not covered here" in page.caption[1].value
    (link,) = page.get("page_link")
    assert (link.proto.label, link.proto.page) == ("Earnings signals", "signals")
