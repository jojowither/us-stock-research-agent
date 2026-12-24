"""What each earnings command needs from the environment."""

from pydantic import Field, SecretStr, field_validator

from earnings_signals.signals import VALIDATED_MODEL
from stock_agent.settings import DatabaseSettings, ModelSettings


class CallIngestSettings(DatabaseSettings):
    """What ingesting transcripts and EPS results needs: the database and an API key."""

    alpha_vantage_key: SecretStr = Field(default=SecretStr(""), validate_default=True)

    @field_validator("alpha_vantage_key")
    @classmethod
    def must_have_a_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError(
                "ALPHA_VANTAGE_KEY is not set. Copy your free key from "
                "https://www.alphavantage.co/support/#api-key into .env."
            )
        return value


class AnnouncementIngestSettings(DatabaseSettings):
    """What ingesting earnings releases needs: the database and a name for the SEC."""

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


class ReadingSettings(DatabaseSettings, ModelSettings):
    """What reading calls needs: the database, and the model's provider and credentials."""

    # Not the agent's model: the validation rests on this one's knowledge cutoff (ADR 0008).
    signals_model: str = VALIDATED_MODEL
