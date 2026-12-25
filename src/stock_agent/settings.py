from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, PrivateAttr, SecretStr, field_validator, model_validator
from pydantic_core import ErrorDetails
from pydantic_settings import BaseSettings, SettingsConfigDict

GOOGLE_PROVIDER_PREFIX = "google:"
EMBEDDING_MODEL_NAME = "gemini-embedding-2"
# Selects a deterministic fake embedding model, so end-to-end tests run without Google.
TEST_EMBEDDING_MODEL = "test"
GOOGLE_CLOUD_PROVIDER_PREFIX = "google-cloud:"
# The region of this project's Langfuse; CI pushes the prompt there without further setup.
LANGFUSE_DEFAULT_BASE_URL = "https://jp.cloud.langfuse.com"


@dataclass(frozen=True)
class ApiKeyAuth:
    """Reach Gemini through the Gemini API with a Google AI Studio key."""

    api_key: SecretStr


@dataclass(frozen=True)
class ServiceAccountAuth:
    """Reach Gemini through Vertex AI with a service account key file."""

    key_file: Path
    location: str


type Auth = ApiKeyAuth | ServiceAccountAuth


@dataclass(frozen=True)
class LangfuseSettings:
    """Where traces and prompts live: a Langfuse project's keys and its region's URL."""

    public_key: str
    secret_key: SecretStr
    base_url: str


class DatabaseSettings(BaseSettings):
    """What the MCP server needs: where the Financial Facts are stored."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # A default plus a validator rather than a required field: the message can then
    # say what to do, and type checkers accept `Settings()` without arguments.
    database_url: str = Field(default="", validate_default=True)

    @field_validator("database_url")
    @classmethod
    def must_name_the_database(cls, value: str) -> str:
        if not value.strip():
            raise _missing("DATABASE_URL")
        return value


class BackupSettings(DatabaseSettings):
    """What backups need: the database, and the folder they are kept in."""

    backup_dir: Path = Field(default=Path(), validate_default=True)

    @field_validator("backup_dir")
    @classmethod
    def must_be_a_folder_outside_git(cls, value: Path) -> Path:
        if value == Path():
            raise _missing("BACKUP_DIR")
        try:
            folder = value.expanduser().resolve()
        except RuntimeError as error:
            raise ValueError(f"BACKUP_DIR: {value} names a user without a home folder") from error
        # Not created here: a missing folder can be a Drive that is not running.
        if not folder.is_dir():
            raise ValueError(f"BACKUP_DIR: there is no folder {folder}")
        if any((parent / ".git").exists() for parent in (folder, *folder.parents)):
            raise ValueError(
                f"BACKUP_DIR: {folder} is inside a git repository, which real prices and "
                "transcripts must never enter; choose a folder outside it"
            )
        return folder


class LangfuseKeys(BaseSettings):
    """The Langfuse variables every command reads; a key left blank counts as unset."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_base_url: str = LANGFUSE_DEFAULT_BASE_URL

    @field_validator("langfuse_public_key", "langfuse_secret_key", mode="before")
    @classmethod
    def blank_is_unset(cls, value: object) -> object:
        # `LANGFUSE_PUBLIC_KEY=` copied from .env.example must not authenticate as "".
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("langfuse_base_url")
    @classmethod
    def must_be_a_web_url(cls, value: str) -> str:
        url = urlsplit(value)
        if url.scheme not in ("http", "https") or not url.hostname:
            raise ValueError(
                "LANGFUSE_BASE_URL must be an http(s) URL such as "
                f"{LANGFUSE_DEFAULT_BASE_URL}, got {value!r}"
            )
        return value

    @property
    def missing_langfuse_keys(self) -> list[str]:
        missing = []
        if self.langfuse_public_key is None:
            missing.append("LANGFUSE_PUBLIC_KEY")
        if self.langfuse_secret_key is None:
            missing.append("LANGFUSE_SECRET_KEY")
        return missing

    def _langfuse_settings(self) -> LangfuseSettings | None:
        if self.langfuse_public_key is None or self.langfuse_secret_key is None:
            return None
        return LangfuseSettings(
            public_key=self.langfuse_public_key,
            secret_key=self.langfuse_secret_key,
            base_url=self.langfuse_base_url,
        )


class PromptPushSettings(LangfuseKeys):
    """What pushing the instructions needs: the Langfuse project to push them to."""

    _langfuse: LangfuseSettings = PrivateAttr()

    @model_validator(mode="after")
    def must_have_both_keys(self) -> PromptPushSettings:
        langfuse = self._langfuse_settings()
        if langfuse is None:
            missing = self.missing_langfuse_keys
            verb = "is" if len(missing) == 1 else "are"
            raise ValueError(
                f"{' and '.join(missing)} {verb} not set. Copy .env.example to .env and fill it in."
            )
        self._langfuse = langfuse
        return self

    @property
    def langfuse(self) -> LangfuseSettings:
        """The Langfuse project to push to; validation guarantees both keys are set."""
        return self._langfuse


