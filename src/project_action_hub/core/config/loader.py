"""Loads the layered JSON config and records which layer set each value.

Layers, later wins:

    configs/config.json                 base: holds every key (committed)
    configs/config.<env>.json           the environment's changes: dev, stage or prod (committed, optional)
    configs/config.local.json           this machine's changes, read only when the environment is dev (gitignored)
    configs/secrets.json                this machine's secrets, read in every environment (gitignored); only secret
                                        keys; APP_SECRETS_FILE can point to a file elsewhere
    configs/scopes/<scope>.json         one scope's changes, when a scope is given (committed)
    APP__<SECTION>__<KEY> variables     e.g. APP__LOGGING__LEVEL=DEBUG; values are parsed as JSON when they can be
    overrides                           from the caller, e.g. CLI flags, as {"logging.level": "DEBUG"}

A layer can only change keys that config.json has, so a misspelt key fails instead of being ignored. Committed
layers may not hold secrets: those come from secrets.json, environment variables, or config.local.json on a dev
machine, except that a webhook URL may not be in config.local.json either. configs/secrets.template.json (committed)
lists every secret key with an empty value, to copy from.
"""

import copy
import json
import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from project_action_hub.core.config.models import Environment, Settings
from project_action_hub.core.config.paths import AppPaths, resolve_paths
from project_action_hub.core.exceptions import ConfigError

ENVIRONMENT_VARIABLE = "APP_ENV"
CONFIG_DIR_VARIABLE = "APP_CONFIG_DIR"
SECRETS_FILE_VARIABLE = "APP_SECRETS_FILE"
OVERRIDE_PREFIX = "APP__"
BASE_FILE = "config.json"
LOCAL_FILE = "config.local.json"
SECRETS_FILE = "secrets.json"
SECRETS_TEMPLATE_FILE = "secrets.template.json"
SCOPES_DIR = "scopes"
DEFAULT_ENVIRONMENT = Environment.DEV

# A key whose name contains one of these holds a secret: never in a committed file, masked by describe().
SECRET_WORDS = ("password", "secret", "token", "api_key", "apikey", "private_key", "webhook_url")
# Secrets that may not be in config.local.json either: anyone who has a webhook URL can post with it.
SECRETS_FILE_ONLY = ("webhook_url",)
SCOPE_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

type JsonObject = dict[str, Any]


@dataclass(frozen=True)
class LoadedConfig:
    settings: Settings
    environment: Environment
    config_dir: Path
    paths: AppPaths
    scope: str | None
    sources: Mapping[str, str]  # dotted key → the layer that set it

    def describe(self) -> list[str]:
        """One line per setting: its value (secrets masked) and the layer it came from, for `config show`."""
        values = flatten(self.settings.model_dump(mode="json"))
        return [
            f"{key} = {'***' if is_secret(key) else json.dumps(value)}  ({self.sources.get(key, BASE_FILE)})"
            for key, value in sorted(values.items())
        ]


def load_config(
    *,
    config_dir: Path | None = None,
    environment: str | None = None,
    scope: str | None = None,
    overrides: Mapping[str, object] | None = None,
    environ: Mapping[str, str] | None = None,
) -> LoadedConfig:
    """Load and validate the config. Raises ConfigError naming the file and key at fault."""
    environ = os.environ if environ is None else environ
    env = parse_environment(environment or environ.get(ENVIRONMENT_VARIABLE) or DEFAULT_ENVIRONMENT)
    folder = Path(config_dir or environ.get(CONFIG_DIR_VARIABLE) or Path.cwd() / "configs").resolve()

    base = read_json(folder / BASE_FILE, required=True)
    if base is None:  # pragma: no cover - read_json raises for a required file
        raise ConfigError(f"{folder / BASE_FILE} is missing")
    check_no_secrets(base, label(folder, BASE_FILE))
    merged = copy.deepcopy(base)
    sources = dict.fromkeys(flatten(base), label(folder, BASE_FILE))

    def apply(layer: JsonObject | None, source: str, *, committed: bool) -> None:
        if layer is None:
            return
        if committed:
            check_no_secrets(layer, source)
        merge(merged, layer, source, sources)

    env_file = f"config.{env.value}.json"
    apply(read_json(folder / env_file), label(folder, env_file), committed=True)
    if env is Environment.DEV:
        local = read_json(folder / LOCAL_FILE)
        check_allowed_locally(local or {}, label(folder, LOCAL_FILE))
        apply(local, label(folder, LOCAL_FILE), committed=False)
    secrets_path, secrets_source, secrets_required = secrets_location(folder, environ)
    secrets = read_json(secrets_path, required=secrets_required)
    if secrets is not None:
        check_only_secrets(secrets, secrets_source)
        apply(secrets, secrets_source, committed=False)
    if scope is not None:
        path = scope_file(folder, scope)
        apply(read_json(path, required=True), label(folder, f"{SCOPES_DIR}/{path.name}"), committed=True)
    for name, layer in environment_layers(environ):
        apply(layer, f"env {name}", committed=False)
    if overrides:
        apply(nest(overrides), "override", committed=False)

    try:
        settings = Settings.model_validate(merged)
    except ValidationError as exc:
        raise ConfigError(f"Invalid config ({env.value}):\n{describe_errors(exc, sources)}") from exc
    return LoadedConfig(
        settings=settings,
        environment=env,
        config_dir=folder,
        paths=resolve_paths(settings.paths, folder.parent),
        scope=scope,
        sources=sources,
    )


def parse_environment(value: str) -> Environment:
    try:
        return Environment(value.lower())
    except ValueError:
        names = ", ".join(e.value for e in Environment)
        raise ConfigError(f"{ENVIRONMENT_VARIABLE}={value!r} isn't an environment: use one of {names}") from None


