from dataclasses import dataclass, field

import httpx
import pytest
from langfuse.api import NotFoundError
from langfuse.api.core.api_error import ApiError

from stock_agent.prompt import PROMPT_NAME
from stock_agent.prompt_push import main

FIRST_LINE = "You answer questions about US companies' reported financials."


@dataclass
class Version:
    prompt: str
    version: int
    labels: list[str]


@dataclass
class FakeLangfuse:
    """Langfuse's prompt store for one project, holding versions of the instructions."""

    versions: list[Version] = field(default_factory=list)
    error: Exception | None = None

    def get_prompt(self, name: str, **options) -> Version:
        assert name == PROMPT_NAME
        assert options["label"] == "production"
        if self.error is not None:
            raise self.error
        for version in reversed(self.versions):
            if "production" in version.labels:
                return version
        raise NotFoundError(body={"message": "Prompt not found"})

    def create_prompt(self, *, name: str, prompt: str, labels: list[str], **options) -> Version:
        assert name == PROMPT_NAME
        assert options.get("type", "text") == "text"
        for old in self.versions:
            for label in labels:
                if label in old.labels:
                    old.labels.remove(label)
        created = Version(prompt, len(self.versions) + 1, list(labels))
        self.versions.append(created)
        return created


@pytest.fixture
def langfuse_keys(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")


def test_the_first_push_creates_version_1_as_production(langfuse_keys, capfd):
    langfuse = FakeLangfuse()

    assert main(["push"], langfuse=langfuse) == 0

    [created] = langfuse.versions
    assert created.version == 1
    assert created.labels == ["production"]
    assert created.prompt.startswith(FIRST_LINE)
    assert capfd.readouterr().out == (
        f"Pushed {PROMPT_NAME} version 1 and labelled it production.\n"
    )


def test_changed_instructions_become_a_new_production_version(langfuse_keys, capfd):
    langfuse = FakeLangfuse([Version("Older instructions.", 1, ["production"])])

    assert main(["push"], langfuse=langfuse) == 0

    assert [v.labels for v in langfuse.versions] == [[], ["production"]]
    assert langfuse.versions[1].prompt.startswith(FIRST_LINE)
    assert "version 2" in capfd.readouterr().out


def test_unchanged_instructions_create_no_version(langfuse_keys, capfd):
    langfuse = FakeLangfuse()
    assert main(["push"], langfuse=langfuse) == 0
    capfd.readouterr()

    assert main(["push"], langfuse=langfuse) == 0

    assert len(langfuse.versions) == 1
    assert capfd.readouterr().out == (
        f"{PROMPT_NAME} is unchanged; production stays at version 1.\n"
    )


@pytest.mark.parametrize(
    ("variable", "missing"),
    [
        ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"),
        ("LANGFUSE_SECRET_KEY", "LANGFUSE_PUBLIC_KEY"),
    ],
)
def test_push_needs_both_langfuse_keys(monkeypatch, capfd, variable, missing):
    monkeypatch.setenv(variable, "set")
    # Left empty in .env, the other key is as good as unset.
    monkeypatch.setenv(missing, " ")
    langfuse = FakeLangfuse(error=AssertionError("Langfuse must not be called"))

    exit_code = main(["push"], langfuse=langfuse)

    err = capfd.readouterr().err
    assert exit_code == 2
    assert err == f"stock-prompt: {missing} is not set. Copy .env.example to .env and fill it in.\n"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            ApiError(status_code=401, body={"message": "Invalid credentials.\nCheck your keys."}),
            "stock-prompt: Langfuse refused the push (HTTP 401: Invalid credentials.)",
        ),
        (
            httpx.ConnectError("[Errno 61] Connection refused"),
            "stock-prompt: cannot reach Langfuse at https://jp.cloud.langfuse.com "
            "([Errno 61] Connection refused)",
        ),
    ],
    ids=["refused", "unreachable"],
)
def test_a_failed_push_explains_itself_in_one_line(langfuse_keys, capfd, error, expected):
    exit_code = main(["push"], langfuse=FakeLangfuse(error=error))

    err = capfd.readouterr().err
    assert exit_code == 1
    assert err == expected + "\n"
    assert "sk-lf-test" not in err


def test_push_rejects_a_malformed_langfuse_url(langfuse_keys, monkeypatch, capfd):
    monkeypatch.setenv("LANGFUSE_BASE_URL", "jp.cloud.langfuse.com")
    langfuse = FakeLangfuse(error=AssertionError("Langfuse must not be called"))

    exit_code = main(["push"], langfuse=langfuse)

    assert exit_code == 2
    assert capfd.readouterr().err == (
        "stock-prompt: LANGFUSE_BASE_URL must be an http(s) URL such as "
        "https://jp.cloud.langfuse.com, got 'jp.cloud.langfuse.com'\n"
    )


def test_push_with_both_keys_missing_names_both(capfd):
    exit_code = main(["push"], langfuse=FakeLangfuse(error=AssertionError("not called")))

    assert exit_code == 2
    assert capfd.readouterr().err == (
        "stock-prompt: LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are not set. "
        "Copy .env.example to .env and fill it in.\n"
    )
