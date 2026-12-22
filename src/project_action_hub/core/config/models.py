"""The typed settings every config file is validated against.

The models have no defaults: configs/config.json holds every value, so nothing is hard-coded here and a missing key
fails at startup instead of silently taking a default.
"""

import re
from enum import StrEnum
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationInfo, field_validator


class Environment(StrEnum):
    DEV = "dev"
    STAGE = "stage"
    PROD = "prod"


class Section(BaseModel):
    """Base for every settings section: unknown keys are refused and values can't be changed after loading.
    A validation error never quotes the value: it may be a secret."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class AppSettings(Section):
    name: str = Field(min_length=1)


class PathsSettings(Section):
    """Runtime folders. `root` is relative to the project folder (the config folder's parent); the others are
    relative to `root`. Any of them can be absolute."""

    root: str
    metadata_dir: str  # SQLite database and lock files
    input_dir: str
    output_dir: str
    logs_dir: str


class LoggingSettings(Section):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"]
    console_format: Literal["text", "json"]
    retention_days: int = Field(ge=1)  # daily log files kept
    service_name: str = Field(min_length=1)  # ECS service.name: tells apps apart in a shared log index
    quiet_loggers: tuple[str, ...]  # third-party loggers kept at WARNING and above


class TasksSettings(Section):
    lock_enabled: bool  # off: no slot locks, every ready run starts at once
    max_concurrent: int = Field(ge=1)  # runs at once across every worker sharing metadata_dir
    rate_limit_per_minute: int = Field(ge=0)  # run starts per minute; 0 = no limit
    max_attempts: int = Field(ge=1)  # a retryable failure is retried until this many attempts
    retry_backoff_seconds: float = Field(ge=0)  # wait before attempt 2; doubles for each later attempt
    timeout_seconds: float = Field(ge=0)  # a run still going after this is stopped; 0 = no limit
    poll_seconds: float = Field(gt=0)  # how often the worker checks the queue
    cancel_grace_seconds: float = Field(ge=0)  # a running run asked to cancel is stopped after this
    history_keep_days: int = Field(ge=1)  # finished runs are deleted after this

    def retry_delay_seconds(self, attempt: int) -> float:
        """How long a run waits to start again after its attempt number `attempt`, counted from 1, failed."""
        return float(self.retry_backoff_seconds * 2 ** (attempt - 1))


class ServerSettings(Section):
    """The API and web UI servers. Both bind `host`; a host other than loopback needs `api_token` for the API, and
    the web UI refuses one (put it behind a reverse proxy that authenticates)."""

    host: str = Field(min_length=1)
    api_port: int = Field(ge=1, le=65535)
    web_port: int = Field(ge=1, le=65535)
    allowed_hosts: tuple[str, ...] = Field(min_length=1)  # Host headers accepted; also the web UI's allowed origins
    api_token: str  # bearer token the API requires when set; a secret: secrets.json or APP__SERVER__API_TOKEN


class HubSettings(Section):
    """Where ActionHub finds the task contract: the folder with repos.json, the schemas and validate.py. Relative to
    the project folder (the config folder's parent), or absolute."""

    contract_dir: str = Field(min_length=1)


class WebhookSettings(Section):
    """One service's webhook. Its URL is checked as a whole, so an enabled one can only be https on the service's own
    hosts. The URL is a secret: secrets.json or an APP__ variable."""

    url_pattern: ClassVar[re.Pattern[str]]
    url_example: ClassVar[str]

    enabled: bool
    webhook_url: SecretStr

    @field_validator("webhook_url")
    @classmethod
    def _check_url(cls, value: SecretStr, info: ValidationInfo) -> SecretStr:
        if not info.data.get("enabled"):
            return value
        url = value.get_secret_value()
        if not url:
            raise ValueError("it's empty, but this alert is enabled")
        if not cls.url_pattern.fullmatch(url):
            raise ValueError(f"it isn't a webhook URL like {cls.url_example}")
        return value


class DiscordSettings(WebhookSettings):
    url_pattern = re.compile(
        r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v[0-9]+/)?webhooks/[0-9]+/[A-Za-z0-9_-]+"
    )
    url_example = "https://discord.com/api/webhooks/<id>/<token>"


class SlackSettings(WebhookSettings):
    url_pattern = re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9]+/[A-Za-z0-9]+/[A-Za-z0-9]+")
    url_example = "https://hooks.slack.com/services/<team>/<app>/<token>"


class AlertsSettings(Section):
    """Messages to a webhook when a run ends for good. The worker sends them."""

    discord: DiscordSettings
    slack: SlackSettings
    on_success: bool  # also for runs that succeeded; failed ones always
    error_excerpt: bool  # include the run's error, which can quote what the task printed
    # The web UI's address, for a link to the run's page; "": no link.
    base_url: str = Field(pattern=r"^(https?://[A-Za-z0-9.:\[\]-]+(/[A-Za-z0-9._~/-]*)?)?$")

    @property
    def every_service(self) -> dict[str, WebhookSettings]:
        """Service → its settings, enabled or not: every field that holds a webhook."""
        return {
            name: getattr(self, name)
            for name, field in type(self).model_fields.items()
            if isinstance(field.annotation, type) and issubclass(field.annotation, WebhookSettings)
        }

    @property
    def webhooks(self) -> dict[str, SecretStr]:
        """Service → its webhook URL, for the enabled ones."""
        return {name: webhook.webhook_url for name, webhook in self.every_service.items() if webhook.enabled}

    @property
    def services(self) -> tuple[str, ...]:
        return tuple(self.webhooks)


class Settings(Section):
    app: AppSettings
    paths: PathsSettings
    logging: LoggingSettings
    tasks: TasksSettings
    server: ServerSettings
    hub: HubSettings
    alerts: AlertsSettings