def check_scope(scope: str) -> str:
    if not SCOPE_NAME.match(scope):
        raise ConfigError(f"Scope {scope!r} isn't a valid name: lowercase letters, digits, '-' and '_' only")
    return scope


def scope_file(config_dir: Path, scope: str) -> Path:
    """Where the changes of `scope` live. Raises ConfigError when it isn't a valid name."""
    return config_dir / SCOPES_DIR / f"{check_scope(scope)}.json"


def read_json(path: Path, *, required: bool = False) -> JsonObject | None:
    """The JSON object in `path`; None when it doesn't exist and isn't required."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if required:
            raise ConfigError(f"{path} is missing") from None
        return None
    except OSError as exc:
        raise ConfigError(f"{path} can't be read: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must hold a JSON object")
    return data


def merge(target: JsonObject, layer: Mapping[str, Any], source: str, sources: dict[str, str], prefix: str = "") -> None:
    """Apply `layer` onto `target` in place, recording `source` for every value it sets."""
    for key, value in layer.items():
        dotted = f"{prefix}{key}"
        if key not in target:
            raise ConfigError(f"{source}: unknown key {dotted!r} (every key must exist in {BASE_FILE})")
        if isinstance(target[key], dict):
            if not isinstance(value, dict):
                raise ConfigError(f"{source}: {dotted!r} must be an object, as in {BASE_FILE}")
            merge(target[key], value, source, sources, f"{dotted}.")
        elif isinstance(value, dict):
            raise ConfigError(f"{source}: {dotted!r} must be a single value, not an object")
        else:
            target[key] = value
            sources[dotted] = source


def environment_layers(environ: Mapping[str, str]) -> Iterator[tuple[str, JsonObject]]:
    """One layer per APP__SECTION__KEY variable, in name order. Values are JSON when they parse, else text."""
    for name in sorted(environ):
        if not name.upper().startswith(OVERRIDE_PREFIX):
            continue
        parts = [part.lower() for part in name[len(OVERRIDE_PREFIX) :].split("__")]
        if not all(parts):
            raise ConfigError(f"{name}: use {OVERRIDE_PREFIX}<SECTION>__<KEY>, e.g. APP__LOGGING__LEVEL")
        yield name, nest({".".join(parts): parse_value(environ[name])})


def parse_value(raw: str) -> object:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def nest(values: Mapping[str, object]) -> JsonObject:
    """{"a.b": 1} → {"a": {"b": 1}}."""
    root: JsonObject = {}
    for dotted, value in values.items():
        *parents, last = dotted.split(".")
        node = root
        for part in parents:
            node = node.setdefault(part, {})
        node[last] = value
    return root


def flatten(data: Mapping[str, Any], prefix: str = "") -> dict[str, object]:
    """{"a": {"b": 1}} → {"a.b": 1}. Lists are values, not objects."""
    flat: dict[str, object] = {}
    for key, value in data.items():
        if isinstance(value, dict):
            flat.update(flatten(value, f"{prefix}{key}."))
        else:
            flat[f"{prefix}{key}"] = value
    return flat


def is_secret(dotted: str) -> bool:
    name = dotted.rsplit(".", 1)[-1].lower()
    return any(word in name for word in SECRET_WORDS)


def check_no_secrets(layer: Mapping[str, Any], source: str) -> None:
    for dotted, value in flatten(layer).items():
        if is_secret(dotted) and value not in (None, ""):
            variable = OVERRIDE_PREFIX + dotted.upper().replace(".", "__")
            raise ConfigError(
                f"{source}: {dotted!r} holds a secret, and this file is committed. Leave it empty here and put it in "
                f"{SECRETS_FILE} or set {variable}."
            )


def check_allowed_locally(layer: Mapping[str, Any], source: str) -> None:
    """Refuse a secret of SECRETS_FILE_ONLY in config.local.json."""
    for dotted, value in flatten(layer).items():
        if any(word in dotted.lower() for word in SECRETS_FILE_ONLY) and value not in (None, ""):
            variable = OVERRIDE_PREFIX + dotted.upper().replace(".", "__")
            raise ConfigError(f"{source}: {dotted!r} may only be set in {SECRETS_FILE} or with {variable}")


def secrets_location(folder: Path, environ: Mapping[str, str]) -> tuple[Path, str, bool]:
    """(path, source label, required) of the secrets file: APP_SECRETS_FILE when set (then it must exist), else
    the optional secrets.json in the config folder."""
    if override := environ.get(SECRETS_FILE_VARIABLE):
        path = Path(override).expanduser().resolve()
        return path, str(path), True
    return folder / SECRETS_FILE, label(folder, SECRETS_FILE), False


def check_only_secrets(layer: Mapping[str, Any], source: str) -> None:
    """The secrets file holds secrets only, so it doesn't become a second, every-environment config.local.json."""
    for dotted in flatten(layer):
        if not is_secret(dotted):
            raise ConfigError(
                f"{source}: {dotted!r} isn't a secret, and {SECRETS_FILE} holds only secrets. Put it in an "
                f"environment file, or in {LOCAL_FILE} on a dev machine."
            )


def describe_errors(exc: ValidationError, sources: Mapping[str, str]) -> str:
    lines = []
    for error in exc.errors():
        dotted = ".".join(str(part) for part in error["loc"])
        where = sources.get(dotted, BASE_FILE)
        lines.append(f"  {dotted}: {error['msg']} (from {where})")
    return "\n".join(lines)


def label(folder: Path, name: str) -> str:
    return f"{folder.name}/{name}"
