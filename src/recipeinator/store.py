"""SQLite store and schema migrations for Recipeinator."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from recipeinator import config
from recipeinator.format import _split_table_row, parse_markdown, render_markdown
from recipeinator.media import MAX_PICTURES, is_managed_path
from recipeinator.model import (
    CAPTURE_TYPES,
    FLAG_VALUES,
    MADE_EARLIEST,
    MADE_MAX_ENTRIES,
    RATING_VALUES,
    REVIEW_MAX_CHARS,
    SOURCE_DETAIL_FIELDS,
    SOURCE_RELATIONS,
    SOURCE_TYPES,
    STATUS_VALUES,
    Recipe,
    VERSION_MAX_CHARS,
    format_made,
    normalize_source_type,
    parse_made,
    recipe_pictures,
)
from recipeinator.validate import Problem, validate_markdown
from recipeinator.titlesort import title_key

DB_ENV = "RECIPEINATOR_DB"
MAX_STORY_CHARS = 20_000

RECIPE_ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*", re.ASCII)

_STATUS_VALUES_SET: frozenset[str] = frozenset(STATUS_VALUES)
_SOURCE_TYPES_SET: frozenset[str] = frozenset(SOURCE_TYPES)
_SOURCE_RELATIONS_SET: frozenset[str] = frozenset(SOURCE_RELATIONS)
_FLAG_VALUES_SET: frozenset[str] = frozenset(FLAG_VALUES)
_RATING_VALUES_SET: frozenset[str] = frozenset(RATING_VALUES)
_FLAG_BULK_MAP: dict[str, str] = {
    "thumbs up": "Thumbs up",
    "thumbs down": "Thumbs down",
    "clear": "",
}
_BULK_FIELDS: frozenset[str] = frozenset(
    {"tag", "category", "status", "cookbook", "flag", "private"}
)
_UPDATABLE_INFO_FIELDS: frozenset[str] = frozenset(
    (
        "Status",
        "Category",
        "Tags",
        "Cookbooks",
        "Source type",
        "Flag",
        "Rating",
        "Review",
        "Version",
        "Private",
        "Capture type",
        *SOURCE_DETAIL_FIELDS,
    )
)
_SORT_FIELDS: frozenset[str] = frozenset(
    {
        "title",
        "category",
        "status",
        "shared_by",
        "review",
        "flag",
        "rating",
        "times_made",
        "last_made",
    }
)

MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE recipes (
        recipe_id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL,
        shared_by TEXT NOT NULL DEFAULT '',
        needs_review INTEGER NOT NULL DEFAULT 0,
        edited_in_app INTEGER NOT NULL DEFAULT 0,
        markdown TEXT NOT NULL,
        search_text TEXT NOT NULL DEFAULT '',
        source_path TEXT,
        source_hash TEXT
    );

    CREATE TABLE recipe_tags (
        recipe_id TEXT NOT NULL REFERENCES recipes(recipe_id) ON DELETE CASCADE,
        pos INTEGER NOT NULL,
        tag TEXT NOT NULL,
        PRIMARY KEY (recipe_id, pos)
    );

    CREATE INDEX idx_recipe_tags_tag ON recipe_tags(tag COLLATE NOCASE);

    CREATE TABLE recipe_ingredients (
        recipe_id TEXT NOT NULL REFERENCES recipes(recipe_id) ON DELETE CASCADE,
        pos INTEGER NOT NULL,
        name TEXT NOT NULL,
        PRIMARY KEY (recipe_id, pos)
    );

    CREATE INDEX idx_recipe_ingredients_recipe ON recipe_ingredients(recipe_id);
    """,
    """
    CREATE TABLE recipe_cookbooks (
        recipe_id TEXT NOT NULL REFERENCES recipes(recipe_id) ON DELETE CASCADE,
        pos INTEGER NOT NULL,
        cookbook TEXT NOT NULL,
        PRIMARY KEY (recipe_id, pos)
    );

    CREATE INDEX idx_recipe_cookbooks_cookbook ON recipe_cookbooks(cookbook COLLATE NOCASE);
    """,
    """
    ALTER TABLE recipes ADD COLUMN flag TEXT NOT NULL DEFAULT '';
    ALTER TABLE recipes ADD COLUMN rating INTEGER NOT NULL DEFAULT 0;
    """,
    """
    CREATE TABLE sheet_sync_base (
        target TEXT NOT NULL,
        recipe_id TEXT NOT NULL,
        row_json TEXT NOT NULL,
        PRIMARY KEY (target, recipe_id)
    );
    CREATE TABLE sheet_sync_meta (
        target TEXT PRIMARY KEY,
        last_push TEXT NOT NULL DEFAULT ''
    );
    """,
    """
    ALTER TABLE recipes ADD COLUMN times_made INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE recipes ADD COLUMN last_made TEXT NOT NULL DEFAULT '';
    """,
    """
    CREATE TABLE settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL DEFAULT ''
    );
    """,
    """
    CREATE TABLE purchases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        item TEXT NOT NULL,
        store TEXT NOT NULL DEFAULT '',
        bought_on TEXT NOT NULL,
        price_cents INTEGER NOT NULL,
        quantity REAL NOT NULL DEFAULT 1,
        size_amount REAL,
        size_unit TEXT NOT NULL DEFAULT '',
        upc TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_purchases_item ON purchases(item);
    CREATE INDEX idx_purchases_store ON purchases(store);
    CREATE INDEX idx_purchases_bought_on ON purchases(bought_on);
    """,
    """
    CREATE TABLE recipe_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        recipe_id TEXT NOT NULL,
        markdown TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        saved_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE INDEX idx_recipe_history_recipe ON recipe_history(recipe_id, id);
    CREATE TRIGGER trg_recipe_history_after_update
    AFTER UPDATE OF markdown ON recipes
    WHEN OLD.markdown <> NEW.markdown
    BEGIN
        INSERT INTO recipe_history (recipe_id, markdown, reason)
        VALUES (OLD.recipe_id, OLD.markdown, 'changed');
        DELETE FROM recipe_history
         WHERE recipe_id = OLD.recipe_id
           AND id NOT IN (
               SELECT id FROM recipe_history
                WHERE recipe_id = OLD.recipe_id
                ORDER BY id DESC
                LIMIT 50
           );
    END;
    CREATE TRIGGER trg_recipe_history_after_delete
    AFTER DELETE ON recipes
    BEGIN
        INSERT INTO recipe_history (recipe_id, markdown, reason)
        VALUES (OLD.recipe_id, OLD.markdown, 'deleted');
        DELETE FROM recipe_history
         WHERE recipe_id = OLD.recipe_id
           AND id NOT IN (
               SELECT id FROM recipe_history
                WHERE recipe_id = OLD.recipe_id
                ORDER BY id DESC
                LIMIT 50
           );
    END;
    """,
    """
    CREATE TABLE auth_sessions (
        token_hash TEXT PRIMARY KEY,
        created_at INTEGER,
        expires_at INTEGER
    );
    CREATE TABLE api_tokens (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT,
        token_hash TEXT UNIQUE,
        scope TEXT,
        created_at TEXT,
        last_used TEXT
    );
    """,
    """
    CREATE TABLE guests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        allergies TEXT NOT NULL DEFAULT '',
        dislikes TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT ''
    );
    """,
    """
    CREATE TABLE agent_activity (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        channel TEXT NOT NULL,
        actor TEXT NOT NULL DEFAULT '',
        operation TEXT NOT NULL,
        summary TEXT NOT NULL DEFAULT '',
        ok INTEGER NOT NULL DEFAULT 1
    );
    CREATE INDEX idx_agent_activity_at ON agent_activity(id DESC);
    """,
    """
    CREATE TABLE cookbooks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL UNIQUE COLLATE NOCASE,
        isbn TEXT NOT NULL DEFAULT '',
        rules_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE TABLE import_examples (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        cookbook_id INTEGER REFERENCES cookbooks(id) ON DELETE SET NULL,
        source_text TEXT NOT NULL,
        guessed_markdown TEXT NOT NULL DEFAULT '',
        final_markdown TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS kroger_price_cache (
        item_key TEXT NOT NULL,
        location_id TEXT NOT NULL,
        fetched_at INTEGER NOT NULL,
        matches_json TEXT NOT NULL DEFAULT '[]',
        PRIMARY KEY (item_key, location_id)
    );
    CREATE TABLE IF NOT EXISTS kroger_item_choices (
        item_key TEXT PRIMARY KEY,
        product_id TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        size TEXT NOT NULL DEFAULT '',
        updated_at INTEGER NOT NULL DEFAULT 0
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS barcode_cache (
        barcode TEXT PRIMARY KEY,
        name TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT '',
        fetched_at TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS pantry_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        item TEXT NOT NULL,
        barcode TEXT NOT NULL DEFAULT '',
        action TEXT NOT NULL,
        timestamp TEXT NOT NULL,
        local_date TEXT NOT NULL,
        device_label TEXT NOT NULL DEFAULT '',
        device_summary TEXT NOT NULL DEFAULT '',
        who TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_pantry_events_id ON pantry_events(id DESC);
    CREATE INDEX IF NOT EXISTS idx_pantry_events_action_date ON pantry_events(action, local_date);
    """,
)

