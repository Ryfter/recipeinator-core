from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from recipeinator.backup_status import (
    BackupStatus,
    describe,
    read_status,
    status_path,
    write_status,
)
from recipeinator.web import create_app

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


def test_status_written_after_success(tmp_path):
    db = tmp_path / "recipes.db"
    status = write_status(db, ok=True, now=NOW)
    assert status.last_success == NOW and status.last_attempt == NOW and status.last_error == ""
    assert read_status(db) == status
    assert status_path(db).name == "backup-status.json"


def test_status_keeps_last_success_after_failure(tmp_path):
    db = tmp_path / "recipes.db"
    write_status(db, ok=True, now=NOW)
    later = NOW + timedelta(hours=1)
    status = write_status(db, ok=False, error="push failed", now=later)
    assert status.last_success == NOW and status.last_attempt == later
    assert read_status(db).last_error == "push failed"


def test_read_status_missing_file_is_none(tmp_path):
    assert read_status(tmp_path / "recipes.db") is None


def test_read_status_garbage_file_is_none(tmp_path):
    db = tmp_path / "recipes.db"
    status_path(db).write_text("{not json", encoding="utf-8")
    assert read_status(db) is None


@pytest.mark.parametrize(
    "status, level",
    [
        (BackupStatus(NOW - timedelta(hours=1), NOW, ""), "ok"),
        (BackupStatus(NOW - timedelta(hours=5), NOW, ""), "late"),
        (BackupStatus(NOW - timedelta(hours=30), NOW, ""), "failing"),
        (BackupStatus(None, NOW, "nope"), "failing"),
    ],
)
def test_describe_levels(status, level):
    text, got = describe(status, NOW)
    assert got == level and text
    assert describe(None, NOW) == ("", "none")


def test_describe_text_mentions_age_and_failure():
    text, _ = describe(BackupStatus(NOW - timedelta(hours=5), NOW, "boom"), NOW)
    assert text == "Last backup pushed 5 hours ago. The latest try failed: boom"


def test_error_text_is_one_line_and_hides_credentials():
    import importlib.util
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / "deploy" / "pi" / "backup.py"
    if not script.exists():
        pytest.skip("the Pi deployment is not part of this edition")
    spec = importlib.util.spec_from_file_location("pi_backup", script)
    backup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backup)
    text = backup._safe_error(RuntimeError("fatal: " + "https://" + "user:tok" + chr(64) + "github.com/x\nsecond line"))
    assert "tok" not in text and "\n" not in text and "github.com/x" in text


def _client(tmp_path):
    db = tmp_path / "recipes.db"
    return TestClient(create_app(db)), db


def test_settings_shows_late_backup_warning(tmp_path):
    client, db = _client(tmp_path)
    write_status(db, ok=True, now=datetime.now(timezone.utc) - timedelta(hours=5))
    body = client.get("/settings").text
    assert 'id="backup-status"' in body and "backup-late" in body


def test_settings_without_status_shows_nothing(tmp_path):
    client, _ = _client(tmp_path)
    assert 'id="backup-status"' not in client.get("/settings").text
