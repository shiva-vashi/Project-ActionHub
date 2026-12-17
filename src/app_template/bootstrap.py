"""Composition root: the one place that builds services from config and hands them to ops."""

from dataclasses import dataclass

from app_template.core.config import LoadedConfig
from app_template.services.files import LocalFiles


@dataclass(frozen=True)
class Services:
    files: LocalFiles


def build_services(config: LoadedConfig) -> Services:
    return Services(files=LocalFiles(config.paths.input_dir))
