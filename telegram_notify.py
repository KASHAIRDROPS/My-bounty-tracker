"""Local Telegram reminders for bounty deadlines.

Settings live in config.json next to this file. Sending a message uses
Telegram's free Bot API. Bounty data itself is never uploaded anywhere else.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import date, datetime
from pathlib import Path

CONFIG_FILE = Path(__file__).parent / "config.json"
# Due today through 3 days from now. Already-expired bounties are not included.
NOTIFY_WITHIN_DAYS = 3
# Telegram rejects messages longer than 4096 characters.
MAX_MESSAGE_LENGTH = 4000


class TelegramError(Exception):
    """A reminder could not be delivered. The message never includes the bot token."""


def default_config() -> dict:
    """Settings used when config.json does not exist yet."""
    return {
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "daily_reminder": False,
        "last_reminder_date": "",
    }


def load_config() -> dict:
    """Read Telegram settings. Missing or broken files fall back to defaults."""
    config = default_config()
    if not CONFIG_FILE.exists():
        return config

    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return config

    if not isinstance(raw, dict):
        return config

    config["telegram_bot_token"] = str(raw.get("telegram_bot_token") or "").strip()
    config["telegram_chat_id"] = str(raw.get("telegram_chat_id") or "").strip()
    config["daily_reminder"] = bool(raw.get("daily_reminder"))
    config["last_reminder_date"] = str(raw.get("last_reminder_date") or "")
    return config


def save_config(config: dict) -> None:
    """Write settings atomically so a crash cannot leave a half-written file."""
    payload = {
        "telegram_bot_token": str(config.get("telegram_bot_token") or "").strip(),
        "telegram_chat_id": str(config.get("telegram_chat_id") or "").strip(),
        "daily_reminder": bool(config.get("daily_reminder")),
        "last_reminder_date": str(config.get("last_reminder_date") or ""),
    }
    temporary = CONFIG_FILE.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    temporary.replace(CONFIG_FILE)


def days_until(deadline_iso: str, today: date) -> int:
    """Whole days from today until the deadline. Negative means already past."""
    deadline = datetime.strptime(deadline_iso, "%Y-%m-%d").date()
    return (deadline - today).days


def due_soon(bounties: list[dict], today: date) -> list[tuple[dict, int]]:
    """Bounties whose deadline is today or within the next 3 days, nearest first."""
    upcoming: list[tuple[dict, int]] = []
    for bounty in bounties:
        try:
            remaining = days_until(str(bounty.get("deadline") or ""), today)
        except ValueError:
            continue
        if 0 <= remaining <= NOTIFY_WITHIN_DAYS:
            upcoming.append((bounty, remaining))
    upcoming.sort(key=lambda item: item[1])
    return upcoming


def contest_link(bounty: dict) -> str:
    """Contest URL when one was saved. Blank when the field is empty."""
    text = str(bounty.get("contest_link") or "").strip()
    if not text or text.lower() == "nan":
        return ""
    if text.startswith(("http://", "https://")):
        return text
    if " " not in text and "." in text:
        return f"https://{text}"
    return text


def _when_label(days_left: int) -> str:
    """Short timing line for a reminder."""
    if days_left <= 0:
        return "Due today"
    if days_left == 1:
        return "Due tomorrow"
    return f"Due in {days_left} days"


def _status_line(bounty: dict) -> str:
    """Progress and result, when those fields were saved."""
    progress = str(bounty.get("progress_status") or bounty.get("status") or "").strip()
    result = str(bounty.get("result") or "").strip()
    if progress and result:
        return f"{progress} · {result}"
    return progress


def format_bounty_message(bounty: dict, days_left: int) -> str:
    """One plain-text reminder. The contest link is included when one was saved."""
    project = str(bounty.get("project_name") or "Untitled").strip() or "Untitled"
    handle = str(bounty.get("handle") or "").strip()
    raw_deadline = str(bounty.get("deadline") or "")
    try:
        deadline_text = datetime.strptime(raw_deadline, "%Y-%m-%d").strftime("%b %d, %Y")
    except ValueError:
        deadline_text = raw_deadline or "—"

    lines = [
        project,
        f"{_when_label(days_left)} · {deadline_text}",
    ]
    if handle:
        lines.append(f"Handle: {handle}")
    content = str(bounty.get("content_type") or "").strip()
    if content:
        lines.append(f"Content: {content}")
    status = _status_line(bounty)
    if status:
        lines.append(f"Status: {status}")
    prizes = str(bounty.get("prizes") or "").strip()
    if prizes and prizes.lower() != "nan":
        reward = prizes.splitlines()[0].strip()
        if len(reward) > 90:
            reward = reward[:89] + "…"
        lines.append(f"Reward: {reward}")
    link = contest_link(bounty)
    if link:
        lines.append(f"Contest: {link}")
    return "\n".join(lines)


def message_chunks(bounties: list[tuple[dict, int]]) -> list[str]:
    """Group reminder blocks into messages Telegram will accept."""
    chunks: list[str] = []
    current = ""
    for bounty, days_left in bounties:
        block = format_bounty_message(bounty, days_left)
        if len(block) > MAX_MESSAGE_LENGTH - 40:
            block = block[: MAX_MESSAGE_LENGTH - 41] + "…"
        piece = block if current else f"Deadline reminders\n\n{block}"
        if not current:
            current = piece
            continue
        combined = f"{current}\n\n{block}"
        if len(combined) <= MAX_MESSAGE_LENGTH:
            current = combined
        else:
            chunks.append(current)
            current = f"Deadline reminders\n\n{block}"
    if current:
        chunks.append(current)
    return chunks


def _error_detail(exc: urllib.error.HTTPError) -> str:
    """Telegram's description only. The request URL contains the bot token."""
    try:
        body = json.loads(exc.read().decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return f"Telegram returned HTTP {exc.code}."
    description = body.get("description") if isinstance(body, dict) else None
    if description:
        return str(description)
    return f"Telegram returned HTTP {exc.code}."


def send_telegram_message(token: str, chat_id: str, text: str) -> None:
    """POST one message through the free Bot API."""
    payload = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise TelegramError(_error_detail(exc)) from exc
    except urllib.error.URLError as exc:
        raise TelegramError(f"Could not reach Telegram: {exc.reason}") from exc

    if not isinstance(body, dict) or not body.get("ok"):
        description = body.get("description") if isinstance(body, dict) else None
        raise TelegramError(str(description or "Telegram rejected the message."))


def send_deadline_reminders(token: str, chat_id: str, bounties: list[dict], today: date) -> int:
    """Send every due-soon bounty. Returns how many bounties were included."""
    due = due_soon(bounties, today)
    for text in message_chunks(due):
        send_telegram_message(token, chat_id, text)
    return len(due)
