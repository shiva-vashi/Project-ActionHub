"""The committed configs/ folder loads and validates in every environment."""

import json
from pathlib import Path

import pytest

from project_action_hub.core.config import Environment, load_config
from project_action_hub.core.config.loader import SECRETS_FILE, SECRETS_TEMPLATE_FILE, flatten, is_secret

CONFIG_DIR = Path(__file__).resolve().parents[2] / "configs"


@pytest.mark.parametrize("environment", list(Environment))
def test_committed_configs_every_environment_loads(environment: Environment) -> None:
    # Act: a missing or broken file, an unknown key or a committed secret would raise ConfigError
    loaded = load_config(config_dir=CONFIG_DIR, environment=environment.value, environ={})

    # Assert
    assert loaded.environment is environment
    assert loaded.paths.root == CONFIG_DIR.parent.resolve()


def test_committed_configs_local_example_holds_only_known_keys(tmp_path: Path) -> None:
    # Arrange: use the example as this machine's config.local.json
    folder = tmp_path / "configs"
    folder.mkdir()
    for name in ("config.json", "config.dev.json"):
        (folder / name).write_text((CONFIG_DIR / name).read_text(encoding="utf-8"), encoding="utf-8")
    (folder / "config.local.json").write_text(
        (CONFIG_DIR / "config.local.example.json").read_text(encoding="utf-8"), encoding="utf-8"
    )

    # Act
    loaded = load_config(config_dir=folder, environment="dev", environ={})

    # Assert
    assert loaded.sources["paths.output_dir"] == "configs/config.local.json"


def test_committed_configs_secrets_template_lists_every_secret_key_empty() -> None:
    # Arrange
    base = json.loads((CONFIG_DIR / "config.json").read_text(encoding="utf-8"))
    template = json.loads((CONFIG_DIR / SECRETS_TEMPLATE_FILE).read_text(encoding="utf-8"))

    # Act
    secret_keys = {key for key in flatten(base) if is_secret(key)}
    template_values = flatten(template)

    # Assert: a new secret in config.json must be added to the template too, and the template stays empty
    assert set(template_values) == secret_keys
    assert all(value == "" for value in template_values.values())


def test_committed_configs_secrets_template_copied_as_secrets_file_loads(tmp_path: Path) -> None:
    # Arrange: use the template as this machine's secrets.json
    folder = tmp_path / "configs"
    folder.mkdir()
    (folder / "config.json").write_text((CONFIG_DIR / "config.json").read_text(encoding="utf-8"), encoding="utf-8")
    (folder / SECRETS_FILE).write_text(
        (CONFIG_DIR / SECRETS_TEMPLATE_FILE).read_text(encoding="utf-8"), encoding="utf-8"
    )

    # Act
    loaded = load_config(config_dir=folder, environment="prod", environ={})

    # Assert
    assert loaded.sources["server.api_token"] == f"configs/{SECRETS_FILE}"
