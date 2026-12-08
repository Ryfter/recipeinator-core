from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
import sqlite3
import zipfile

import pytest

from recipeinator.backup import BackupError, create_backup
from recipeinator.cli import main


def _make_db(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE sample (recipe_id TEXT PRIMARY KEY, title TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO sample VALUES (?, ?)",
            ("invented-recipe", "Invented Soup"),
        )
        conn.commit()
    finally:
        conn.close()
    return path


def _make_media(root: Path) -> Path:
    picture = root / "pictures" / "invented-recipe" / "0123456789abcdef.jpg"
    picture.parent.mkdir(parents=True, exist_ok=True)
    picture.write_bytes(b"invented picture bytes")
    (root / "notes.txt").write_text("invented notes\n", encoding="utf-8")
    return root


def _zip_names(zip_path: Path) -> set[str]:
    with zipfile.ZipFile(zip_path) as archive:
        return set(archive.namelist())


def test_cli_backup_writes_db_and_media_and_prints_path(tmp_path, capsys):
    db_path = _make_db(tmp_path / "recipes.db")
    media_dir = _make_media(tmp_path / "media")
    # Side files that must never be bundled into the backup.
    (tmp_path / "config.toml").write_text("invented = true\n", encoding="utf-8")
    (tmp_path / "secret-key.txt").write_text("invented secret\n", encoding="utf-8")
    dest_dir = tmp_path / "backups"

    rc = main(
        [
            "backup",
            str(dest_dir),
            "--db",
            str(db_path),
            "--media-dir",
            str(media_dir),
        ]
    )

    out = capsys.readouterr().out
    assert rc == 0
    zip_path = Path(out.strip())
    assert zip_path.parent == dest_dir
    assert re.fullmatch(
        r"recipeinator-backup-\d{8}-\d{6}\.zip", zip_path.name
    )
    assert zip_path.is_file()
    assert list(dest_dir.iterdir()) == [zip_path]

    assert _zip_names(zip_path) == {
        "recipes.db",
        "media/notes.txt",
        "media/pictures/invented-recipe/0123456789abcdef.jpg",
    }

    extracted = tmp_path / "extracted" / "recipes.db"
    extracted.parent.mkdir()
    with zipfile.ZipFile(zip_path) as archive:
        extracted.write_bytes(archive.read("recipes.db"))
    conn = sqlite3.connect(extracted)
    try:
        row = conn.execute(
            "SELECT title FROM sample WHERE recipe_id = ?",
            ("invented-recipe",),
        ).fetchone()
    finally:
        conn.close()
    assert row == ("Invented Soup",)


def test_missing_database_errors_without_creating_db_or_zip(tmp_path, capsys):
    db_path = tmp_path / "missing" / "recipes.db"
    dest_dir = tmp_path / "backups"

    rc = main(["backup", str(dest_dir), "--db", str(db_path)])

    captured = capsys.readouterr()
    assert rc == 2
    assert "database not found" in captured.err
    assert str(db_path) in captured.err
    assert captured.out.strip() == ""
    assert not db_path.exists()
    assert not dest_dir.exists() or not list(dest_dir.rglob("*.zip"))


def test_backup_does_not_create_or_migrate_source_database(tmp_path):
    db_path = _make_db(tmp_path / "recipes.db")
    media_dir = _make_media(tmp_path / "media")
    dest_dir = tmp_path / "backups"

    zip_path = create_backup(
        dest_dir,
        db_path,
        media_dir,
        now=datetime(2030, 1, 2, 3, 4, 5),
    )

    assert zip_path.name == "recipeinator-backup-20300102-030405.zip"
    conn = sqlite3.connect(db_path)
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()
    assert tables == {"sample"}
    assert version == 0


def test_backup_skips_symlinked_media_files_and_dirs(tmp_path):
    db_path = _make_db(tmp_path / "recipes.db")
    media_dir = _make_media(tmp_path / "media")
    external_dir = tmp_path / "external"
    external_dir.mkdir()
    external_file = external_dir / "external.txt"
    external_file.write_text("external\n", encoding="utf-8")
    try:
        (media_dir / "linked.txt").symlink_to(external_file)
        (media_dir / "linked-dir").symlink_to(
            external_dir, target_is_directory=True
        )
        (media_dir / "broken.txt").symlink_to(media_dir / "does-not-exist.txt")
    except OSError:
        pytest.skip("symlinks are not available")

    zip_path = create_backup(
        tmp_path / "backups", db_path, media_dir, now=datetime(2031, 5, 6, 7, 8, 9)
    )

    names = _zip_names(zip_path)
    assert "media/linked.txt" not in names
    assert "media/linked-dir/external.txt" not in names
    assert "media/broken.txt" not in names
    assert "media/pictures/invented-recipe/0123456789abcdef.jpg" in names


def test_backup_never_overwrites_existing_zip(tmp_path):
    db_path = _make_db(tmp_path / "recipes.db")
    media_dir = _make_media(tmp_path / "media")
    dest_dir = tmp_path / "backups"
    dest_dir.mkdir()
    final_path = dest_dir / "recipeinator-backup-20320304-050607.zip"
    sentinel = b"pre-existing backup bytes"
    final_path.write_bytes(sentinel)

    with pytest.raises(BackupError):
        create_backup(
            dest_dir,
            db_path,
            media_dir,
            now=datetime(2032, 3, 4, 5, 6, 7),
        )

    assert final_path.read_bytes() == sentinel
    assert list(dest_dir.iterdir()) == [final_path]


def test_default_media_dir_from_env_var(tmp_path, monkeypatch, capsys):
    db_path = _make_db(tmp_path / "recipes.db")
    media_dir = _make_media(tmp_path / "env-media")
    monkeypatch.setenv("RECIPEINATOR_MEDIA", str(media_dir))
    dest_dir = tmp_path / "backups"

    rc = main(["backup", str(dest_dir), "--db", str(db_path)])

    assert rc == 0
    zip_path = Path(capsys.readouterr().out.strip())
    assert "media/notes.txt" in _zip_names(zip_path)


def test_default_media_dir_from_db_path(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("RECIPEINATOR_MEDIA", raising=False)
    db_path = _make_db(tmp_path / "recipes.db")
    media_dir = _make_media(tmp_path / "recipes-media")
    dest_dir = tmp_path / "backups"

    rc = main(["backup", str(dest_dir), "--db", str(db_path)])

    assert rc == 0
    zip_path = Path(capsys.readouterr().out.strip())
    assert "media/pictures/invented-recipe/0123456789abcdef.jpg" in _zip_names(
        zip_path
    )


def test_missing_media_dir_still_backs_up_database(tmp_path, capsys):
    db_path = _make_db(tmp_path / "recipes.db")
    dest_dir = tmp_path / "backups"

    rc = main(
        [
            "backup",
            str(dest_dir),
            "--db",
            str(db_path),
            "--media-dir",
            str(tmp_path / "no-such-media"),
        ]
    )

    assert rc == 0
    zip_path = Path(capsys.readouterr().out.strip())
    assert _zip_names(zip_path) == {"recipes.db"}


def test_cli_rejects_destination_that_is_a_file(tmp_path, capsys):
    db_path = _make_db(tmp_path / "recipes.db")
    dest_file = tmp_path / "not-a-folder"
    dest_file.write_text("invented\n", encoding="utf-8")

    rc = main(["backup", str(dest_file), "--db", str(db_path)])

    captured = capsys.readouterr()
    assert rc == 2
    assert "destination is not a folder" in captured.err
    assert dest_file.read_text(encoding="utf-8") == "invented\n"
