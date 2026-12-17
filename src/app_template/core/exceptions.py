"""Errors the app raises on purpose. Anything else reaching the top is a bug."""


class AppError(Exception):
    """Base for every error the app raises on purpose."""


class ConfigError(AppError):
    """A config file is missing, unreadable or invalid, or a configured folder can't be used."""


class TaskCancelledError(AppError):
    """The run was asked to cancel. Raised by TaskContext.check_cancelled() between steps."""


class RunNotFoundError(AppError):
    """No run has the given run ID."""


class InvalidRunStateError(AppError):
    """The run's status doesn't allow the change (cancelling a finished run, re-prioritising a running one)."""


class UnknownTaskError(AppError):
    """No task is registered under the given name."""