class ModelSettings(BaseSettings):
    """Which Gemini model to use and the credentials its provider needs; the embedding
    model shares them."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    stock_agent_model: str = "google:gemini-3.8-flash"
    google_api_key: SecretStr | None = None
    google_application_credentials: Path | None = None
    google_cloud_location: str = "global"
    stock_agent_embedding_model: Literal["gemini-embedding-2", "test"] = EMBEDDING_MODEL_NAME

    _auth: Auth = PrivateAttr()

    @field_validator("google_api_key", "google_application_credentials", mode="before")
    @classmethod
    def blank_is_not_set(cls, value: object) -> object:
        # `GOOGLE_API_KEY=` copied from .env.example is no key.
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("stock_agent_model")
    @classmethod
    def must_be_gemini(cls, value: str) -> str:
        if not value.startswith((GOOGLE_PROVIDER_PREFIX, GOOGLE_CLOUD_PROVIDER_PREFIX)):
            raise ValueError(
                "only Gemini models are supported; use "
                f"'{GOOGLE_PROVIDER_PREFIX}<model>' (API key) or "
                f"'{GOOGLE_CLOUD_PROVIDER_PREFIX}<model>' (service account), got {value!r}"
            )
        return value

    @model_validator(mode="after")
    def must_have_credentials_for_the_provider(self) -> ModelSettings:
        self._auth = self._resolve_auth()
        return self

    def _resolve_auth(self) -> Auth:
        if self.stock_agent_model.startswith(GOOGLE_CLOUD_PROVIDER_PREFIX):
            path = self.google_application_credentials
            if path is None:
                raise _missing("GOOGLE_APPLICATION_CREDENTIALS")
            if not path.expanduser().is_file():
                raise ValueError(
                    f"GOOGLE_APPLICATION_CREDENTIALS: no service account key file at {path}"
                )
            return ServiceAccountAuth(
                key_file=path.expanduser(), location=self.google_cloud_location
            )
        if self.google_api_key is None:
            raise _missing("GOOGLE_API_KEY")
        return ApiKeyAuth(api_key=self.google_api_key)

    @property
    def auth(self) -> Auth:
        """The credentials the model's provider needs; validation guarantees one is set."""
        return self._auth

    @property
    def gemini_model_name(self) -> str:
        return self.stock_agent_model.split(":", 1)[1]

    def environment(self) -> dict[str, str]:
        """These settings as the environment variables they are read from, for a process
        that starts with an environment of its own."""
        env = {
            "STOCK_AGENT_MODEL": self.stock_agent_model,
            "STOCK_AGENT_EMBEDDING_MODEL": self.stock_agent_embedding_model,
            "GOOGLE_CLOUD_LOCATION": self.google_cloud_location,
        }
        if self.google_api_key is not None:
            env["GOOGLE_API_KEY"] = self.google_api_key.get_secret_value()
        if self.google_application_credentials is not None:
            env["GOOGLE_APPLICATION_CREDENTIALS"] = str(self.google_application_credentials)
        return env


class SecSettings(DatabaseSettings):
    """What reading from the SEC needs: the database, and a name to identify itself with."""

    sec_user_agent: str = Field(default="", validate_default=True)

    @field_validator("sec_user_agent")
    @classmethod
    def must_identify_the_requester(cls, value: str) -> str:
        if not value.strip():
            raise ValueError(
                "SEC_USER_AGENT is not set. The SEC requires a name and contact email in "
                "every request, e.g. SEC_USER_AGENT='Jane Doe jane@example.com'."
            )
        return value


class IngestSettings(SecSettings, ModelSettings):
    """What Ingestion needs: the database, how to identify itself to the SEC, and the
    model credentials that embed Passages."""


class PriceIngestSettings(DatabaseSettings):
    """What price Ingestion needs: the database and a Tiingo API token."""

    tiingo_api_key: SecretStr = Field(default=SecretStr(""), validate_default=True)

    @field_validator("tiingo_api_key")
    @classmethod
    def must_have_a_token(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError(
                "TIINGO_API_KEY is not set. Copy your API token from "
                "https://www.tiingo.com/account/api/token into .env."
            )
        return value


class Settings(DatabaseSettings, LangfuseKeys, ModelSettings):
    """What the CLI needs: the database plus the model and its credentials."""

    @property
    def langfuse(self) -> LangfuseSettings | None:
        """The Langfuse project to trace to, or None when either key is missing."""
        return self._langfuse_settings()

    @property
    def missing_langfuse_key(self) -> str | None:
        """The Langfuse key left unset when only the other one is set: likely a mistake."""
        missing = self.missing_langfuse_keys
        return missing[0] if len(missing) == 1 else None


class ApiSettings(Settings):
    """What the API needs: the CLI's settings, and the web page to serve, if any."""

    web_dir: Path | None = None

    @field_validator("web_dir", mode="before")
    @classmethod
    def blank_is_no_page(cls, value: object) -> object:
        # Path("") is the current folder, which must not be served.
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("web_dir")
    @classmethod
    def must_hold_the_built_page(cls, value: Path | None) -> Path | None:
        if value is not None and not (value / "index.html").is_file():
            raise ValueError(f"no built page (index.html) in {value}")
        return value


def explain(problem: ErrorDetails) -> str:
    """One readable line for a settings validation problem."""
    message = problem["msg"].removeprefix("Value error, ")
    # Cross-field checks have no single field, so their message names the variable itself.
    if not problem["loc"]:
        return message
    field = str(problem["loc"][0]).upper()
    # Field validators whose message already names the variable need no prefix.
    return message if message.startswith(field) else f"{field}: {message}"


def _missing(variable: str) -> ValueError:
    return ValueError(f"{variable} is not set. Copy .env.example to .env and fill it in.")
