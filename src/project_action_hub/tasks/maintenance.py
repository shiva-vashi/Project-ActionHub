"""Looking after an installation: copying the database, and checking that alerts arrive."""

import sqlite3
import time
from contextlib import closing
from pathlib import Path

from project_action_hub.bootstrap import build_webhook_sender
from project_action_hub.core.config import LoadedConfig
from project_action_hub.core.db import database_path
from project_action_hub.core.exceptions import ConfigError
from project_action_hub.ops.alerts import AlertTestResult, send_test
from project_action_hub.tasks.app import App


def backup_database(app: App, target: Path) -> Path:
    """Copy the database to `target` (a file, or a folder to put app-<time>.db in) while the app keeps running."""
    if target.is_dir():
        target = target / f"app-{time.strftime('%Y%m%d-%H%M%S')}.db"
    target.parent.mkdir(parents=True, exist_ok=True)
    source = database_path(app.config.paths.metadata_dir)
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
    return target


def send_test_alerts(config: LoadedConfig) -> list[AlertTestResult]:
    """Send a test message to every enabled alert service now, without a worker. Raises ConfigError when none is."""
    webhooks = config.settings.alerts.webhooks
    if not webhooks:
        raise ConfigError("No alerts are enabled: set alerts.discord.enabled or alerts.slack.enabled")
    return send_test(webhooks, build_webhook_sender())
