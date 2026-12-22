"""Tests for the layered config loader."""

import json
from pathlib import Path

import pytest

from helpers.config import base_config, write_config_dir
from project_action_hub.core.config import Environment, load_config
from project_action_hub.core.config.loader import is_secret
from project_action_hub.core.exceptions import ConfigError

NO_ENV: dict[str, str] = {}
TOKEN = "test-token"  # noqa: S105 - a test value
SECRETS_SOURCE = "configs/secrets.json"
VARIABLE_SOURCE = "env APP__SERVER__API_TOKEN"


@pytest.mark.parametrize(("attempt", "seconds"), [(1, 1.5), (2, 3), (3, 6), (4, 12)])
def test_retry_delay_seconds_doubles_with_each_attempt(tmp_path: Path, attempt: int, seconds: float) -> None:
    # Arrange
    environ = {"APP__TASKS__RETRY_BACKOFF_SECONDS": "1.5"}
    settings = load_config(config_dir=write_config_dir(tmp_path), environ=environ).settings.tasks

    # Act / Assert
    assert settings.retry_delay_seconds(attempt) == seconds


def test_load_config_base_only_returns_base_values(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path)

    # Act
    loaded = load_config(config_dir=folder, environ=NO_ENV)

    # Assert
    assert loaded.environment is Environment.DEV
    assert loaded.settings.app.name == "test-app"
    assert loaded.settings.logging.quiet_loggers == ("httpx",)
    assert loaded.sources["logging.level"] == "configs/config.json"


def test_load_config_environment_file_overrides_base(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"config.prod.json": {"logging": {"level": "WARNING"}}})

    # Act
    loaded = load_config(config_dir=folder, environment="prod", environ=NO_ENV)

    # Assert
    assert loaded.settings.logging.level == "WARNING"
    assert loaded.sources["logging.level"] == "configs/config.prod.json"
    assert loaded.sources["logging.retention_days"] == "configs/config.json"


def test_load_config_environment_from_variable_selects_file(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"config.stage.json": {"logging": {"console_format": "json"}}})

    # Act
    loaded = load_config(config_dir=folder, environ={"APP_ENV": "STAGE"})

    # Assert
    assert loaded.environment is Environment.STAGE
    assert loaded.settings.logging.console_format == "json"


def test_load_config_unknown_environment_raises_config_error(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path)

    # Act / Assert
    with pytest.raises(ConfigError, match="isn't an environment: use one of dev, stage, prod"):
        load_config(config_dir=folder, environment="qa", environ=NO_ENV)


def test_load_config_local_file_in_dev_overrides_environment_file(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(
        tmp_path,
        {
            "config.dev.json": {"logging": {"level": "DEBUG"}},
            "config.local.json": {"logging": {"level": "ERROR"}},
        },
    )

    # Act
    loaded = load_config(config_dir=folder, environment="dev", environ=NO_ENV)

    # Assert
    assert loaded.settings.logging.level == "ERROR"
    assert loaded.sources["logging.level"] == "configs/config.local.json"


@pytest.mark.parametrize("environment", ["stage", "prod"])
def test_load_config_local_file_outside_dev_is_ignored(tmp_path: Path, environment: str) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"config.local.json": {"logging": {"level": "ERROR"}}})

    # Act
    loaded = load_config(config_dir=folder, environment=environment, environ=NO_ENV)

    # Assert
    assert loaded.settings.logging.level == "INFO"


def test_load_config_scope_file_overrides_local_file(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(
        tmp_path,
        {
            "config.local.json": {"app": {"name": "local"}},
            "scopes/alpha.json": {"app": {"name": "alpha"}},
        },
    )

    # Act
    loaded = load_config(config_dir=folder, scope="alpha", environ=NO_ENV)

    # Assert
    assert loaded.scope == "alpha"
    assert loaded.settings.app.name == "alpha"
    assert loaded.sources["app.name"] == "configs/scopes/alpha.json"


def test_load_config_missing_scope_file_raises_config_error(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path)

    # Act / Assert
    with pytest.raises(ConfigError, match=r"alpha.json is missing"):
        load_config(config_dir=folder, scope="alpha", environ=NO_ENV)


@pytest.mark.parametrize("scope", ["../secrets", "Alpha", "", "a/b"])
def test_load_config_invalid_scope_name_raises_config_error(tmp_path: Path, scope: str) -> None:
    # Arrange
    folder = write_config_dir(tmp_path)

    # Act / Assert
    with pytest.raises(ConfigError, match="isn't a valid name"):
        load_config(config_dir=folder, scope=scope, environ=NO_ENV)


def test_load_config_environment_variable_overrides_files_and_parses_json(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"config.local.json": {"logging": {"retention_days": 3}}})
    environ = {"APP__LOGGING__RETENTION_DAYS": "21", "APP__LOGGING__LEVEL": "WARNING", "OTHER": "x"}

    # Act
    loaded = load_config(config_dir=folder, environ=environ)

    # Assert
    assert loaded.settings.logging.retention_days == 21
    assert loaded.settings.logging.level == "WARNING"
    assert loaded.sources["logging.retention_days"] == "env APP__LOGGING__RETENTION_DAYS"


