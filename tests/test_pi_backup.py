import importlib.util
import sqlite3
from pathlib import Path

import pytest

from recipeinator import auth
from recipeinator.store import open_store

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "pi" / "backup.py"


@pytest.mark.skipif(not SCRIPT.exists(), reason="the Pi deployment is not part of this edition")
def test_backup_leaves_passwords_and_tokens_behind(tmp_path):
    spec = importlib.util.spec_from_file_location("pi_backup", SCRIPT)
    backup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backup)
    with open_store(tmp_path / "r.db") as store:
        auth.set_password(store, "correct horse battery")
        stored = store.get_setting("auth_password")
    out = tmp_path / "out"
    out.mkdir()
    backup.snapshot(tmp_path / "r.db", out, tmp_path / "none")
    assert stored and stored not in (out / "data.sql").read_text()
    restored = sqlite3.connect(tmp_path / "restored.db")
    restored.executescript((out / "data.sql").read_text())
    restored.close()
    with open_store(tmp_path / "restored.db") as store:
        assert store.list_recipes() == [] and not auth.password_enabled(store)
    with open_store(tmp_path / "r.db") as store:
        assert auth.password_enabled(store)  # the live database is untouched


@pytest.mark.skipif(not SCRIPT.exists(), reason="the Pi deployment is not part of this edition")
def test_backup_writes_status_on_failure(tmp_path, monkeypatch):
    import subprocess

    from recipeinator.backup_status import read_status

    spec = importlib.util.spec_from_file_location("pi_backup", SCRIPT)
    backup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backup)
    with open_store(tmp_path / "r.db"):
        pass
    out = tmp_path / "out"
    out.mkdir()

    def failing_git(*args):
        raise subprocess.CalledProcessError(128, ["git"], stderr="fatal: could not push")

    monkeypatch.setattr(backup, "git", failing_git)
    monkeypatch.setattr(backup, "DB", tmp_path / "r.db")
    monkeypatch.setattr(backup, "OUT", out)
    monkeypatch.setattr(backup, "MEDIA", tmp_path / "none")
    with pytest.raises(subprocess.CalledProcessError):
        backup.main()
    assert read_status(tmp_path / "r.db").last_error
