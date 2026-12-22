"""Errors the app raises on purpose. Anything else reaching the top is a bug."""


class AppError(Exception):
    """Base for every error the app raises on purpose."""


class ConfigError(AppError):
    """A config file is missing, unreadable or invalid, or a configured folder can't be used."""


class TaskCancelledError(AppError):
    """The run was asked to cancel. Raised by TaskContext.check_cancelled() between steps."""


class RunNotFoundError(AppError):
    """No run has the given run ID."""


class OutputNotFoundError(AppError):
    """The run has no such output file: it isn't a repository task run, its command never started, or the file is
    gone."""


class InvalidRunStateError(AppError):
    """The run's status doesn't allow the change (cancelling a finished run, re-prioritising a running one)."""


class UnknownTaskError(AppError):
    """No task is registered under the given name."""


class InvalidRequestError(AppError):
    """The request doesn't fit the task: bad inputs, a missing or unexpected scope, an unsupported dry run."""


class RepoCatalogError(AppError):
    """The task contract's repos.json or validator can't be read, or repos.json doesn't follow the contract."""


class RepoNotFoundError(AppError):
    """No onboarded repository has the given name."""


class ScheduleNotFoundError(AppError):
    """No schedule has the given ID."""


class StorageError(Exception):
    """The database refused or failed a call. Not an AppError: nobody raises it on purpose. The stores raise it in place
    of their driver's own error, so nothing above them needs to know which database they use."""


class StorageUnavailableError(StorageError):
    """The database can't be used now, for example because another process has it locked: trying again may work."""