def test_load_config_environment_variable_list_value_is_parsed(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path)

    # Act
    loaded = load_config(config_dir=folder, environ={"APP__LOGGING__QUIET_LOGGERS": '["a", "b"]'})

    # Assert
    assert loaded.settings.logging.quiet_loggers == ("a", "b")


def test_load_config_malformed_environment_variable_raises_config_error(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path)

    # Act / Assert
    with pytest.raises(ConfigError, match="use APP__<SECTION>__<KEY>"):
        load_config(config_dir=folder, environ={"APP__LOGGING__": "x"})


def test_load_config_overrides_win_over_environment_variables(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path)

    # Act
    loaded = load_config(
        config_dir=folder, environ={"APP__LOGGING__LEVEL": "WARNING"}, overrides={"logging.level": "ERROR"}
    )

    # Assert
    assert loaded.settings.logging.level == "ERROR"
    assert loaded.sources["logging.level"] == "override"


def test_load_config_config_dir_from_variable_is_used(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path)

    # Act
    loaded = load_config(environ={"APP_CONFIG_DIR": str(folder)})

    # Assert
    assert loaded.config_dir == folder.resolve()


def test_load_config_unknown_key_in_layer_raises_config_error(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"config.dev.json": {"logging": {"levle": "DEBUG"}}})

    # Act / Assert
    with pytest.raises(ConfigError, match=r"config.dev.json: unknown key 'logging.levle'"):
        load_config(config_dir=folder, environ=NO_ENV)


def test_load_config_object_replaced_by_value_raises_config_error(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"config.dev.json": {"logging": "DEBUG"}})

    # Act / Assert
    with pytest.raises(ConfigError, match="'logging' must be an object"):
        load_config(config_dir=folder, environ=NO_ENV)


def test_load_config_value_replaced_by_object_raises_config_error(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"config.dev.json": {"logging": {"level": {"x": 1}}}})

    # Act / Assert
    with pytest.raises(ConfigError, match=r"'logging.level' must be a single value"):
        load_config(config_dir=folder, environ=NO_ENV)


def test_load_config_missing_base_file_raises_config_error(tmp_path: Path) -> None:
    # Act / Assert
    with pytest.raises(ConfigError, match=r"config.json is missing"):
        load_config(config_dir=tmp_path, environ=NO_ENV)


def test_load_config_invalid_json_raises_config_error_with_position(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"config.dev.json": '{"logging": '})

    # Act / Assert
    with pytest.raises(ConfigError, match="invalid JSON at line 1"):
        load_config(config_dir=folder, environ=NO_ENV)


def test_load_config_non_object_file_raises_config_error(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"config.dev.json": "[1, 2]"})

    # Act / Assert
    with pytest.raises(ConfigError, match="must hold a JSON object"):
        load_config(config_dir=folder, environ=NO_ENV)


def test_load_config_unreadable_file_raises_config_error(tmp_path: Path) -> None:
    # Arrange: a folder where the environment file should be can't be read as a file
    folder = write_config_dir(tmp_path)
    (folder / "config.dev.json").mkdir()

    # Act / Assert
    with pytest.raises(ConfigError, match="can't be read"):
        load_config(config_dir=folder, environ=NO_ENV)


def test_load_config_invalid_value_raises_config_error_naming_key_and_source(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"config.dev.json": {"logging": {"retention_days": 0}}})

    # Act / Assert
    with pytest.raises(ConfigError, match=r"logging.retention_days: .* \(from configs/config.dev.json\)"):
        load_config(config_dir=folder, environ=NO_ENV)


def test_load_config_missing_key_in_base_raises_config_error(tmp_path: Path) -> None:
    # Arrange
    base = base_config()
    del base["logging"]["service_name"]
    folder = write_config_dir(tmp_path, base=base)

    # Act / Assert
    with pytest.raises(ConfigError, match=r"logging.service_name: Field required"):
        load_config(config_dir=folder, environ=NO_ENV)


