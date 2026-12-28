"""A stand-in API for the Streamlit pages, and a made-up Validation Report."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from streamlit.testing.v1 import AppTest

APP = Path(__file__).parents[1] / "ui" / "app.py"
SIGNALS, VALIDATION = "signals_page.py", "validation_page.py"


@pytest.fixture
def api(monkeypatch):
    """A stand-in API serving `replies` by path; records each path with its query."""

    class Api(BaseHTTPRequestHandler):
        replies: dict[str, tuple[int, bytes]] = {}
        requests: list[str] = []

        def do_GET(self):
            Api.requests.append(self.path)
            status, content = Api.replies[urlsplit(self.path).path]
            self.send_response(status)
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format, *args):
            pass

        @classmethod
        def serve(cls, path: str, body: object, status: int = 200) -> None:
            cls.replies[path] = (status, json.dumps(body).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("STOCK_API_URL", f"http://127.0.0.1:{server.server_port}")
    yield Api
    server.shutdown()
    server.server_close()


def open_page(name: str) -> AppTest:
    page = AppTest.from_file(str(APP), default_timeout=20).run()
    return page.switch_page(name).run()


def words(page: AppTest) -> str:
    assert not page.exception
    elements = [*page.markdown, *page.caption, *page.text, *page.info, *page.warning, *page.error]
    return "\n".join(element.value for element in elements)


def result(rule: str, spread, low, high, weeks="all", days=5) -> dict:
    return {
        "rule": rule,
        "weeks": weeks,
        "trading_days": days,
        "avoided": 12,
        "kept": 34,
        "avoided_mean": None if spread is None else -spread,
        "kept_mean": 0.25,
        "spread": spread,
        "spread_low": low,
        "spread_high": high,
        "avoided_lagging_share": None if spread is None else 0.55,
        "kept_mean_after_costs": 0.05,
        "kept_mean_after_hedged_costs": -0.15,
    }


def improvement(change, low, high, newly_avoided=14, weeks="all", days=5) -> dict:
    return {
        "weeks": weeks,
        "trading_days": days,
        "spread_change": change,
        "low": low,
        "high": high,
        "newly_avoided": newly_avoided,
    }


def measured(ticker="NVDA", **changes) -> dict:
    return {
        "ticker": ticker,
        "fiscal_quarter": "2027Q3",
        "announced_at": "2026-11-18T01:20:00Z",
        "entry_day": "2026-11-18",
        "main": {
            "trading_days": 5,
            "exit_day": "2026-11-25",
            "own": -4.125,
            "peers_mean": 1.5,
            "relative": -5.625,
        },
        "secondary": None,
        "peers": [
            {"ticker": "AMD", "percent": -1.0, "announced": False},
            {"ticker": "AVGO", "percent": 4.0, "announced": True},
        ],
        "relative_without_announcing": -3.125,
        "beta": 1.25,
        "relative_beta_adjusted": -6.0,
        "signals": [{"kind": "guidance_cut", "new_in_call": True}],
        "eps_condition": {
            "basis": "non_gaap",
            "low": "0.95",
            "high": "1.05",
            "reported": "1.08",
            "against": "above",
            "not_known": None,
            "waits_for": None,
        },
        "eps": {"reported": "1.10", "estimated": "1.00"},
        "eps_pair_basis": "same",
        "eps_pair_not_shown": None,
        "release_guidance": "maintained",
        "outlook": "maintained",
        "next_quarter_change": None,
        "reaction": 1.5,
        "reaction_vs_peers": 0.5,
        "caution_score": 3,
        "avoided_by": ["baseline_plus_signals", "signals_only"],
        "avoided_by_old_definition": None,
        "avoided_with_new_period_outlook": None,
        "avoided_with_analysts_estimate": False,
        "read_at": "2026-12-20T09:30:00Z",
        "in_time": False,
        "opening_gap": -2.5,
        "cost_percent": 0.31,
        **changes,
    }


def report(*results: dict, **changes) -> dict:
    return {
        "created_at": "2026-12-24T10:00:00Z",
        "announced_from": "2026-04-01",
        "announced_to": "2026-11-20",
        "calls": 46,
        "excluded": {"no price": 3, "no estimate": 4},
        "position_usd": 1_000_000,
        "models": ["made-up-model"],
        "results": list(results),
        "improvements": [improvement(0.6, -0.4, 1.5)],
        "in_time_results": [],
        "in_time_improvement": improvement(None, None, None, newly_avoided=0),
        "checks": [],
        "measured": [],
        "notes": [],
        **changes,
    }