SCHEMA_VERSION: int = len(MIGRATIONS)


class StoreError(Exception):
    """Raised when the SQLite store cannot be opened or migrated."""


@dataclass(frozen=True)
class RecipeRow:
    recipe_id: str
    title: str
    category: str
    status: str
    shared_by: str
    tags: tuple[str, ...]
    needs_review: bool
    edited_in_app: bool
    cookbooks: tuple[str, ...] = ()
    flag: str = ""
    rating: int = 0
    times_made: int = 0
    last_made: str = ""
    version: str = field(default="", compare=False, repr=False)


@dataclass(frozen=True)
class MadeStat:
    recipe_id: str
    title: str
    count: int
    last_made: date
    version: str = field(default="", compare=False, repr=False)


@dataclass(frozen=True)
class _LoadState:
    markdown: str
    source_path: str | None
    source_hash: str | None
    edited_in_app: bool


def default_db_path() -> Path:
    """Return the default SQLite database path."""
    env_path = os.environ.get(DB_ENV)
    if env_path:
        return Path(env_path)
    return config.default_config_path().parent / "recipes.db"


def is_valid_recipe_id(recipe_id: str) -> bool:
    """Return True when recipe_id matches the safe slug pattern."""
    return RECIPE_ID_RE.fullmatch(recipe_id) is not None


def canonical_hash(canonical_markdown: str) -> str:
    """Return the SHA-256 hex digest of canonical recipe Markdown."""
    return hashlib.sha256(canonical_markdown.encode("utf-8")).hexdigest()


def _contains_newline(value: str) -> bool:
    return bool(value) and value.splitlines() != [value]


def _extract_tags(recipe: Recipe) -> tuple[str, ...]:
    raw = recipe.info.get("Tags", "")
    if not raw:
        return ()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _extract_cookbooks(recipe: Recipe) -> tuple[str, ...]:
    raw = recipe.info.get("Cookbooks", "")
    if not raw:
        return ()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _normalize_csv_field(raw: str) -> str:
    seen: set[str] = set()
    items: list[str] = []
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        cf = cleaned.casefold()
        if cf not in seen:
            seen.add(cf)
            items.append(cleaned)
    return ", ".join(items)


def _build_search_text(recipe: Recipe) -> str:
    parts: list[str] = [recipe.title]
    for key, value in recipe.info.items():
        if key == "Made":
            continue
        if value:
            parts.append(value)
    for ing in recipe.ingredients:
        if ing.name:
            parts.append(ing.name)
        if ing.preparation:
            parts.append(ing.preparation)
    for label in recipe.ingredient_groups.values():
        if label:
            parts.append(label)
    for step in recipe.instructions:
        if step:
            parts.append(step)
    for label in recipe.instruction_groups.values():
        if label:
            parts.append(label)
    if recipe.story:
        parts.append(recipe.story)
    if recipe.notes:
        parts.append(recipe.notes)
    if recipe.source_note:
        parts.append(recipe.source_note)
    return "\n".join(parts)


def _derive_flag(recipe: Recipe) -> str:
    raw = recipe.info.get("Flag", "").strip()
    if raw == "Thumbs up":
        return "up"
    if raw == "Thumbs down":
        return "down"
    return ""


def _derive_rating(recipe: Recipe) -> int:
    raw = recipe.info.get("Rating", "").strip()
    if raw in _RATING_VALUES_SET:
        return int(raw)
    return 0


def _private_from_markdown(markdown: str) -> bool:
    match = re.search(
        r"^\| Private \| ((?:\\.|[^|])*) \|$",
        markdown,
        re.MULTILINE,
    )
    if match is None:
        return False
    return match.group(1).strip().replace("\\|", "|").casefold() == "yes"


