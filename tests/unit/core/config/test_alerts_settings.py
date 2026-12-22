"""Tests for the alerts settings: which webhook URLs are allowed, where they may be set, and that none is shown."""

from pathlib import Path

import pytest

from helpers.alerts import DISCORD_URL, SECRET, SLACK_SECRET, SLACK_URL, alerts_environ
from helpers.config import base_config, write_config_dir
from project_action_hub.core.config import LoadedConfig, load_config
from project_action_hub.core.exceptions import ConfigError

DISCORD_KEY, SLACK_KEY = "APP__ALERTS__DISCORD__WEBHOOK_URL", "APP__ALERTS__SLACK__WEBHOOK_URL"


def load(tmp_path: Path, environ: dict[str, str] | None = None) -> LoadedConfig:
    return load_config(config_dir=write_config_dir(tmp_path), environ=environ or {})


def test_alerts_are_off_by_default(tmp_path: Path) -> None:
    assert load(tmp_path).settings.alerts.services == ()


def test_alerts_url_without_enabled_stays_off(tmp_path: Path) -> None:
    assert load(tmp_path, {DISCORD_KEY: DISCORD_URL}).settings.alerts.services == ()


def test_alerts_secrets_file_holds_the_url_and_local_file_enables_it(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(
        tmp_path,
        {
            "config.local.json": {"alerts": {"discord": {"enabled": True}}},
            "secrets.json": {"alerts": {"discord": {"webhook_url": DISCORD_URL}}},
        },
    )

    # Act
    alerts = load_config(config_dir=folder, environ={}).settings.alerts

    # Assert
    assert {service: url.get_secret_value() for service, url in alerts.webhooks.items()} == {"discord": DISCORD_URL}


@pytest.mark.parametrize(
    ("service", "url"),
    [
        ("discord", f"https://discordapp.com/api/webhooks/1/{SECRET}"),
        ("discord", f"https://canary.discord.com/api/v10/webhooks/1/{SECRET}"),
        ("slack", SLACK_URL),
    ],
)
def test_alerts_urls_of_the_service_are_accepted(tmp_path: Path, service: str, url: str) -> None:
    environ = alerts_environ(service) | {f"APP__ALERTS__{service.upper()}__WEBHOOK_URL": url}
    assert load(tmp_path, environ).settings.alerts.services == (service,)


@pytest.mark.parametrize(
    ("service", "url"),
    [
        ("discord", f"http://discord.com/api/webhooks/1/{SECRET}"),
        ("discord", f"https://discord.com.evil.example/api/webhooks/1/{SECRET}"),
        ("discord", f"https://evildiscord.com/api/webhooks/1/{SECRET}"),
        ("discord", f"https://discord.com@evil.example/api/webhooks/1/{SECRET}"),
        ("discord", f"https://discord.com:8443/api/webhooks/1/{SECRET}"),
        ("discord", f"https://discord.com/api/webhooks/1/{SECRET}\n"),
        ("discord", f"https://discord.com/api/users/{SECRET}"),
        ("discord", SLACK_URL),
        ("slack", DISCORD_URL),
        ("slack", f"http://hooks.slack.com/services/T0/B0/{SLACK_SECRET}"),
        ("slack", f"https://slack.com/services/T0/B0/{SLACK_SECRET}"),
    ],
)
def test_alerts_any_other_url_is_refused_without_showing_it(tmp_path: Path, service: str, url: str) -> None:
    # Arrange
    environ = alerts_environ(service) | {f"APP__ALERTS__{service.upper()}__WEBHOOK_URL": url}

    # Act
    with pytest.raises(ConfigError, match=rf"alerts\.{service}\.webhook_url: .* isn't a webhook URL") as caught:
        load(tmp_path, environ)

    # Assert: nor does the error it came from, which an uncaught one's stack trace shows
    shown = f"{caught.value} {caught.value.__cause__}"
    assert SECRET not in shown
    assert SLACK_SECRET not in shown


def test_alerts_enabled_without_url_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"alerts\.slack\.webhook_url: .* it's empty, but this alert is enabled"):
        load(tmp_path, {"APP__ALERTS__SLACK__ENABLED": "true"})


@pytest.mark.parametrize("name", ["config.json", "config.dev.json", "config.local.json"])
def test_alerts_url_in_a_file_other_than_secrets_is_refused_without_showing_it(tmp_path: Path, name: str) -> None:
    # Arrange
    layer: dict[str, object] = {"alerts": {"discord": {"webhook_url": DISCORD_URL}}}
    if name == "config.json":
        base = base_config()
        base["alerts"]["discord"]["webhook_url"] = DISCORD_URL
        layer = base
    folder = write_config_dir(tmp_path, {name: layer})

    # Act
    with pytest.raises(ConfigError, match=rf"{name}: 'alerts.discord.webhook_url'.*{DISCORD_KEY}") as caught:
        load_config(config_dir=folder, environ={})

    # Assert
    assert SECRET not in str(caught.value)


def test_alerts_local_file_copied_from_a_template_with_empty_urls_loads(tmp_path: Path) -> None:
    folder = write_config_dir(tmp_path, {"config.local.json": {"alerts": {"discord": {"webhook_url": ""}}}})
    assert load_config(config_dir=folder, environ={}).settings.alerts.services == ()


def test_alerts_urls_are_masked_in_config_show_and_reprs(tmp_path: Path) -> None:
    # Act
    loaded = load(tmp_path, alerts_environ("discord", "slack"))
    lines = loaded.describe()

    # Assert
    assert f"alerts.discord.webhook_url = ***  (env {DISCORD_KEY})" in lines
    assert f"alerts.slack.webhook_url = ***  (env {SLACK_KEY})" in lines
    shown = "\n".join([*lines, repr(loaded), str(loaded.settings)])
    assert SECRET not in shown
    assert SLACK_SECRET not in shown


@pytest.mark.parametrize("url", ["", "http://127.0.0.1:8001", "https://hub.example.com/actions/"])
def test_alerts_base_url_web_address_or_empty_is_accepted(tmp_path: Path, url: str) -> None:
    assert load(tmp_path, {"APP__ALERTS__BASE_URL": url}).settings.alerts.base_url == url


@pytest.mark.parametrize(
    "url", ["hub.example.com", "javascript:alert(1)", "https://a|b", "https://u:p@hub.example.com"]
)
def test_alerts_base_url_anything_else_is_refused(tmp_path: Path, url: str) -> None:
    with pytest.raises(ConfigError, match=r"alerts\.base_url"):
        load(tmp_path, {"APP__ALERTS__BASE_URL": url})
