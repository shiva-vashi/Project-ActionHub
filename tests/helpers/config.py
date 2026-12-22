"""Builders for config folders in tests."""

import copy
import json
from pathlib import Path
from typing import Any

# A complete, valid config.json, independent of the committed one.
BASE: dict[str, Any] = {
    "app": {"name": "test-app"},
    "paths": {
        "root": ".",
        "metadata_dir": "var/metadata",
        "input_dir": "var/input",
        "output_dir": "var/output",
        "logs_dir": "var/logs",
    },
    "logging": {
        "level": "INFO",
        "console_format": "text",
        "retention_days": 7,
        "service_name": "test-app",
        "quiet_loggers": ["httpx"],
    },
    "tasks": {
        "lock_enabled": True,
        "max_concurrent": 1,
        "rate_limit_per_minute": 0,
        "max_attempts": 3,
        "retry_backoff_seconds": 10,
        "timeout_seconds": 0,
        "poll_seconds": 0.05,
        "cancel_grace_seconds": 5,
        "history_keep_days": 30,
    },
    "server": {
        "host": "127.0.0.1",
        "api_port": 8000,
        "web_port": 8001,
        "allowed_hosts": ["127.0.0.1", "localhost", "testserver"],
        "api_token": "",
    },
    "hub": {"contract_dir": "contract"},
    "alerts": {
        "discord": {"enabled": False, "webhook_url": ""},
        "slack": {"enabled": False, "webhook_url": ""},
        "on_success": False,
        "error_excerpt": False,
        "base_url": "",
    },
}


def base_config() -> dict[str, Any]:
    return copy.deepcopy(BASE)


def write_config_dir(root: Path, files: dict[str, object] | None = None, *, base: object = None) -> Path:
    """A `configs` folder under root with config.json (BASE unless `base` is given) and `files` (name → JSON
    value, or str for raw text). Returns the folder."""
    folder = root / "configs"
    folder.mkdir(parents=True, exist_ok=True)
    everything: dict[str, object] = {"config.json": base_config() if base is None else base, **(files or {})}
    for name, content in everything.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return folder