def _parse_private_filter(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if not isinstance(value, str):
        return None
    cleaned = value.strip().casefold()
    if cleaned in ("yes", "y", "true", "1", "on", "private", "mark private"):
        return True
    if cleaned in (
        "no",
        "n",
        "false",
        "0",
        "off",
        "not private",
        "unprivate",
        "clear",
        "none",
        "public",
    ):
        return False
    return None


def _derive_made(recipe: Recipe) -> tuple[int, str]:
    dates = parse_made(recipe.info.get("Made"))
    if not dates:
        return 0, ""
    return len(dates), max(dates).isoformat()


def _version_and_variant(markdown: str) -> tuple[str, str]:
    """Return (Version, Variant of) stripped values from canonical Markdown."""
    def _value(field_name: str) -> str:
        match = re.search(
            rf"^\| {re.escape(field_name)} \| ((?:\\.|[^|])*) \|$",
            markdown,
            re.MULTILINE,
        )
        if match is None:
            return ""
        return match.group(1).strip().replace("\\|", "|")

    return _value("Version"), _value("Variant of")


def _derive_fields(
    recipe: Recipe,
) -> tuple[
    str,
    str,
    str,
    str,
    int,
    tuple[str, ...],
    list[str],
    tuple[str, ...],
    str,
    str,
    int,
    int,
    str,
]:
    title = recipe.title
    category = recipe.info.get("Category", "")
    status = recipe.info.get("Status") or "Untested"
    shared_by = recipe.info.get("Shared by", "")
    needs_review = 1 if recipe.info.get("Import review", "").strip() else 0
    tags = _extract_tags(recipe)
    ingredients = [ing.name for ing in recipe.ingredients]
    cookbooks = _extract_cookbooks(recipe)
    search_text = _build_search_text(recipe)
    flag = _derive_flag(recipe)
    rating = _derive_rating(recipe)
    times_made, last_made = _derive_made(recipe)
    return (
        title,
        category,
        status,
        shared_by,
        needs_review,
        tags,
        ingredients,
        cookbooks,
        search_text,
        flag,
        rating,
        times_made,
        last_made,
    )


def _find_recipe_id_line(text: str) -> int | None:
    """Find the 1-based line number of the Recipe ID row in Recipe Info."""
    in_info = False
    info_line: int | None = None
    pipe_count = 0
    for ln_no, ln in enumerate(text.splitlines(), start=1):
        if ln.startswith("## ") and not ln.startswith("### "):
            sec_name = ln[3:].strip()
            if in_info:
                break
            if sec_name == "Recipe Info":
                in_info = True
                info_line = ln_no
            continue
        if not in_info:
            continue
        if ln.startswith(">") or ln.startswith(r"\>"):
            break
        if not ln.strip().startswith("|"):
            continue
        pipe_count += 1
        if pipe_count <= 2:
            continue
        try:
            cells = _split_table_row(ln, ln_no)
        except ValueError:
            continue
        if len(cells) == 2 and cells[0] == "Recipe ID":
            return ln_no
    return info_line


MIGRATION_BACKUPS_KEPT = 3
_now: Callable[[], datetime] = datetime.now


def _backup_before_migration(conn: sqlite3.Connection, db_path: Path, from_version: int) -> Path:
    """Copy the open database beside itself, so a failed update can be undone; keep only the newest few copies."""
    stamp = _now().strftime("%Y%m%d%H%M%S")
    final = db_path.with_name(f"{db_path.name}.pre-v{from_version + 1}-{stamp}.bak")
    partial = final.with_name(final.name + ".partial")
    try:
        target = sqlite3.connect(partial)
        try:
            conn.backup(target)
        finally:
            target.close()
        os.replace(partial, final)
    except (sqlite3.Error, OSError) as exc:
        partial.unlink(missing_ok=True)
        raise StoreError(f"could not copy the database before migrating: {exc}") from exc
    older = sorted(db_path.parent.glob(f"{db_path.name}.pre-v*.bak"), key=lambda path: path.stat().st_mtime)
    for stale in older[:-MIGRATION_BACKUPS_KEPT]:
        stale.unlink(missing_ok=True)
    return final


def open_store(path: Path | str) -> Store:
    """Open (creating parent directories if needed) and migrate a SQLite Store."""
    path_str = str(path)
    if path_str != ":memory:":
        db_path = Path(path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        connect_target: str | Path = db_path
    else:
        connect_target = ":memory:"

    try:
        conn = sqlite3.connect(connect_target, isolation_level=None)
    except sqlite3.Error as exc:
        raise StoreError(f"could not open database {path}: {exc}") from exc

    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        migrations = MIGRATIONS
        current_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if current_version > len(migrations):
            raise StoreError(
                f"database schema version {current_version} is newer than "
                f"supported version {len(migrations)} (database was made by a "
                "newer recipeinator)"
            )
        if connect_target != ":memory:" and 0 < current_version < len(migrations):
            _backup_before_migration(conn, db_path, current_version)
        for idx in range(current_version, len(migrations)):
            version = idx + 1
            sql = migrations[idx].strip()
            script = f"BEGIN;\n{sql}\n;\nPRAGMA user_version = {version};\nCOMMIT;"
            try:
                conn.executescript(script)
            except Exception as exc:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise StoreError(
                    f"migration {version} failed: {exc}"
                ) from exc

            if version == 2:
                has_cb_table = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'recipe_cookbooks'"
                ).fetchone()
                if has_cb_table is not None:
                    existing_rows = conn.execute(
                        "SELECT recipe_id, markdown FROM recipes"
                    ).fetchall()
                    if existing_rows:
                        conn.execute("BEGIN")
                        try:
                            for row in existing_rows:
                                rid = str(row["recipe_id"])
                                rec = parse_markdown(str(row["markdown"]))
                                cbs = _extract_cookbooks(rec)
                                if cbs:
                                    conn.executemany(
                                        "INSERT INTO recipe_cookbooks (recipe_id, pos, cookbook) VALUES (?, ?, ?)",
                                        [(rid, pos, cb) for pos, cb in enumerate(cbs)],
                                    )
                            conn.execute("COMMIT")
                        except Exception as exc:
                            if conn.in_transaction:
                                conn.execute("ROLLBACK")
                            raise StoreError(
                                f"migration 2 backfill failed: {exc}"
                            ) from exc

            if version == 3:
                existing_rows = conn.execute(
                    "SELECT recipe_id, markdown FROM recipes"
                ).fetchall()
                if existing_rows:
                    conn.execute("BEGIN")
                    try:
                        for row in existing_rows:
                            rid = str(row["recipe_id"])
                            rec = parse_markdown(str(row["markdown"]))
                            flag_val = _derive_flag(rec)
                            rating_val = _derive_rating(rec)
                            if flag_val or rating_val:
                                conn.execute(
                                    "UPDATE recipes SET flag = ?, rating = ? WHERE recipe_id = ?",
                                    (flag_val, rating_val, rid),
                                )
                        conn.execute("COMMIT")
                    except Exception as exc:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                        raise StoreError(
                            f"migration 3 backfill failed: {exc}"
                        ) from exc

            if version == 5:
                existing_rows = conn.execute(
                    "SELECT recipe_id, markdown FROM recipes"
                ).fetchall()
                if existing_rows:
                    conn.execute("BEGIN")
                    try:
                        for row in existing_rows:
                            rid = str(row["recipe_id"])
                            rec = parse_markdown(str(row["markdown"]))
                            times_made_val, last_made_val = _derive_made(rec)
                            search_text_val = _build_search_text(rec)
                            conn.execute(
                                """
                                UPDATE recipes
                                   SET times_made = ?,
                                       last_made = ?,
                                       search_text = ?
                                 WHERE recipe_id = ?
                                """,
                                (times_made_val, last_made_val, search_text_val, rid),
                            )
                        conn.execute("COMMIT")
                    except Exception as exc:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                        raise StoreError(
                            f"migration 5 backfill failed: {exc}"
                        ) from exc
    except Exception:
        conn.close()
        raise

    return Store(conn)


class Store:
    """SQLite-backed recipe store."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._closed = False

    def __enter__(self) -> Store:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        if not self._closed:
            self._conn.close()
            self._closed = True

    @contextmanager
    def _transaction(self, *, immediate: bool = False) -> Iterator[None]:
        self._conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield
        except Exception:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK")
            raise
        else:
            self._conn.execute("COMMIT")

    def _write_derived_children(
        self,
        recipe_id: str,
        tags: tuple[str, ...],
        ingredients: list[str],
        cookbooks: tuple[str, ...] = (),
    ) -> None:
        self._conn.execute(
            "DELETE FROM recipe_tags WHERE recipe_id = ?", (recipe_id,)
        )
        if tags:
            self._conn.executemany(
                "INSERT INTO recipe_tags (recipe_id, pos, tag) VALUES (?, ?, ?)",
                [(recipe_id, pos, tag) for pos, tag in enumerate(tags)],
            )
        self._conn.execute(
            "DELETE FROM recipe_ingredients WHERE recipe_id = ?", (recipe_id,)
        )
        if ingredients:
            self._conn.executemany(
                "INSERT INTO recipe_ingredients (recipe_id, pos, name) VALUES (?, ?, ?)",
                [(recipe_id, pos, name) for pos, name in enumerate(ingredients)],
            )
        self._conn.execute(
            "DELETE FROM recipe_cookbooks WHERE recipe_id = ?", (recipe_id,)
        )
        if cookbooks:
            self._conn.executemany(
                "INSERT INTO recipe_cookbooks (recipe_id, pos, cookbook) VALUES (?, ?, ?)",
                [(recipe_id, pos, cb) for pos, cb in enumerate(cookbooks)],
            )

    def _update_in_app(self, recipe: Recipe, canonical_md: str) -> None:
        (
            title,
            category,
            status,
            shared_by,
            needs_review,
            tags,
            ingredients,
            cookbooks,
            search_text,
            flag,
            rating,
            times_made,
            last_made,
        ) = _derive_fields(recipe)
        self._conn.execute(
            """
            UPDATE recipes
               SET title = ?,
                   category = ?,
                   status = ?,
                   shared_by = ?,
                   needs_review = ?,
                   edited_in_app = 1,
                   markdown = ?,
                   search_text = ?,
                   flag = ?,
                   rating = ?,
                   times_made = ?,
                   last_made = ?
             WHERE recipe_id = ?
            """,
            (
                title,
                category,
                status,
                shared_by,
                needs_review,
                canonical_md,
                search_text,
                flag,
                rating,
                times_made,
                last_made,
                recipe.recipe_id,
            ),
        )
        self._write_derived_children(recipe.recipe_id, tags, ingredients, cookbooks)

    # ------------------------------------------------------------------
    # Internal helpers for recipeinator.loader
    # ------------------------------------------------------------------

    def _get_load_state(self, recipe_id: str) -> _LoadState | None:
        row = self._conn.execute(
            """
            SELECT markdown, source_path, source_hash, edited_in_app
              FROM recipes
             WHERE recipe_id = ?
            """,
            (recipe_id,),
        ).fetchone()
        if row is None:
            return None
        return _LoadState(
            markdown=row["markdown"],
            source_path=row["source_path"],
            source_hash=row["source_hash"],
            edited_in_app=bool(row["edited_in_app"]),
        )

    def _upsert_from_file(
        self,
        recipe: Recipe,
        canonical_md: str,
        source_path: str,
        source_hash: str,
    ) -> None:
        (
            title,
            category,
            status,
            shared_by,
            needs_review,
            tags,
            ingredients,
            cookbooks,
            search_text,
            flag,
            rating,
            times_made,
            last_made,
        ) = _derive_fields(recipe)
        with self._transaction():
            self._conn.execute(
                """
                INSERT INTO recipes (
                    recipe_id, title, category, status, shared_by,
                    needs_review, edited_in_app, markdown, search_text,
                    source_path, source_hash, flag, rating, times_made, last_made
                )
                VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(recipe_id) DO UPDATE SET
                    title = excluded.title,
                    category = excluded.category,
                    status = excluded.status,
                    shared_by = excluded.shared_by,
                    needs_review = excluded.needs_review,
                    edited_in_app = 0,
                    markdown = excluded.markdown,
                    search_text = excluded.search_text,
                    source_path = excluded.source_path,
                    source_hash = excluded.source_hash,
                    flag = excluded.flag,
                    rating = excluded.rating,
                    times_made = excluded.times_made,
                    last_made = excluded.last_made
                """,
                (
                    recipe.recipe_id,
                    title,
                    category,
                    status,
                    shared_by,
                    needs_review,
                    canonical_md,
                    search_text,
                    source_path,
                    source_hash,
                    flag,
                    rating,
                    times_made,
                    last_made,
                ),
            )
            self._write_derived_children(recipe.recipe_id, tags, ingredients, cookbooks)

    def _record_unchanged_source(
        self, recipe_id: str, source_path: str, source_hash: str
    ) -> None:
        with self._transaction():
            self._conn.execute(
                """
                UPDATE recipes
                   SET source_path = ?,
                       source_hash = ?,
                       edited_in_app = 0
                 WHERE recipe_id = ?
                """,
                (source_path, source_hash, recipe_id),
            )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def list_recipes(
        self,
        *,
        category: str | None = None,
        shared_by: str | None = None,
        status: str | None = None,
        tag: str | None = None,
        cookbook: str | None = None,
        ingredient: str | None = None,
        text: str | None = None,
        review: str | None = None,
        flag: str | None = None,
        rating: str | None = None,
        private: bool | str | None = None,
        sort: str = "title",
        descending: bool = False,
    ) -> list[RecipeRow]:
        """List recipes matching all given filters, sorted as requested."""
        recipe_rows = self._conn.execute(
            """
            SELECT recipe_id, title, category, status, shared_by,
                   needs_review, edited_in_app, search_text, flag, rating,
                   times_made, last_made, markdown
              FROM recipes
            """
        ).fetchall()

        tags_by_id: dict[str, list[str]] = {}
        for trow in self._conn.execute(
            "SELECT recipe_id, tag FROM recipe_tags ORDER BY recipe_id, pos"
        ):
            tags_by_id.setdefault(trow["recipe_id"], []).append(trow["tag"])

        cookbooks_by_id: dict[str, list[str]] = {}
        for cbrow in self._conn.execute(
            "SELECT recipe_id, cookbook FROM recipe_cookbooks ORDER BY recipe_id, pos"
        ):
            cookbooks_by_id.setdefault(cbrow["recipe_id"], []).append(cbrow["cookbook"])

        ing_by_id: dict[str, list[str]] = {}
        if ingredient:
            for irow in self._conn.execute(
                "SELECT recipe_id, name FROM recipe_ingredients ORDER BY recipe_id, pos"
            ):
                ing_by_id.setdefault(irow["recipe_id"], []).append(irow["name"])

        cat_cf = category.casefold() if category else None
        shared_cf = shared_by.casefold() if shared_by else None
        status_cf = status.casefold() if status else None
        tag_cf = tag.casefold() if tag else None
        cb_cf = cookbook.casefold() if cookbook else None
        ing_cf = ingredient.casefold() if ingredient else None
        text_cf = text.casefold() if text else None
        review_cf = review.casefold() if review else None
        if review_cf not in ("needs", "done"):
            review_cf = None
        flag_cf = flag.casefold() if flag else None
        if flag_cf not in ("up", "down", "none"):
            flag_cf = None
        rating_cf = rating.strip().casefold() if rating else None
        min_rating: int | None = None
        unrated_only = False
        if rating_cf == "none":
            unrated_only = True
        elif rating_cf in _RATING_VALUES_SET:
            min_rating = int(rating_cf)
        private_filter = _parse_private_filter(private)

        matched: list[RecipeRow] = []
        for row in recipe_rows:
            rid = row["recipe_id"]
            r_cat = row["category"]
            r_shared = row["shared_by"]
            r_status = row["status"]
            r_review = bool(row["needs_review"])
            r_flag = str(row["flag"])
            r_rating = int(row["rating"])
            r_private = _private_from_markdown(str(row["markdown"]))
            r_tags = tuple(tags_by_id.get(rid, ()))
            r_cookbooks = tuple(cookbooks_by_id.get(rid, ()))

            if cat_cf is not None and r_cat.casefold() != cat_cf:
                continue
            if shared_cf is not None and r_shared.casefold() != shared_cf:
                continue
            if status_cf is not None and r_status.casefold() != status_cf:
                continue
            if tag_cf is not None and not any(
                t.casefold() == tag_cf for t in r_tags
            ):
                continue
            if cb_cf is not None and not any(
                c.casefold() == cb_cf for c in r_cookbooks
            ):
                continue
            if ing_cf is not None and not any(
                ing_cf in name.casefold() for name in ing_by_id.get(rid, ())
            ):
                continue
            if text_cf is not None and text_cf not in row["search_text"].casefold():
                continue
            if review_cf == "needs" and not r_review:
                continue
            if review_cf == "done" and r_review:
                continue
            if flag_cf == "up" and r_flag != "up":
                continue
            if flag_cf == "down" and r_flag != "down":
                continue
            if flag_cf == "none" and r_flag != "":
                continue
            if unrated_only and r_rating != 0:
                continue
            if min_rating is not None and r_rating < min_rating:
                continue
            if private_filter is not None and r_private != private_filter:
                continue

            version_val, variant_val = _version_and_variant(str(row["markdown"]))
            matched.append(
                RecipeRow(
                    recipe_id=rid,
                    title=row["title"],
                    category=r_cat,
                    status=r_status,
                    shared_by=r_shared,
                    tags=r_tags,
                    needs_review=r_review,
                    edited_in_app=bool(row["edited_in_app"]),
                    cookbooks=r_cookbooks,
                    flag=r_flag,
                    rating=r_rating,
                    times_made=int(row["times_made"]),
                    last_made=str(row["last_made"]),
                    version=version_val,
                )
            )

        sort_key = sort if sort in _SORT_FIELDS else "title"

        # Stable sort by tie-breakers first: title (case-insensitive), then recipe_id.
        matched.sort(key=lambda r: (title_key(r.title), r.recipe_id))

        if sort_key == "title":
            if descending:
                matched.sort(key=lambda r: title_key(r.title), reverse=True)
            return matched

        if sort_key == "review":
            matched.sort(
                key=lambda r: 0 if r.needs_review else 1,
                reverse=descending,
            )
            return matched

        if sort_key == "status":
            matched.sort(
                key=lambda r: r.status.casefold(),
                reverse=descending,
            )
            return matched

        if sort_key == "flag":
            flagged = [r for r in matched if r.flag]
            unflagged = [r for r in matched if not r.flag]
            flagged.sort(
                key=lambda r: 0 if r.flag == "up" else 1,
                reverse=descending,
            )
            return flagged + unflagged

        if sort_key == "rating":
            rated = [r for r in matched if r.rating > 0]
            unrated = [r for r in matched if r.rating == 0]
            rated.sort(key=lambda r: r.rating, reverse=descending)
            return rated + unrated

        if sort_key == "times_made":
            made = [r for r in matched if r.times_made > 0]
            unmade = [r for r in matched if r.times_made == 0]
            made.sort(key=lambda r: r.times_made, reverse=descending)
            return made + unmade

        if sort_key == "last_made":
            made = [r for r in matched if r.times_made > 0]
            unmade = [r for r in matched if r.times_made == 0]
            made.sort(key=lambda r: r.last_made, reverse=descending)
            return made + unmade

        # category or shared_by: empty values always last in both directions.
        attr = sort_key
        non_empty = [r for r in matched if getattr(r, attr)]
        empty = [r for r in matched if not getattr(r, attr)]
        non_empty.sort(
            key=lambda r: getattr(r, attr).casefold(),
            reverse=descending,
        )
        return non_empty + empty

    def facets(self) -> dict[str, list[str]]:
        """Return distinct filter values for category, shared_by, tag, and status."""
        def _distinct_sorted(values: Iterable[str]) -> list[str]:
            by_cf: dict[str, str] = {}
            for val in values:
                if not val:
                    continue
                cf = val.casefold()
                if cf not in by_cf:
                    by_cf[cf] = val
            return sorted(by_cf.values(), key=str.casefold)

        cat_vals = (
            row["category"]
            for row in self._conn.execute(
                "SELECT category FROM recipes WHERE category != '' ORDER BY recipe_id"
            )
        )
        shared_vals = (
            row["shared_by"]
            for row in self._conn.execute(
                "SELECT shared_by FROM recipes WHERE shared_by != '' ORDER BY recipe_id"
            )
        )
        tag_vals = (
            row["tag"]
            for row in self._conn.execute(
                "SELECT tag FROM recipe_tags ORDER BY recipe_id, pos"
            )
        )
        cb_vals = (
            row["cookbook"]
            for row in self._conn.execute(
                "SELECT cookbook FROM recipe_cookbooks ORDER BY recipe_id, pos"
            )
        )

        return {
            "category": _distinct_sorted(cat_vals),
            "shared_by": _distinct_sorted(shared_vals),
            "tag": _distinct_sorted(tag_vals),
            "cookbook": _distinct_sorted(cb_vals),
            "status": list(STATUS_VALUES),
        }

    def get(self, recipe_id: str) -> Recipe | None:
        """Return the parsed Recipe for recipe_id, or None if not found."""
        row = self._conn.execute(
            "SELECT markdown FROM recipes WHERE recipe_id = ?", (recipe_id,)
        ).fetchone()
        if row is None:
            return None
        return parse_markdown(row["markdown"])

    def get_markdown(self, recipe_id: str) -> str:
        """Return the stored canonical Markdown for recipe_id, or raise KeyError."""
        row = self._conn.execute(
            "SELECT markdown FROM recipes WHERE recipe_id = ?", (recipe_id,)
        ).fetchone()
        if row is None:
            raise KeyError(recipe_id)
        return str(row["markdown"])

    def save_markdown(self, recipe_id: str, text: str) -> list[Problem]:
        """Validate and save edited Markdown for recipe_id; return problems."""
        current_md = self.get_markdown(recipe_id)  # raises KeyError if unknown

        problems = [
            problem
            for problem in validate_markdown(text)
            if not (
                problem.code == "UNKNOWN_FIELD" and "Private" in problem.message
            )
        ]
        if problems:
            return problems

        try:
            recipe = parse_markdown(text)
        except ValueError as exc:
            return [Problem("UNPARSEABLE", str(exc), None)]

        id_line = _find_recipe_id_line(text)
        extra_problems: list[Problem] = []
        if recipe.recipe_id != recipe_id:
            extra_problems.append(
                Problem(
                    "ID_CHANGED",
                    f"Recipe ID cannot be changed from '{recipe_id}' to '{recipe.recipe_id}'",
                    id_line,
                )
            )
        if not is_valid_recipe_id(recipe.recipe_id):
            extra_problems.append(
                Problem(
                    "BAD_RECIPE_ID",
                    f"Recipe ID '{recipe.recipe_id}' must use lowercase letters, digits, and single hyphens",
                    id_line,
                )
            )
        if extra_problems:
            return extra_problems

        try:
            canonical = render_markdown(recipe)
        except ValueError as exc:
            return [Problem("UNPARSEABLE", str(exc), None)]

        if canonical == current_md:
            return []

        canonical_recipe = parse_markdown(canonical)
        with self._transaction():
            self._update_in_app(canonical_recipe, canonical)
        return []

    def add_markdown(self, text: str) -> list[Problem]:
        """Validate and insert a new recipe from Markdown; return any problems."""
        problems = [
            problem
            for problem in validate_markdown(text)
            if not (
                problem.code == "UNKNOWN_FIELD" and "Private" in problem.message
            )
        ]
        if problems:
            return problems

        try:
            recipe = parse_markdown(text)
        except ValueError as exc:
            return [Problem("UNPARSEABLE", str(exc), None)]

        id_line = _find_recipe_id_line(text)
        if not is_valid_recipe_id(recipe.recipe_id):
            return [
                Problem(
                    "BAD_RECIPE_ID",
                    f"Recipe ID '{recipe.recipe_id}' must use lowercase letters, digits, and single hyphens",
                    id_line,
                )
            ]

        existing = self._conn.execute(
            "SELECT 1 FROM recipes WHERE recipe_id = ?", (recipe.recipe_id,)
        ).fetchone()
        if existing is not None:
            return [
                Problem(
                    "ID_EXISTS",
                    f"Recipe ID '{recipe.recipe_id}' already exists",
                    id_line,
                )
            ]

        try:
            canonical = render_markdown(recipe)
        except ValueError as exc:
            return [Problem("UNPARSEABLE", str(exc), None)]

        canonical_recipe = parse_markdown(canonical)
        (
            title,
            category,
            status,
            shared_by,
            needs_review,
            tags,
            ingredients,
            cookbooks,
            search_text,
            flag,
            rating,
            times_made,
            last_made,
        ) = _derive_fields(canonical_recipe)

        with self._transaction():
            self._conn.execute(
                """
                INSERT INTO recipes (
                    recipe_id, title, category, status, shared_by,
                    needs_review, edited_in_app, markdown, search_text,
                    source_path, source_hash, flag, rating, times_made, last_made
                )
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, NULL, NULL, ?, ?, ?, ?)
                """,
                (
                    canonical_recipe.recipe_id,
                    title,
                    category,
                    status,
                    shared_by,
                    needs_review,
                    canonical,
                    search_text,
                    flag,
                    rating,
                    times_made,
                    last_made,
                ),
            )
            self._write_derived_children(
                canonical_recipe.recipe_id, tags, ingredients, cookbooks
            )
        return []

    def variants_of(self, recipe_id: str) -> list[RecipeRow]:
        """Return rows of recipes whose 'Variant of' field equals recipe_id."""
        rows = self._conn.execute(
            """
            SELECT recipe_id, title, category, status, shared_by,
                   needs_review, edited_in_app, markdown, flag, rating,
                   times_made, last_made
              FROM recipes
             WHERE markdown LIKE '%Variant of%'
            """
        ).fetchall()

        matched_raw: list[sqlite3.Row] = []
        version_by_id: dict[str, str] = {}
        for row in rows:
            recipe = parse_markdown(str(row["markdown"]))
            if recipe.info.get("Variant of") == recipe_id:
                matched_raw.append(row)
                version_by_id[row["recipe_id"]] = recipe.info.get("Version", "").strip()

        if not matched_raw:
            return []

        tags_by_id: dict[str, list[str]] = {}
        for trow in self._conn.execute(
            "SELECT recipe_id, tag FROM recipe_tags ORDER BY recipe_id, pos"
        ):
            tags_by_id.setdefault(trow["recipe_id"], []).append(trow["tag"])

        cookbooks_by_id: dict[str, list[str]] = {}
        for cbrow in self._conn.execute(
            "SELECT recipe_id, cookbook FROM recipe_cookbooks ORDER BY recipe_id, pos"
        ):
            cookbooks_by_id.setdefault(cbrow["recipe_id"], []).append(cbrow["cookbook"])

        result = [
            RecipeRow(
                recipe_id=row["recipe_id"],
                title=row["title"],
                category=row["category"],
                status=row["status"],
                shared_by=row["shared_by"],
                tags=tuple(tags_by_id.get(row["recipe_id"], ())),
                needs_review=bool(row["needs_review"]),
                edited_in_app=bool(row["edited_in_app"]),
                cookbooks=tuple(cookbooks_by_id.get(row["recipe_id"], ())),
                flag=str(row["flag"]),
                rating=int(row["rating"]),
                times_made=int(row["times_made"]),
                last_made=str(row["last_made"]),
                version=version_by_id.get(row["recipe_id"], ""),
            )
            for row in matched_raw
        ]
        result.sort(key=lambda r: (title_key(r.title), r.recipe_id))
        return result

    def private_names(self) -> list[str]:
        """Return distinct private name values across all stored recipes."""
        by_cf: dict[str, str] = {}

        def _add(val: str | None) -> None:
            if not val:
                return
            cleaned = val.strip()
            if not cleaned:
                return
            cf = cleaned.casefold()
            if cf not in by_cf:
                by_cf[cf] = cleaned

        rows = self._conn.execute(
            "SELECT markdown FROM recipes ORDER BY recipe_id"
        ).fetchall()
        for row in rows:
            recipe = parse_markdown(str(row["markdown"]))
            _add(recipe.info.get("Shared by"))
            _add(recipe.info.get("Family"))
            _add(recipe.info.get("Friend of"))
            source_type = recipe.info.get("Source type", "").strip().casefold()
            if source_type in ("family", "friend"):
                _add(recipe.info.get("Creator"))

        return sorted(by_cf.values(), key=str.casefold)

    def mark_reviewed(self, recipe_id: str) -> None:
        """Remove the Import review row for recipe_id; raise KeyError if unknown."""
        current_md = self.get_markdown(recipe_id)
        recipe = parse_markdown(current_md)
        if "Import review" not in recipe.info:
            return
        recipe.info.pop("Import review", None)
        new_md = render_markdown(recipe)
        if new_md == current_md:
            return
        with self._transaction():
            self._update_in_app(recipe, new_md)

    def update_info(
        self,
        recipe_id: str,
        changes: Mapping[str, str],
        *,
        title: str | None = None,
    ) -> None:
        """Validate and apply Recipe Info metadata (and optional title) changes for recipe_id."""
        current_md = self.get_markdown(recipe_id)  # raises KeyError if unknown

        clean_title: str | None = None
        if title is not None:
            if not isinstance(title, str):
                raise ValueError("title must be a string")
            if _contains_newline(title):
                raise ValueError("title must not contain a newline")
            clean_title = title.strip()
            if not clean_title:
                raise ValueError("title must not be blank")
            if len(clean_title) > 200:
                raise ValueError("title exceeds maximum length of 200 characters")

        normalized: dict[str, str] = {}
        for key, raw_val in changes.items():
            if key not in _UPDATABLE_INFO_FIELDS:
                raise ValueError(f"unsupported info field {key!r}")
            if not isinstance(raw_val, str):
                raise ValueError(f"value for {key!r} must be a string")
            if _contains_newline(raw_val):
                raise ValueError(f"value for {key!r} must not contain a newline")
            val = raw_val.strip()
            if key == "Status":
                if val not in _STATUS_VALUES_SET:
                    allowed = ", ".join(STATUS_VALUES)
                    raise ValueError(
                        f"invalid status {val!r}; allowed values: {allowed}"
                    )
            elif key == "Capture type":
                if val and val not in CAPTURE_TYPES:
                    allowed = ", ".join(CAPTURE_TYPES)
                    raise ValueError(
                        f"invalid capture type {val!r}; allowed values: {allowed}"
                    )
            elif key == "Source type":
                val = normalize_source_type(val)
                if val and val not in _SOURCE_TYPES_SET:
                    allowed = ", ".join(SOURCE_TYPES)
                    raise ValueError(
                        f"invalid source type {val!r}; allowed values: {allowed}"
                    )
            elif key == "Source relation":
                if val and val not in _SOURCE_RELATIONS_SET:
                    allowed = ", ".join(SOURCE_RELATIONS)
                    raise ValueError(
                        f"invalid source relation {val!r}; allowed values: {allowed}"
                    )
            elif key == "Flag":
                if val and val not in _FLAG_VALUES_SET:
                    allowed = ", ".join(FLAG_VALUES)
                    raise ValueError(
                        f"invalid flag {val!r}; allowed values: {allowed}"
                    )
            elif key == "Rating":
                if val == "0":
                    val = ""
                elif val and val not in _RATING_VALUES_SET:
                    allowed = ", ".join(RATING_VALUES)
                    raise ValueError(
                        f"invalid rating {val!r}; allowed values: {allowed}"
                    )
            elif key == "Private":
                if val.casefold() in ("yes", "y", "true", "1", "on"):
                    val = "Yes"
                elif val.casefold() in ("", "no", "n", "false", "0", "off"):
                    val = ""
                else:
                    raise ValueError(
                        f"invalid private value {val!r}; allowed values: Yes, No"
                    )
            elif key == "Review":
                if len(val) > REVIEW_MAX_CHARS:
                    raise ValueError(
                        f"review exceeds maximum length of {REVIEW_MAX_CHARS} characters"
                    )
            elif key == "Version":
                if len(val) > VERSION_MAX_CHARS:
                    raise ValueError(
                        f"version exceeds maximum length of {VERSION_MAX_CHARS} characters"
                    )
            elif key in ("Tags", "Cookbooks"):
                val = _normalize_csv_field(val)
            normalized[key] = val

        if not normalized and clean_title is None:
            return

        recipe = parse_markdown(current_md)
        if clean_title is not None:
            recipe.title = clean_title
        for key, val in normalized.items():
            if val:
                recipe.info[key] = val
            else:
                recipe.info.pop(key, None)

        new_md = render_markdown(recipe)
        if new_md == current_md:
            return

        canonical_recipe = parse_markdown(new_md)
        with self._transaction():
            self._update_in_app(canonical_recipe, new_md)

    def set_version(self, recipe_id: str, version: str) -> None:
        """Set or clear the Version info field for recipe_id."""
        if not isinstance(version, str):
            raise ValueError("version must be a string")
        self.update_info(recipe_id, {"Version": version.strip()})

    def set_private(self, recipe_id: str, private: bool) -> None:
        """Mark recipe_id private (Yes) or not private (field absent)."""
        self.update_info(
            recipe_id, {"Private": "Yes" if private else ""}
        )

    def bulk_apply(
        self, recipe_ids: Iterable[str], *, field: str, value: str
    ) -> int:
        """Apply a tag, cookbook, category, or status to multiple recipes in one transaction."""
        if _contains_newline(value):
            raise ValueError("bulk value must not contain a newline")
        clean = value.strip()
        if field in ("is_private", "private_flag"):
            field = "private"
        if field not in _BULK_FIELDS:
            raise ValueError(
                f"unsupported bulk field {field!r}; expected one of: category, cookbook, status, tag, flag"
            )
        if not clean:
            raise ValueError("bulk value must not be empty")
        if field == "tag" and "," in clean:
            raise ValueError("tag value must not contain a comma")
        if field == "cookbook" and "," in clean:
            raise ValueError("cookbook value must not contain a comma")
        if field == "status" and clean not in _STATUS_VALUES_SET:
            allowed = ", ".join(STATUS_VALUES)
            raise ValueError(
                f"invalid status {clean!r}; allowed values: {allowed}"
            )
        flag_target: str | None = None
        if field == "flag":
            flag_target = _FLAG_BULK_MAP.get(clean.casefold())
            if flag_target is None:
                raise ValueError(
                    f"invalid flag {clean!r}; allowed values: Thumbs up, Thumbs down, Clear"
                )
        private_target: bool | None = None
        if field == "private":
            private_target = _parse_private_filter(clean)
            if private_target is None:
                raise ValueError(
                    f"invalid private {clean!r}; allowed values: Yes, No, Private, Not private"
                )

        unique_ids = list(dict.fromkeys(recipe_ids))
        applied = 0
        with self._transaction():
            for rid in unique_ids:
                row = self._conn.execute(
                    "SELECT markdown FROM recipes WHERE recipe_id = ?", (rid,)
                ).fetchone()
                if row is None:
                    continue
                applied += 1
                current_md = str(row["markdown"])
                recipe = parse_markdown(current_md)
                if field == "tag":
                    existing = [
                        t.strip()
                        for t in recipe.info.get("Tags", "").split(",")
                        if t.strip()
                    ]
                    if clean.casefold() not in {t.casefold() for t in existing}:
                        existing.append(clean)
                        recipe.info["Tags"] = ", ".join(existing)
                elif field == "cookbook":
                    existing = [
                        c.strip()
                        for c in recipe.info.get("Cookbooks", "").split(",")
                        if c.strip()
                    ]
                    if clean.casefold() not in {c.casefold() for c in existing}:
                        existing.append(clean)
                        recipe.info["Cookbooks"] = ", ".join(existing)
                elif field == "category":
                    recipe.info["Category"] = clean
                elif field == "status":
                    recipe.info["Status"] = clean
                elif field == "flag":
                    assert flag_target is not None
                    if flag_target:
                        recipe.info["Flag"] = flag_target
                    else:
                        recipe.info.pop("Flag", None)
                elif field == "private":
                    assert private_target is not None
                    if private_target:
                        recipe.info["Private"] = "Yes"
                    else:
                        recipe.info.pop("Private", None)

                new_md = render_markdown(recipe)
                if new_md != current_md:
                    self._update_in_app(recipe, new_md)

        return applied

    def set_story(self, recipe_id: str, text: str) -> None:
        """Set or clear the ## Story section for recipe_id."""
        current_md = self.get_markdown(recipe_id)  # raises KeyError if unknown
        if not isinstance(text, str):
            raise ValueError("story must be a string")
        normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        if len(normalized) > MAX_STORY_CHARS:
            raise ValueError(
                f"story exceeds maximum length of {MAX_STORY_CHARS} characters"
            )

        recipe = parse_markdown(current_md)
        recipe.story = normalized if normalized else None
        new_md = render_markdown(recipe)
        if new_md == current_md:
            return
        canonical_recipe = parse_markdown(new_md)
        with self._transaction():
            self._update_in_app(canonical_recipe, new_md)

    def add_picture(
        self, recipe_id: str, rel_path: str, *, lead: bool = False
    ) -> None:
        """Attach a managed picture path to recipe_id, optionally making it the lead."""
        current_md = self.get_markdown(recipe_id)  # raises KeyError if unknown
        if not is_managed_path(rel_path, recipe_id):
            raise ValueError(
                f"invalid managed picture path {rel_path!r} for recipe {recipe_id!r}"
            )

        recipe = parse_markdown(current_md)
        pics = recipe_pictures(recipe)
        if rel_path in pics:
            if lead and pics[0] != rel_path:
                pics.remove(rel_path)
                pics.insert(0, rel_path)
        else:
            if len(pics) >= MAX_PICTURES:
                raise ValueError(
                    f"recipe {recipe_id!r} already has the maximum of {MAX_PICTURES} pictures"
                )
            if lead or not pics:
                pics.insert(0, rel_path)
            else:
                pics.append(rel_path)

        recipe.picture = pics[0] if pics else None
        recipe.extra_pictures = pics[1:]
        new_md = render_markdown(recipe)
        if new_md == current_md:
            return
        canonical_recipe = parse_markdown(new_md)
        with self._transaction():
            self._update_in_app(canonical_recipe, new_md)

    def remove_picture(self, recipe_id: str, rel_path: str) -> bool:
        """Remove a picture path from recipe_id; return False if not present."""
        current_md = self.get_markdown(recipe_id)  # raises KeyError if unknown
        target = rel_path.strip() if isinstance(rel_path, str) else ""
        recipe = parse_markdown(current_md)
        pics = recipe_pictures(recipe)
        if not target or target not in pics:
            return False

        pics.remove(target)
        recipe.picture = pics[0] if pics else None
        recipe.extra_pictures = pics[1:]
        new_md = render_markdown(recipe)
        if new_md != current_md:
            canonical_recipe = parse_markdown(new_md)
            with self._transaction():
                self._update_in_app(canonical_recipe, new_md)
        return True

    def set_lead_picture(self, recipe_id: str, rel_path: str) -> None:
        """Move an existing picture of recipe_id to be its lead picture."""
        current_md = self.get_markdown(recipe_id)  # raises KeyError if unknown
        target = rel_path.strip() if isinstance(rel_path, str) else ""
        recipe = parse_markdown(current_md)
        pics = recipe_pictures(recipe)
        if not target or target not in pics:
            raise ValueError(
                f"picture {rel_path!r} is not attached to recipe {recipe_id!r}"
            )
        if pics[0] == target:
            return

        pics.remove(target)
        pics.insert(0, target)
        recipe.picture = pics[0]
        recipe.extra_pictures = pics[1:]
        new_md = render_markdown(recipe)
        if new_md == current_md:
            return
        canonical_recipe = parse_markdown(new_md)
        with self._transaction():
            self._update_in_app(canonical_recipe, new_md)

    def sheet_base(self, target: str) -> dict[str, dict[str, str]]:
        """Return the stored Sheet sync base snapshot for target."""
        rows = self._conn.execute(
            """
            SELECT recipe_id, row_json
              FROM sheet_sync_base
             WHERE target = ?
             ORDER BY recipe_id
            """,
            (target,),
        ).fetchall()
        result: dict[str, dict[str, str]] = {}
        for row in rows:
            data = json.loads(str(row["row_json"]))
            result[str(row["recipe_id"])] = {
                str(k): str(v) for k, v in data.items()
            }
        return result

    def replace_sheet_base(
        self,
        target: str,
        rows: Mapping[str, Mapping[str, str]],
        *,
        pushed_at: str,
    ) -> None:
        """Replace the entire Sheet sync base snapshot for target and record last_push."""
        with self._transaction():
            self._conn.execute(
                "DELETE FROM sheet_sync_base WHERE target = ?", (target,)
            )
            if rows:
                self._conn.executemany(
                    "INSERT INTO sheet_sync_base (target, recipe_id, row_json) VALUES (?, ?, ?)",
                    [
                        (
                            target,
                            str(rid),
                            json.dumps(
                                {str(k): str(v) for k, v in vals.items()},
                                ensure_ascii=False,
                                sort_keys=True,
                            ),
                        )
                        for rid, vals in rows.items()
                    ],
                )
            self._conn.execute(
                """
                INSERT INTO sheet_sync_meta (target, last_push)
                VALUES (?, ?)
                ON CONFLICT(target) DO UPDATE SET last_push = excluded.last_push
                """,
                (target, pushed_at),
            )

    def update_sheet_base(
        self, target: str, rows: Mapping[str, Mapping[str, str]]
    ) -> None:
        """Upsert individual recipe rows in the Sheet sync base snapshot for target."""
        if not rows:
            return
        with self._transaction():
            self._conn.executemany(
                """
                INSERT INTO sheet_sync_base (target, recipe_id, row_json)
                VALUES (?, ?, ?)
                ON CONFLICT(target, recipe_id) DO UPDATE SET row_json = excluded.row_json
                """,
                [
                    (
                        target,
                        str(rid),
                        json.dumps(
                            {str(k): str(v) for k, v in vals.items()},
                            ensure_ascii=False,
                            sort_keys=True,
                        ),
                    )
                    for rid, vals in rows.items()
                ],
            )

    def sheet_last_push(self, target: str) -> str | None:
        """Return the last push ISO-8601 UTC timestamp for target, or None."""
        row = self._conn.execute(
            "SELECT last_push FROM sheet_sync_meta WHERE target = ?", (target,)
        ).fetchone()
        if row is None:
            return None
        val = str(row["last_push"])
        return val if val else None

    def add_made(
        self,
        recipe_id: str,
        when: date | None = None,
        *,
        today: date | None = None,
    ) -> int:
        """Append one make date to recipe_id inside a write transaction; return new count."""
        effective_today = today if today is not None else date.today()
        effective_when = when if when is not None else effective_today

        with self._transaction(immediate=True):
            row = self._conn.execute(
                "SELECT markdown FROM recipes WHERE recipe_id = ?", (recipe_id,)
            ).fetchone()
            if row is None:
                raise KeyError(recipe_id)
            if effective_when > effective_today:
                raise ValueError(
                    f"Made date {effective_when.isoformat()} cannot be in the future"
                )
            if effective_when < MADE_EARLIEST:
                raise ValueError(
                    f"Made date {effective_when.isoformat()} must be on or after "
                    f"{MADE_EARLIEST.isoformat()}"
                )
            recipe = parse_markdown(str(row["markdown"]))
            dates = parse_made(recipe.info.get("Made"))
            if len(dates) >= MADE_MAX_ENTRIES:
                raise ValueError(
                    f"Recipe already has the maximum of {MADE_MAX_ENTRIES} made entries"
                )
            dates.append(effective_when)
            recipe.info["Made"] = format_made(dates)
            new_md = render_markdown(recipe)
            canonical_recipe = parse_markdown(new_md)
            self._update_in_app(canonical_recipe, new_md)
            return len(dates)

    def undo_made(self, recipe_id: str) -> date | None:
        """Remove the last added make date for recipe_id; return it or None."""
        with self._transaction(immediate=True):
            row = self._conn.execute(
                "SELECT markdown FROM recipes WHERE recipe_id = ?", (recipe_id,)
            ).fetchone()
            if row is None:
                raise KeyError(recipe_id)
            recipe = parse_markdown(str(row["markdown"]))
            dates = parse_made(recipe.info.get("Made"))
            if not dates:
                return None
            removed = dates.pop()
            if dates:
                recipe.info["Made"] = format_made(dates)
            else:
                recipe.info.pop("Made", None)
            new_md = render_markdown(recipe)
            canonical_recipe = parse_markdown(new_md)
            self._update_in_app(canonical_recipe, new_md)
            return removed

    def top_made(
        self, *, since: date | None = None, limit: int = 10
    ) -> list[MadeStat]:
        """Return the most-made recipes on or after since, up to limit."""
        if limit <= 0:
            return []
        rows = self._conn.execute(
            """
            SELECT recipe_id, title, markdown
              FROM recipes
             WHERE times_made > 0
            """
        ).fetchall()
        stats: list[MadeStat] = []
        for row in rows:
            recipe = parse_markdown(str(row["markdown"]))
            dates = parse_made(recipe.info.get("Made"))
            if since is not None:
                dates = [d for d in dates if d >= since]
            if not dates:
                continue
            stats.append(
                MadeStat(
                    recipe_id=str(row["recipe_id"]),
                    title=str(row["title"]),
                    version=recipe.info.get("Version", "").strip(),
                    count=len(dates),
                    last_made=max(dates),
                )
            )
        stats.sort(
            key=lambda s: (
                -s.count,
                -s.last_made.toordinal(),
                title_key(s.title),
                s.recipe_id,
            )
        )
        return stats[:limit]

    def not_made_lately(self, *, limit: int = 10) -> list[MadeStat]:
        """Return previously made recipes ordered oldest last_made first, up to limit."""
        if limit <= 0:
            return []
        rows = self._conn.execute(
            """
            SELECT recipe_id, title, times_made, last_made, markdown
              FROM recipes
             WHERE times_made > 0 AND last_made != ''
            """
        ).fetchall()
        stats: list[MadeStat] = []
        for row in rows:
            version_val, _variant_val = _version_and_variant(str(row["markdown"]))
            stats.append(
                MadeStat(
                    recipe_id=str(row["recipe_id"]),
                    title=str(row["title"]),
                    version=version_val,
                    count=int(row["times_made"]),
                    last_made=date.fromisoformat(str(row["last_made"])),
                )
            )
        stats.sort(key=lambda s: (s.last_made, title_key(s.title), s.recipe_id))
        return stats[:limit]

    def get_setting(self, key: str) -> str | None:
        """Return the value for a private app setting, or None."""
        cleaned = key.strip() if isinstance(key, str) else ""
        if not cleaned:
            return None
        row = self._conn.execute(
            "SELECT value FROM settings WHERE key = ?", (cleaned,)
        ).fetchone()
        if row is None:
            return None
        val = str(row["value"])
        return val if val else None

    def set_setting(self, key: str, value: str) -> None:
        """Store a private app setting; an empty value clears it."""
        if not isinstance(key, str) or not key.strip():
            raise ValueError("setting key must not be empty")
        if not isinstance(value, str):
            raise ValueError("setting value must be a string")
        cleaned_key = key.strip()
        cleaned_value = value.strip()
        with self._transaction():
            if cleaned_value:
                self._conn.execute(
                    """
                    INSERT INTO settings (key, value)
                    VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (cleaned_key, cleaned_value),
                )
            else:
                self._conn.execute(
                    "DELETE FROM settings WHERE key = ?", (cleaned_key,)
                )

    def delete_setting(self, key: str) -> bool:
        """Delete a private app setting; return True when a row was removed."""
        if not isinstance(key, str) or not key.strip():
            return False
        with self._transaction():
            cursor = self._conn.execute(
                "DELETE FROM settings WHERE key = ?", (key.strip(),)
            )
            return cursor.rowcount > 0

    def get_all_settings(self) -> dict[str, str]:
        """Return all private app settings as a dict."""
        rows = self._conn.execute("SELECT key, value FROM settings ORDER BY key")
        return {str(row["key"]): str(row["value"]) for row in rows}

    def get_home_zip(self) -> str | None:
        """Return the saved home zip setting, or None."""
        val = self.get_setting("home_zip")
        if val is not None and re.fullmatch(r"[0-9]{5}", val, re.ASCII):
            return val
        return None

    def set_home_zip(self, zip_code: str) -> None:
        """Save the home zip setting after five-digit validation."""
        if not isinstance(zip_code, str) or re.fullmatch(
            r"[0-9]{5}", zip_code.strip(), re.ASCII
        ) is None:
            raise ValueError("home zip must be five digits")
        self.set_setting("home_zip", zip_code.strip())

    def clear_home_zip(self) -> None:
        """Clear the saved home zip setting."""
        self.delete_setting("home_zip")
