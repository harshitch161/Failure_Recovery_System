"""Application settings, loaded from environment variables (and an optional .env file).

Secrets (connection strings) are ``SecretStr`` so they never appear in ``repr()`` or logs.
Missing required settings make the app fail fast at startup instead of at first use.
"""

import os
import re
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_OPERATOR_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")


def parse_operator_keys(raw: str) -> dict[str, str]:
    """Parse ``"name:key,name2:key2"`` into ``{key: name}``. Raises ``ValueError`` if malformed."""
    keys: dict[str, str] = {}
    for entry in filter(None, (part.strip() for part in raw.split(","))):
        name, sep, key = entry.partition(":")
        if not sep or not _OPERATOR_NAME.fullmatch(name) or len(key) < 16:
            raise ValueError(
                "OPERATOR_API_KEYS must be comma-separated 'name:key' pairs; names use "
                "[A-Za-z0-9._-], keys are at least 16 characters"
            )
        keys[key] = name
    return keys


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # RESCUEAI_ENV_FILE="" disables the file (the test-suite does this so a developer's
        # local .env can never change test behaviour). Real environment variables always win.
        env_file=os.environ.get("RESCUEAI_ENV_FILE", ".env") or None,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    environment: Literal["local", "test", "production"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    # None => human-readable console logs locally, JSON everywhere else.
    log_json: bool | None = None

    database_url: SecretStr
    redis_url: SecretStr

    # Celery broker. Defaults to REDIS_URL; override only to use a different Redis DB/instance.
    celery_broker_url: SecretStr | None = None

    # Startup behaviour: wait (with backoff) for PostgreSQL and Redis, then FAIL FAST with a clear
    # error instead of serving a broken app. The container orchestrator then restarts us.
    startup_check_enabled: bool = True
    startup_max_wait_seconds: float = Field(default=30.0, ge=0, le=600)

    # Default retry budget for new jobs (a request may override it within 1..10).
    default_max_attempts: int = Field(default=5, ge=1, le=10)

    # Upper bound for each dependency probe in /health, so a hung dependency
    # cannot hang the health endpoint (and any orchestrator probing it).
    health_check_timeout_seconds: float = Field(default=2.0, gt=0, le=30)
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=10, ge=0, le=100)

    # ---- Recovery policy (deterministic; never decided by the LLM) ----
    retry_base_delay_seconds: float = Field(default=2.0, gt=0, le=3600)
    retry_max_delay_seconds: float = Field(default=300.0, gt=0, le=86400)
    # Extra attempts granted by one manual retry (capped by the 10-attempt hard ceiling).
    manual_retry_extra_attempts: int = Field(default=3, ge=1, le=10)

    # ---- Worker / execution ----
    # Soft limit raises inside the handler (attempt => TIMED_OUT, retryable); the hard limit kills
    # the worker child (attempt => INTERRUPTED via the stale-job sweeper).
    task_soft_time_limit_seconds: int = Field(default=60, ge=1, le=3600)
    task_hard_time_limit_seconds: int = Field(default=90, ge=2, le=7200)
    heartbeat_interval_seconds: float = Field(default=5.0, gt=0, le=300)
    # A RUNNING job whose heartbeat is older than this is considered abandoned (worker crash).
    stale_running_after_seconds: int = Field(default=60, ge=5, le=86400)
    # A QUEUED job not picked up within this window is re-dispatched (lost broker message).
    stale_queued_after_seconds: int = Field(default=600, ge=10, le=86400)
    # Simulation knobs for demo jobs. "crash" kills the worker process; never in production.
    simulation_allow_crash: bool = True
    # Real outbound HTTP for api_call jobs only to these hosts (SSRF guard). Empty => simulated.
    api_call_allowed_hosts: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # ---- Dispatcher (outbox relay + retry scheduler + stale-job sweeper) ----
    dispatcher_poll_interval_seconds: float = Field(default=1.0, gt=0, le=60)
    dispatcher_sweep_interval_seconds: float = Field(default=15.0, gt=0, le=3600)
    outbox_batch_size: int = Field(default=100, ge=1, le=1000)

    # ---- AI analysis (advisory only) ----
    openai_api_key: SecretStr | None = None  # unset => deterministic fallback only
    openai_model: str = "gpt-5-mini"
    openai_base_url: str | None = None
    ai_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    ai_max_output_tokens: int = Field(default=1200, ge=64, le=16000)
    ai_max_input_chars: int = Field(default=12000, ge=500, le=200000)
    ai_daily_token_budget: int = Field(default=200_000, ge=0)  # 0 => unlimited
    ai_auto_analyze: bool = True  # analyze automatically when a job ends FAILED / DEAD_LETTER
    ai_circuit_failure_threshold: int = Field(default=5, ge=1, le=100)
    ai_circuit_open_seconds: int = Field(default=60, ge=1, le=3600)

    # ---- Authentication for privileged actions (retry / cancel / analyze / feedback) ----
    # Comma-separated "name:key" pairs, e.g. "alice:3f9c...,ci-bot:a81b...". Keys >= 16 chars.
    # Empty => privileged endpoints are open ONLY when ENVIRONMENT is local/test (anonymous actor).
    operator_api_keys: SecretStr | None = None

    # ---- HTTP hardening ----
    max_request_body_bytes: int = Field(default=65_536, ge=1024, le=10_485_760)
    cors_allow_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)

    @field_validator("database_url")
    @classmethod
    def _require_psycopg_driver(cls, value: SecretStr) -> SecretStr:
        # A bare "postgresql://" makes SQLAlchemy look for psycopg2, which we don't install.
        if not value.get_secret_value().startswith("postgresql+psycopg://"):
            raise ValueError("DATABASE_URL must start with 'postgresql+psycopg://'")
        return value

    @field_validator("redis_url", "celery_broker_url")
    @classmethod
    def _require_redis_scheme(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value().startswith(("redis://", "rediss://")):
            raise ValueError("Redis URLs must start with 'redis://' or 'rediss://'")
        return value

    @field_validator("api_call_allowed_hosts", "cors_allow_origins", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        # Environment variables are plain strings: accept "a,b,c".
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("openai_api_key", "operator_api_keys", mode="before")
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("operator_api_keys")
    @classmethod
    def _validate_operator_keys(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            parse_operator_keys(value.get_secret_value())  # raises ValueError if malformed
        return value

    @model_validator(mode="after")
    def _hard_limit_exceeds_soft(self) -> "Settings":
        if self.task_hard_time_limit_seconds <= self.task_soft_time_limit_seconds:
            raise ValueError(
                "TASK_HARD_TIME_LIMIT_SECONDS must exceed TASK_SOFT_TIME_LIMIT_SECONDS"
            )
        if self.stale_running_after_seconds <= self.heartbeat_interval_seconds * 2:
            raise ValueError(
                "STALE_RUNNING_AFTER_SECONDS must exceed 2 x HEARTBEAT_INTERVAL_SECONDS"
            )
        return self

    @property
    def operator_keys(self) -> dict[str, str]:
        """``{api_key: operator_name}``; empty when no keys are configured."""
        if self.operator_api_keys is None:
            return {}
        return parse_operator_keys(self.operator_api_keys.get_secret_value())

    @property
    def ai_enabled(self) -> bool:
        return self.openai_api_key is not None

    @property
    def broker_url(self) -> str:
        """Celery broker URL (the explicit override, otherwise REDIS_URL)."""
        return (self.celery_broker_url or self.redis_url).get_secret_value()

    @property
    def use_json_logs(self) -> bool:
        if self.log_json is not None:
            return self.log_json
        return self.environment != "local"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # required fields are read from the environment
