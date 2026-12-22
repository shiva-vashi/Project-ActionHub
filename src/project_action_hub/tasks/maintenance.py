"""Looking after an installation: copying the database, and checking that alerts arrive."""

from pathlib import Path

from project_action_hub.bootstrap import build_webhook_sender
from project_action_hub.core.config import LoadedConfig
from project_action_hub.core.db import backup, database_path
from project_action_hub.core.exceptions import ConfigError
from project_action_hub.ops.alerts import AlertTestResult, send_test
from project_action_hub.tasks.app import App, internals


def backup_database(app: App, target: Path) -> Path:
    """Copy the database to `target` (a file, or a folder to put app-<time>.db in) while the app keeps running."""
    if target.is_dir():
        clock = internals(app).engine.clock
        target = target / f"app-{clock.local(clock.now()):%Y%m%d-%H%M%S}.db"
    target.parent.mkdir(parents=True, exist_ok=True)
    backup(database_path(app.config.paths.metadata_dir), target)
    return target


def send_test_alerts(config: LoadedConfig) -> list[AlertTestResult]:
    """Send a test message to every enabled alert service now, without a worker. Raises ConfigError when none is."""
    webhooks = config.settings.alerts.webhooks
    if not webhooks:
        settings = " or ".join(f"alerts.{service}.enabled" for service in config.settings.alerts.every_service)
        raise ConfigError(f"No alerts are enabled: set {settings}")
    return send_test(webhooks, build_webhook_sender())
