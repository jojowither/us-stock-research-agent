"""What each earnings command needs from the environment."""

from pydantic import Field, SecretStr, field_validator

from earnings_signals.signals import VALIDATED_MODEL
from stock_agent.settings import DatabaseSettings, ModelSettings


class CallIngestSettings(DatabaseSettings):
    """What ingesting transcripts and EPS results needs: the database and an API key."""

    alpha_vantage_key: SecretStr = Field(default=SecretStr(""), validate_default=True)
    # The free plan's; more in a month on a paid plan.
    alpha_vantage_daily_requests: int = Field(default=25, ge=1)

    @field_validator("alpha_vantage_key")
    @classmethod
    def must_have_a_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError(
                "ALPHA_VANTAGE_KEY is not set. Copy your free key from "
                "https://www.alphavantage.co/support/#api-key into .env."
            )
        return value


class ReadingSettings(DatabaseSettings, ModelSettings):
    """What reading calls needs: the database, and the model's provider and credentials."""

    # Not the agent's model: the validation rests on this one's knowledge cutoff (ADR 0008).
    signals_model: str = VALIDATED_MODEL

    @field_validator("signals_model")
    @classmethod
    def must_not_name_a_provider(cls, value: str) -> str:
        if ":" in value or not value.strip():
            raise ValueError(
                "SIGNALS_MODEL must be a model name without a provider, like "
                f"{VALIDATED_MODEL}; STOCK_AGENT_MODEL's prefix picks the provider"
            )
        return value
