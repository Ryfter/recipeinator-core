"""Idempotent loader for canonical recipe Markdown folders."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.report import REPORT_FILENAME
from recipeinator.store import Store, canonical_hash, is_valid_recipe_id
from recipeinator.title_display import normalized_title_key, normalized_version_key
from recipeinator.validate import validate_markdown

OUTCOMES: tuple[str, ...] = (
    "added",
    "updated",
    "unchanged",
    "conflict",
    "overwritten",
    "invalid",
    "duplicate",
)


@dataclass(frozen=True)
class LoadItem:
    path: Path
    recipe_id: str | None
    outcome: str
    detail: str


@dataclass
class LoadReport:
    items: list[LoadItem]

    @property
    def needs_version(self) -> list[LoadItem]:
        """Items added next to a same-title recipe (see /same-name)."""
        return [item for item in self.items if "needs a Version" in item.detail]

    @property
    def needs_a_version(self) -> list[LoadItem]:
        """Alias for ``needs_version``."""
        return self.needs_version

    def counts(self) -> dict[str, int]:
        """Return counts for all seven load outcomes, including zeros."""
        result = {name: 0 for name in OUTCOMES}
        for item in self.items:
            if item.outcome in result:
                result[item.outcome] += 1
        return result


def _same_name_key(title: str, version: str) -> tuple[str, str]:
    return (
        normalized_title_key(title or ""),
        normalized_version_key(version or ""),
    )


def _build_same_name_index(store: Store) -> dict[tuple[str, str], set[str]]:
    index: dict[tuple[str, str], set[str]] = {}
    try:
        rows = store.list_recipes()
    except (AttributeError, KeyError, TypeError, ValueError):
        return index
    for row in rows:
        recipe_id = str(getattr(row, "recipe_id", "") or "")
        if not recipe_id:
            continue
        title = str(getattr(row, "title", "") or "")
        version = str(getattr(row, "version", "") or "")
        variant = str(getattr(row, "variant_of", "") or "")
        try:
            recipe = store.get(recipe_id)
        except (AttributeError, KeyError, TypeError, ValueError):
            recipe = None
        if recipe is not None:
            title = recipe.title
            version = recipe.info.get("Version", "")
            variant = recipe.info.get("Variant of", "")
        if variant.strip() or not title.strip():
            continue
        index.setdefault(_same_name_key(title, version), set()).add(recipe_id)
    return index


def _discard_same_name_id(
    index: dict[tuple[str, str], set[str]], recipe_id: str
) -> None:
    for ids in index.values():
        ids.discard(recipe_id)


def _record_same_name(
    index: dict[tuple[str, str], set[str]],
    recipe_id: str,
    key: tuple[str, str],
    *,
    is_variant: bool,
) -> None:
    _discard_same_name_id(index, recipe_id)
    if not is_variant:
        index.setdefault(key, set()).add(recipe_id)


def _collect_markdown_files(folder: Path) -> list[Path]:
    files: list[Path] = []
    stack: list[Path] = [folder]
    while stack:
        current = stack.pop()
        for entry in current.iterdir():
            rel = entry.relative_to(folder)
            if any(part.startswith(".") for part in rel.parts):
                continue
            if entry.is_dir():
                if not entry.is_symlink():
                    stack.append(entry)
            elif entry.is_file():
                if entry.name == REPORT_FILENAME:
                    continue
                if entry.suffix.lower() == ".md":
                    files.append(entry)

    files.sort(
        key=lambda p: (
            [part.casefold() for part in p.relative_to(folder).parts],
            p.relative_to(folder).as_posix(),
        )
    )
    return files


def _load_one_file(
    store: Store,
    path: Path,
    rel: Path,
    seen_ids: dict[str, Path],
    *,
    overwrite: bool,
    title_index: dict[tuple[str, str], set[str]] | None = None,
) -> LoadItem:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return LoadItem(rel, None, "invalid", f"unreadable file: {exc}")

    problems = validate_markdown(text)
    if problems:
        detail = "; ".join(f"{p.code}: {p.message}" for p in problems)
        return LoadItem(rel, None, "invalid", detail)

    try:
        recipe = parse_markdown(text)
    except ValueError as exc:
        return LoadItem(rel, None, "invalid", f"UNPARSEABLE: {exc}")

    if not is_valid_recipe_id(recipe.recipe_id):
        return LoadItem(
            rel,
            None,
            "invalid",
            f"BAD_RECIPE_ID: invalid Recipe ID '{recipe.recipe_id}'",
        )

    try:
        canonical = render_markdown(recipe)
    except ValueError as exc:
        return LoadItem(rel, None, "invalid", f"UNPARSEABLE: {exc}")

    recipe_id = recipe.recipe_id
    if recipe_id in seen_ids:
        earlier = seen_ids[recipe_id]
        return LoadItem(
            rel,
            recipe_id,
            "duplicate",
            f"duplicate of {earlier.as_posix()}",
        )
    seen_ids[recipe_id] = rel

    is_variant = bool(recipe.info.get("Variant of", "").strip())
    same_name_key = _same_name_key(
        recipe.title, recipe.info.get("Version", "")
    )
    if title_index is None:
        title_index = _build_same_name_index(store)
    same_name_matches: list[str] = []
    if not is_variant:
        same_name_matches = sorted(
            title_index.get(same_name_key, set()) - {recipe_id}
        )
    needs_version_detail = ""
    if same_name_matches:
        needs_version_detail = (
            f"needs a Version: same title as "
            f"{', '.join(same_name_matches)}; see /same-name"
        )

    abs_path = str(path.resolve())
    file_hash = canonical_hash(canonical)
    state = store._get_load_state(recipe_id)

    if state is None:
        store._upsert_from_file(recipe, canonical, abs_path, file_hash)
        _record_same_name(
            title_index, recipe_id, same_name_key, is_variant=is_variant
        )
        return LoadItem(rel, recipe_id, "added", needs_version_detail)

    if canonical == state.markdown:
        store._record_unchanged_source(recipe_id, abs_path, file_hash)
        return LoadItem(rel, recipe_id, "unchanged", "")

    if state.source_path == abs_path and state.source_hash == file_hash:
        return LoadItem(rel, recipe_id, "unchanged", "")

    different_file = state.source_path is not None and state.source_path != abs_path
    if state.edited_in_app or different_file:
        if state.edited_in_app and different_file:
            reason = (
                f"edited in the app since the last load and last loaded from "
                f"{state.source_path}"
            )
        elif state.edited_in_app:
            reason = "edited in the app since the last load"
        else:
            reason = f"last loaded from {state.source_path}"

        if not overwrite:
            return LoadItem(
                rel,
                recipe_id,
                "conflict",
                f"{reason}; pass --overwrite to replace with this file",
            )
        store._upsert_from_file(recipe, canonical, abs_path, file_hash)
        _record_same_name(
            title_index, recipe_id, same_name_key, is_variant=is_variant
        )
        detail = (
            f"{reason}; {needs_version_detail}" if needs_version_detail else reason
        )
        return LoadItem(rel, recipe_id, "overwritten", detail)

    store._upsert_from_file(recipe, canonical, abs_path, file_hash)
    _record_same_name(
        title_index, recipe_id, same_name_key, is_variant=is_variant
    )
    return LoadItem(rel, recipe_id, "updated", needs_version_detail)


def load_folder(
    store: Store, folder: Path | str, *, overwrite: bool = False
) -> LoadReport:
    """Recursively load canonical Markdown recipe files from folder into store."""
    root = Path(folder)
    if not root.is_dir():
        raise FileNotFoundError(f"folder not found: {root}")

    files = _collect_markdown_files(root)
    items: list[LoadItem] = []
    seen_ids: dict[str, Path] = {}
    same_name_index = _build_same_name_index(store)

    for path in files:
        rel = path.relative_to(root)
        try:
            item = _load_one_file(
                store,
                path,
                rel,
                seen_ids,
                overwrite=overwrite,
                title_index=same_name_index,
            )
        except Exception as exc:
            item = LoadItem(
                rel,
                None,
                "invalid",
                f"{type(exc).__name__}: {exc}",
            )
        items.append(item)

    return LoadReport(items=items)
