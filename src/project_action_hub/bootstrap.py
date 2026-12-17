"""Composition root: the one place that builds services from config and hands them to ops."""

from dataclasses import dataclass

from project_action_hub.core.clock import Clock
from project_action_hub.core.config import LoadedConfig
from project_action_hub.core.config.paths import resolve
from project_action_hub.services.files import LocalFiles
from project_action_hub.services.repos import RepoCatalog


@dataclass(frozen=True)
class Services:
    files: LocalFiles


def build_services(config: LoadedConfig) -> Services:
    return Services(files=LocalFiles(config.paths.input_dir))


def build_repo_catalog(config: LoadedConfig, *, clock: Clock | None = None) -> RepoCatalog:
    """The onboarded repositories, read from hub.contract_dir (relative to the project folder) on first use."""
    return RepoCatalog(resolve(config.settings.hub.contract_dir, config.config_dir.parent), clock=clock)
