"""Composition root: the one place that builds services from config and hands them to ops."""

from dataclasses import dataclass

from project_action_hub.core.config import LoadedConfig
from project_action_hub.services.files import LocalFiles


@dataclass(frozen=True)
class Services:
    files: LocalFiles


def build_services(config: LoadedConfig) -> Services:
    return Services(files=LocalFiles(config.paths.input_dir))
