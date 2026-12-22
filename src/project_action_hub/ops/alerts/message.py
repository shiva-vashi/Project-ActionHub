"""What an alert says, and the JSON body each service expects.

The run's error comes from the task's own output, so it's untrusted: it's cut short, stripped of control characters
and shown as code. Nothing in a message can mention anyone: Discord is told to allow no mentions, and Slack's markup
characters are escaped.
"""

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from project_action_hub.core.config import AlertsSettings
from project_action_hub.core.tasking import RunRecord, RunStatus
from project_action_hub.ops.repo_tasks import REPO_TASK

EXCERPT_MAX = 700  # characters: a repository run's error, which quotes up to 500 of standard error, fits
NAME_MAX = 100
RED, GREEN = 0xE74C3C, 0x2ECC71
TERMINAL_CODES = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
DISCORD_MARKUP = re.compile(r"([\\*_~`|<>\[\]()#@])")


@dataclass(frozen=True)
class AlertMessage:
    title: str
    facts: tuple[tuple[str, str], ...] = ()  # (label, value)
    excerpt: str = ""
    link: str = ""
    good_news: bool = False


def run_message(run: RunRecord, settings: AlertsSettings) -> AlertMessage:
    """The alert for a run that ended."""
    error = f" ({run.error_code})" if run.error_code else ""
    dry_run = " (dry run)" if run.dry_run else ""
    return AlertMessage(
        title=f"{_subject(run)}{dry_run} {run.status.value}",
        facts=(
            ("Status", clean(f"{run.status.value}{error}", NAME_MAX)),
            ("Started", _when(run.started_at)),
            ("Duration", _duration(run.started_at, run.finished_at)),
            ("Run ID", run.run_id),
        ),
        excerpt=clean(run.error_message or "", EXCERPT_MAX, lines=True) if settings.error_excerpt else "",
        link=f"{settings.base_url.rstrip('/')}/runs/{run.run_id}" if settings.base_url else "",
        good_news=run.status is RunStatus.SUCCEEDED,
    )


def webhook_body(service: str, message: AlertMessage) -> dict[str, Any]:
    """The JSON the service's webhook takes. Raises ValueError for a service without a format in BODIES."""
    body = BODIES.get(service)
    if body is None:
        raise ValueError(f"No alert format for the service {service!r}; there is one for {', '.join(BODIES)}")
    return body(message)


def discord_body(message: AlertMessage) -> dict[str, Any]:
    lines = [f"**{label}:** {_discord_text(value)}" for label, value in message.facts]
    if message.excerpt:
        lines.append(_code_block(message.excerpt))
    if message.link:
        lines.append(message.link)
    embed = {
        "title": _discord_text(message.title),
        "description": "\n".join(lines),
        "color": GREEN if message.good_news else RED,
    }
    return {"embeds": [embed], "allowed_mentions": {"parse": []}}


def slack_body(message: AlertMessage) -> dict[str, Any]:
    lines = [f"*{_slack_text(message.title)}*"]
    lines += [f"{label}: {_slack_text(value)}" for label, value in message.facts]
    if message.excerpt:
        lines.append(_slack_text(_code_block(message.excerpt)))
    if message.link:
        lines.append(message.link)
    return {"text": "\n".join(lines), "unfurl_links": False, "unfurl_media": False}


# Service, as AlertsSettings.webhooks names it → its format.
BODIES: dict[str, Callable[[AlertMessage], dict[str, Any]]] = {"discord": discord_body, "slack": slack_body}


def clean(text: str, limit: int, *, lines: bool = False) -> str:
    """`text` without terminal codes, control and invisible characters, cut to `limit` characters. Line breaks become
    spaces unless `lines`."""
    text = TERMINAL_CODES.sub("", text).replace("\r\n", "\n").replace("\t", " ")
    if not lines:
        text = " ".join(text.split())
    text = "".join(char for char in text if char == "\n" or unicodedata.category(char)[0] != "C").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _subject(run: RunRecord) -> str:
    """The repository and its task, or the app's own task with its scope."""
    if run.task == REPO_TASK:
        name = f"{run.params.get('repo', '?')} {run.params.get('task', '?')}"
    else:
        name = f"{run.task} {run.scope}"
    return clean(name, NAME_MAX)


def _when(iso: str | None) -> str:
    return f"{datetime.fromisoformat(iso).astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC" if iso else "unknown"


def _duration(started: str | None, finished: str | None) -> str:
    if not started or not finished:
        return "unknown"
    seconds = max(0, round((datetime.fromisoformat(finished) - datetime.fromisoformat(started)).total_seconds()))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min {seconds} s" if minutes else f"{seconds} s"


def _code_block(text: str) -> str:
    return "```\n" + text.replace("`", "'") + "\n```"


def _discord_text(text: str) -> str:
    return DISCORD_MARKUP.sub(r"\\\1", text)


def _slack_text(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
