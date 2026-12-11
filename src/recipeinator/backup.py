"""Create consistent ZIP backups of the Recipeinator database and media files."""

from __future__ import annotations

from datetime import datetime
import os
import sqlite3
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import quote

from recipeinator.media import default_media_dir

__all__ = [
    "BackupError",
    "backup_filename",
    "create_backup",
    "make_backup",
    "resolve_media_dir",
]


class BackupError(Exception):
    """Raised when a backup cannot be created safely."""


def backup_filename(moment: datetime) -> str:
    """Return the backup ZIP filename for a given moment."""
    return f"recipeinator-backup-{moment.strftime('%Y%m%d-%H%M%S')}.zip"


def resolve_media_dir(
    db_path: Path | str, media_dir: Path | str | None = None
) -> Path | None:
    """Return an explicit media dir, or the same default dir used by ``serve``."""
    if media_dir is not None and str(media_dir) != "":
        return Path(media_dir)
    return default_media_dir(db_path)


def _collect_media_files(media_dir: Path | None) -> list[tuple[Path, str]]:
    """Collect regular, non-symlink files under media_dir as (path, arcname)."""
    if media_dir is None:
        return []

    root = Path(media_dir)
    if not root.exists():
        return []
    if not root.is_dir():
        raise BackupError(f"media folder is not a folder: {root}")

    collected: list[tuple[Path, str]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        # os.walk does not follow symlink dirs by default; make that explicit.
        dirnames[:] = sorted(
            name for name in dirnames if not (current / name).is_symlink()
        )
        for name in sorted(filenames):
            candidate = current / name
            if candidate.is_symlink():
                continue
            if not candidate.is_file():
                continue
            try:
                relative = candidate.relative_to(root)
            except ValueError:
                continue
            collected.append((candidate, f"media/{relative.as_posix()}"))

    collected.sort(key=lambda item: item[1])
    return collected


_EXCLUDED_SETTING_KEYS: tuple[str, ...] = (
    "kroger_client_id",
    "kroger_client_secret",
)


def _scrub_secret_settings(conn: sqlite3.Connection) -> None:
    """Remove secret API credentials from the temporary backup database copy."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'settings'"
    ).fetchone()
    if row is None:
        return
    placeholders = ", ".join("?" for _ in _EXCLUDED_SETTING_KEYS)
    cursor = conn.execute(
        f"DELETE FROM settings WHERE key IN ({placeholders})",
        _EXCLUDED_SETTING_KEYS,
    )
    if cursor.rowcount:
        conn.commit()
        conn.execute("VACUUM")


def _copy_database(source_db: Path, dest_dir: Path) -> Path:
    """Make a consistent DB copy with SQLite's online backup API; return its path."""
    try:
        fd, raw_name = tempfile.mkstemp(
            dir=dest_dir, prefix=".recipes-backup-", suffix=".db"
        )
        os.close(fd)
    except OSError as exc:
        raise BackupError(f"could not create temporary database copy: {exc}") from exc

    temp_path = Path(raw_name)
    try:
        dest_conn = sqlite3.connect(temp_path)
        try:
            source_uri = "file:" + quote(str(source_db.absolute())) + "?mode=ro"
            source_conn = sqlite3.connect(source_uri, uri=True)
            try:
                source_conn.backup(dest_conn)
            finally:
                source_conn.close()
            _scrub_secret_settings(dest_conn)
        finally:
            dest_conn.close()
    except (OSError, sqlite3.Error) as exc:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise BackupError(
            f"could not back up database {source_db}: {exc}"
        ) from exc
    return temp_path


def _write_zip(
    temp_db_path: Path,
    media_files: list[tuple[Path, str]],
    dest_dir: Path,
) -> Path:
    """Write the backup ZIP to a temporary name in dest_dir; return its path."""
    try:
        fd, raw_name = tempfile.mkstemp(
            dir=dest_dir, prefix=".recipeinator-backup-", suffix=".tmp"
        )
        os.close(fd)
    except OSError as exc:
        raise BackupError(f"could not create temporary backup file: {exc}") from exc

    temp_path = Path(raw_name)
    try:
        with zipfile.ZipFile(
            temp_path, "w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            archive.write(temp_db_path, "recipes.db")
            for candidate, arcname in media_files:
                if candidate.is_symlink() or not candidate.is_file():
                    continue
                archive.write(candidate, arcname)
    except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise BackupError(f"could not create backup zip: {exc}") from exc
    return temp_path


def _publish_no_overwrite(temp_path: Path, final_path: Path) -> None:
    """Publish temp_path as final_path atomically without overwriting.

    Prefer link+unlink (an atomic, no-clobber rename equivalent on the same
    filesystem); fall back to rename only after checking the target is free.
    """
    try:
        os.link(temp_path, final_path)
    except FileExistsError as exc:
        raise BackupError(f"backup already exists: {final_path}") from exc
    except OSError:
        if os.path.lexists(final_path):
            raise BackupError(f"backup already exists: {final_path}")
        try:
            os.rename(temp_path, final_path)
        except OSError as exc:
            raise BackupError(
                f"could not publish backup {final_path}: {exc}"
            ) from exc
        return

    try:
        temp_path.unlink(missing_ok=True)
    except OSError:
        pass


def create_backup(
    dest_dir: Path | str,
    db_path: Path | str,
    media_dir: Path | str | None = None,
    *,
    now: datetime | None = None,
) -> Path:
    """Create a timestamped backup ZIP in dest_dir and return its path.

    The ZIP contains ``recipes.db`` (produced with SQLite's online backup
    API, opened read-only so the source is neither created nor migrated)
    and ``media/...`` for every regular, non-symlink file in the media
    folder. Config files and keys are never included. An existing ZIP
    with the same timestamped name is never overwritten.
    """
    dest = Path(dest_dir)
    source_db = Path(db_path)

    if str(db_path) == ":memory:" or not source_db.is_file():
        raise BackupError(f"database not found: {db_path}")
    if dest.exists() and not dest.is_dir():
        raise BackupError(f"destination is not a folder: {dest_dir}")

    resolved_media_dir = resolve_media_dir(db_path, media_dir)
    media_files = _collect_media_files(resolved_media_dir)

    moment = now if now is not None else datetime.now()
    final_path = dest / backup_filename(moment)
    if os.path.lexists(final_path):
        raise BackupError(f"backup already exists: {final_path}")

    try:
        dest.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise BackupError(
            f"could not create destination folder {dest}: {exc}"
        ) from exc
    if os.path.lexists(final_path):
        raise BackupError(f"backup already exists: {final_path}")

    temp_db_path: Path | None = None
    temp_zip_path: Path | None = None
    try:
        temp_db_path = _copy_database(source_db, dest)
        temp_zip_path = _write_zip(temp_db_path, media_files, dest)
        _publish_no_overwrite(temp_zip_path, final_path)
    finally:
        for temp_path in (temp_db_path, temp_zip_path):
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
    return final_path


make_backup = create_backup
