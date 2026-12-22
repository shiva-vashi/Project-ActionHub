"""Composition root: the one place that builds services from config and hands them to ops."""

import os
from dataclasses import dataclass
from pathlib import Path

from project_action_hub.core.clock import Clock, SystemClock
from project_action_hub.core.config import LoadedConfig
from project_action_hub.core.config.paths import resolve
from project_action_hub.core.db import database_path
from project_action_hub.core.logging import LogContext
from project_action_hub.core.tasking import AlertOutbox, TaskContext
from project_action_hub.core.tasking.engine import LOCKS_DIR
from project_action_hub.ops.alerts import AlertDelivery
from project_action_hub.ops.repo_tasks import RepoRunStore, RepoRunTools
from project_action_hub.ops.schedules import ScheduleStore
from project_action_hub.services.commands import ProcessRunner
from project_action_hub.services.files import LocalFiles
from project_action_hub.services.repos import RepoCatalog, load_validator, read_snapshot
from project_action_hub.services.webhooks import HttpWebhookSender, WebhookSender

MANIFESTS_DIR = "manifests"  # <metadata_dir>/manifests: the catalog's copy of each usable manifest
REPO_LOCKS_DIR = "repos"  # <metadata_dir>/locks/repos: each repository's run lock
COMMAND_POLL_SECONDS = 0.2
WEBHOOK_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class Services:
    files: LocalFiles


def build_services(config: LoadedConfig) -> Services:
    return Services(files=LocalFiles(config.paths.input_dir))


def contract_dir(config: LoadedConfig) -> Path:
    """hub.contract_dir, relative to the project folder."""
    return resolve(config.settings.hub.contract_dir, config.config_dir.parent)


def manifest_snapshot_dir(config: LoadedConfig) -> Path:
    return config.paths.metadata_dir / MANIFESTS_DIR


def build_repo_catalog(config: LoadedConfig, *, clock: Clock | None = None) -> RepoCatalog:
    """The onboarded repositories, read from hub.contract_dir on first use; each load saves the usable manifests."""
    return RepoCatalog(contract_dir(config), clock=clock, snapshot_dir=manifest_snapshot_dir(config))


def build_repo_run_store(config: LoadedConfig, *, clock: Clock | None = None) -> RepoRunStore:
    return RepoRunStore(database_path(config.paths.metadata_dir), clock or SystemClock())


def build_schedule_store(config: LoadedConfig, *, clock: Clock | None = None) -> ScheduleStore:
    return ScheduleStore(database_path(config.paths.metadata_dir), clock or SystemClock())


def build_repo_run_tools(ctx: TaskContext, repo: str) -> RepoRunTools:
    """What a repository task run needs, for the repository `repo`: its saved manifest, the contract, a process
    runner, the progress store, the run locks' folder and the timeout for a task that declares none."""
    config = ctx.config
    return RepoRunTools(
        snapshot=read_snapshot(manifest_snapshot_dir(config), repo),
        contract=load_validator(contract_dir(config)),
        runner=ProcessRunner(poll_seconds=COMMAND_POLL_SECONDS),
        store=RepoRunStore(database_path(config.paths.metadata_dir), ctx.store.clock),
        locks_dir=config.paths.metadata_dir / LOCKS_DIR / REPO_LOCKS_DIR,
        timeout_seconds=config.settings.tasks.timeout_seconds,
        environ=dict(os.environ),
    )


def build_webhook_sender() -> WebhookSender:
    return HttpWebhookSender(timeout_seconds=WEBHOOK_TIMEOUT_SECONDS)


def build_alert_delivery(config: LoadedConfig, *, log: LogContext, clock: Clock | None = None) -> AlertDelivery:
    """What the worker sends queued alerts with."""
    return AlertDelivery(
        outbox=AlertOutbox(database_path(config.paths.metadata_dir), clock or SystemClock()),
        settings=config.settings.alerts,
        sender=build_webhook_sender(),
        log=log,
    )
