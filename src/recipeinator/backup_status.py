"""Reads and writes the note an outside backup job leaves beside the database."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile

FILENAME = "backup-status.json"
_MAX_ERROR = 300


@dataclass(frozen=True)
class BackupStatus:
    last_success: datetime | None
    last_attempt: datetime | None
    last_error: str


def status_path(db_path: Path | str) -> Path:
    return Path(db_path).parent / FILENAME


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def read_status(db_path: Path | str) -> BackupStatus | None:
    try:
        data = json.loads(status_path(db_path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        error = data.get("last_error", "")
        return BackupStatus(
            _parse(data.get("last_success")),
            _parse(data.get("last_attempt")),
            error[:_MAX_ERROR] if isinstance(error, str) else "",
        )
    except Exception:
        return None


def write_status(
    db_path: Path | str, *, ok: bool, error: str = "", now: datetime | None = None
) -> BackupStatus:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    old = read_status(db_path)
    last_success = now if ok else (old.last_success if old else None)
    status = BackupStatus(last_success, now, "" if ok else error[:_MAX_ERROR])
    path = status_path(db_path)
    payload = {
        "last_success": last_success.isoformat() if last_success else None,
        "last_attempt": now.isoformat(),
        "last_error": status.last_error,
    }
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".backup-status-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    return status


def _ago(seconds: float) -> str:
    minutes = max(int(seconds // 60), 0)
    if minutes < 60:
        return "less than a minute ago" if minutes < 1 else f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    return f"{hours // 24} days ago"


def describe(status: BackupStatus | None, now: datetime) -> tuple[str, str]:
    if status is None:
        return "", "none"
    failed = f" The latest try failed: {status.last_error}" if status.last_error else ""
    if status.last_success is None:
        if status.last_attempt is None:
            return "", "none"
        return f"No backup has been pushed yet.{failed}", "failing"
    age = (now - status.last_success).total_seconds()
    level = "ok" if age < 3 * 3600 else "late" if age <= 24 * 3600 else "failing"
    return f"Last backup pushed {_ago(age)}.{failed}", level