def test_load_config_secret_in_committed_file_raises_config_error(tmp_path: Path) -> None:
    # Arrange
    base = base_config()
    base["app"]["api_token"] = ""
    folder = write_config_dir(tmp_path, {"config.prod.json": {"app": {"api_token": "abc"}}}, base=base)

    # Act / Assert
    with pytest.raises(ConfigError, match=r"holds a secret.*APP__APP__API_TOKEN"):
        load_config(config_dir=folder, environment="prod", environ=NO_ENV)


def test_load_config_secret_in_local_file_is_allowed(tmp_path: Path) -> None:
    # Arrange: the models refuse unknown keys, so only the secret check runs before validation fails
    base = base_config()
    base["app"]["api_token"] = ""
    folder = write_config_dir(tmp_path, {"config.local.json": {"app": {"api_token": "abc"}}}, base=base)

    # Act / Assert
    with pytest.raises(ConfigError, match=r"app.api_token: Extra inputs are not permitted"):
        load_config(config_dir=folder, environ=NO_ENV)


def test_describe_lists_every_setting_with_source_and_masks_secrets(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"config.dev.json": {"logging": {"level": "DEBUG"}}})
    loaded = load_config(config_dir=folder, environ=NO_ENV)

    # Act
    lines = loaded.describe()

    # Assert
    assert 'logging.level = "DEBUG"  (configs/config.dev.json)' in lines
    assert 'app.name = "test-app"  (configs/config.json)' in lines
    assert len(lines) == 33


def test_is_secret_key_names_with_secret_words_return_true() -> None:
    # Act / Assert
    assert is_secret("alerts.webhook_url")
    assert is_secret("db.Password")
    assert not is_secret("logging.level")


def test_load_config_secrets_file_sets_secret_in_every_environment(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"secrets.json": {"server": {"api_token": TOKEN}}})

    # Act
    loaded = load_config(config_dir=folder, environment="prod", environ=NO_ENV)

    # Assert
    assert loaded.settings.server.api_token == TOKEN
    assert loaded.sources["server.api_token"] == SECRETS_SOURCE


def test_load_config_secrets_file_overrides_local_file_and_variable_overrides_it(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(
        tmp_path,
        {
            "config.local.json": {"server": {"api_token": "local-token"}},
            "secrets.json": {"server": {"api_token": TOKEN}},
        },
    )

    # Act
    from_file = load_config(config_dir=folder, environ=NO_ENV)
    from_variable = load_config(config_dir=folder, environ={"APP__SERVER__API_TOKEN": "variable-token"})

    # Assert
    assert from_file.settings.server.api_token == TOKEN
    assert from_variable.sources["server.api_token"] == VARIABLE_SOURCE


def test_load_config_secrets_file_with_non_secret_key_raises_config_error(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"secrets.json": {"logging": {"level": "DEBUG"}}})

    # Act / Assert
    with pytest.raises(ConfigError, match=r"secrets.json: 'logging.level' isn't a secret"):
        load_config(config_dir=folder, environ=NO_ENV)


def test_load_config_secrets_file_with_unknown_key_raises_config_error(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"secrets.json": {"server": {"api_tokens": TOKEN}}})

    # Act / Assert
    with pytest.raises(ConfigError, match=r"unknown key 'server.api_tokens'"):
        load_config(config_dir=folder, environ=NO_ENV)


def test_load_config_secrets_file_variable_reads_file_outside_config_folder(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"secrets.json": {"server": {"api_token": "ignored-token"}}})
    outside = tmp_path / "vault" / "app-secrets.json"
    outside.parent.mkdir()
    outside.write_text(json.dumps({"server": {"api_token": TOKEN}}), encoding="utf-8")

    # Act
    loaded = load_config(config_dir=folder, environ={"APP_SECRETS_FILE": str(outside)})

    # Assert
    assert loaded.settings.server.api_token == TOKEN
    assert loaded.sources["server.api_token"] == str(outside.resolve())


def test_load_config_secrets_file_variable_missing_file_raises_config_error(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path)

    # Act / Assert
    with pytest.raises(ConfigError, match=r"missing\.json is missing"):
        load_config(config_dir=folder, environ={"APP_SECRETS_FILE": str(tmp_path / "missing.json")})


def test_describe_masks_secret_from_secrets_file(tmp_path: Path) -> None:
    # Arrange
    folder = write_config_dir(tmp_path, {"secrets.json": {"server": {"api_token": TOKEN}}})
    loaded = load_config(config_dir=folder, environ=NO_ENV)

    # Act
    lines = loaded.describe()

    # Assert
    assert "server.api_token = ***  (configs/secrets.json)" in lines
    assert not any(TOKEN in line for line in lines)
