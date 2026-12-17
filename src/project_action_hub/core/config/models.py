"""The typed settings every config file is validated against.

The models have no defaults: configs/config.json holds every value, so nothing is hard-coded here and a missing key
fails at startup instead of silently taking a default.
"""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Environment(StrEnum):
    DEV = "dev"
    STAGE = "stage"
    PROD = "prod"


class Section(BaseModel):
    """Base for every settings section: unknown keys are refused and values can't be changed after loading."""

    model_config = ConfigDict(extra="forbid", frozen=True)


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


class Settings(Section):
    app: AppSettings
    paths: PathsSettings
    logging: LoggingSettings
    tasks: TasksSettings
    server: ServerSettings
    hub: HubSettings
