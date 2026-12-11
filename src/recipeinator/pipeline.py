"""End-to-end import pipeline tying conversion, parsing, AI, validation, and reporting."""

from __future__ import annotations

import dataclasses
import datetime
import re
from pathlib import Path

from recipeinator.ai_structure import ai_structure
from recipeinator.conversion import capture_type, conversion_note
from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import slug_id
from recipeinator.parse.raw import parse_raw, split_cards
from recipeinator.plugins.base import AiSupplier, NeedsManualStep
from recipeinator.plugins.registry import Registry
from recipeinator.report import REPORT_FILENAME, Outcome, Report, render_report
from recipeinator.skip import find_duplicates, is_menu_plan
from recipeinator.validate import validate_markdown

_TITLE_CANDIDATE_EDGE_RE = re.compile(r"^[\s#*_]+|[\s#*_]+$")


def _clean_detail(detail: str) -> str:
    return " ".join(detail.split())


def _format_err(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


def _title_candidate(text: str) -> str:
    for line in text.splitlines():
        candidate = _TITLE_CANDIDATE_EDGE_RE.sub("", line)
        if candidate:
            return candidate
    return ""


def _process_chunk(
    path: Path,
    chunk: str,
    ai: AiSupplier | None,
    taken_ids: set[str],
    today: str,
    *,
    category: str | None = None,
) -> tuple[Outcome, str | None]:
    # 4. Parse
    parsed = parse_raw(chunk, path.name)
    if parsed.several_recipes:
        return Outcome(path, "failed", None, [], "several recipes in one file"), None
    flags: list[str] = []
    if not parsed.missing:
        recipe = parsed.recipe
    else:
        # 5. AI fallback
        if ai is None:
            detail = _clean_detail(f"missing: {', '.join(parsed.missing)}")
            return Outcome(path, "awaiting_ai", None, [], detail), None

        try:
            ai_result = ai_structure(chunk, path.name, ai)
        except NeedsManualStep as exc:
            detail = _clean_detail(f"needs manual step: {exc.prompt_path}")
            return Outcome(path, "awaiting_ai", None, [], detail), None
        except Exception as exc:
            detail = _clean_detail(f"ai supplier error: {_format_err(exc)}")
            return Outcome(path, "failed", None, [], detail), None

        if ai_result.recipe is None:
            return (
                Outcome(path, "failed", None, list(ai_result.flags), "ai output rejected"),
                None,
            )

        recipe = ai_result.recipe
        flags = ["ai_structured", *ai_result.flags]

    if recipe is None:
        return (
            Outcome(path, "failed", None, flags, "unexpected error: ValueError: parser returned no recipe"),
            None,
        )

    # 6. ID, folder category, and marker
    recipe_id = slug_id(recipe.title, taken_ids)
    info = dict(recipe.info)
    if category is not None:
        clean_category = " ".join(category.split())
        if clean_category and not info.get("Category", "").strip():
            info["Category"] = clean_category
    info["Recipe ID"] = recipe_id
    info["Captured"] = today
    info["Import review"] = "Needs review"
    method = (
        "Converted and structured by an AI"
        if "ai_structured" in flags
        else "Converted by the rule-based converter"
    )
    info.setdefault("Capture type", capture_type(path.name))
    info["Conversion"] = conversion_note(method, path.name, today, flags)
    marked_recipe = dataclasses.replace(recipe, recipe_id=recipe_id, info=info)

    # 7. Render and validate
    try:
        markdown = render_markdown(marked_recipe)
    except ValueError as exc:
        detail = _clean_detail(f"render error: {exc}")
        return Outcome(path, "failed", None, flags, detail), None

    problems = validate_markdown(markdown)
    if problems:
        codes = list(dict.fromkeys(problem.code for problem in problems))
        detail = _clean_detail(f"invalid: {', '.join(codes)}")
        return Outcome(path, "failed", None, flags, detail), None

    # 8. Success
    taken_ids.add(recipe_id)
    return Outcome(path, "converted", recipe_id, flags, ""), markdown


def _process_file_all_inner(
    path: Path,
    registry: Registry,
    ai: AiSupplier | None,
    taken_ids: set[str],
    today: str,
    *,
    category: str | None = None,
    reject_multi: bool = False,
) -> list[tuple[Outcome, str | None]]:
    # 1. Empty file
    if path.stat().st_size == 0:
        return [(Outcome(path, "failed", None, [], "empty file"), None)]

    # 2. Converter
    ext = path.suffix.lower()
    converters = registry.converters_for(ext) if ext else []
    if not converters:
        return [
            (
                Outcome(path, "failed", None, [], _clean_detail(f"no converter for '{ext}'")),
                None,
            )
        ]

    text: str | None = None
    failures: list[str] = []
    for converter in converters:
        try:
            result = converter.convert(path)
        except Exception as exc:
            failures.append(f"{converter.name}: {_format_err(exc)}")
            continue
        if not isinstance(result, str) or not result.strip():
            failures.append(f"{converter.name}: returned no text")
            continue
        text = result
        break

    if text is None:
        detail = _clean_detail(f"conversion failed: {'; '.join(failures)}")
        return [(Outcome(path, "failed", None, [], detail), None)]

    # 3. Menu plan
    candidate = _title_candidate(text)
    if is_menu_plan(candidate, text) or is_menu_plan(path.stem, text):
        return [(Outcome(path, "skipped", None, [], "menu plan"), None)]

    chunks = split_cards(text)
    if reject_multi and len(chunks) > 1:
        return [(Outcome(path, "failed", None, [], "several recipes in one file"), None)]

    total = len(chunks)
    results: list[tuple[Outcome, str | None]] = []
    for idx, chunk in enumerate(chunks, start=1):
        try:
            outcome, markdown = _process_chunk(
                path, chunk, ai, taken_ids, today, category=category
            )
        except Exception as exc:
            detail = _clean_detail(f"unexpected error: {_format_err(exc)}")
            outcome, markdown = Outcome(path, "failed", None, [], detail), None

        if total > 1 and outcome.kind != "converted":
            prefixed = _clean_detail(f"card {idx} of {total}: {outcome.detail}")
            outcome = dataclasses.replace(outcome, detail=prefixed)
        results.append((outcome, markdown))

    return results


def process_file_all(
    path: Path,
    registry: Registry,
    ai: AiSupplier | None,
    taken_ids: set[str],
    today: str,
    *,
    category: str | None = None,
) -> list[tuple[Outcome, str | None]]:
    """Process an input file into one or more recipe outcomes (splitting multi-card files).

    Never raises for a bad file; writes nothing to disk.
    """
    try:
        return _process_file_all_inner(
            path, registry, ai, taken_ids, today, category=category, reject_multi=False
        )
    except Exception as exc:
        detail = _clean_detail(f"unexpected error: {_format_err(exc)}")
        return [(Outcome(path, "failed", None, [], detail), None)]


def process_file(
    path: Path,
    registry: Registry,
    ai: AiSupplier | None,
    taken_ids: set[str],
    today: str,
    category: str | None = None,
) -> tuple[Outcome, str | None]:
    """Process a single input file through conversion, parsing, AI fallback, and validation.

    Never raises for a bad file; writes nothing to disk.
    """
    taken_copy = set(taken_ids)
    try:
        results = _process_file_all_inner(
            path, registry, ai, taken_copy, today, category=category, reject_multi=True
        )
    except Exception as exc:
        detail = _clean_detail(f"unexpected error: {_format_err(exc)}")
        return Outcome(path, "failed", None, [], detail), None

    if len(results) != 1:
        return Outcome(path, "failed", None, [], "several recipes in one file"), None

    taken_ids.update(taken_copy)
    return results[0]


def _is_ignored_rel(rel: Path) -> bool:
    return any(part.startswith(".") or part.startswith("~$") for part in rel.parts)


def _collect_input_files(input_dir: Path, output_dir: Path) -> list[Path]:
    resolved_input = input_dir.resolve()
    resolved_output = output_dir.resolve()
    output_inside_input = (
        resolved_output != resolved_input
        and resolved_output.is_relative_to(resolved_input)
    )

    files: list[Path] = []
    stack: list[Path] = [input_dir]
    while stack:
        current = stack.pop()
        for entry in current.iterdir():
            rel = entry.relative_to(input_dir)
            if _is_ignored_rel(rel):
                continue
            if output_inside_input and entry.resolve().is_relative_to(resolved_output):
                continue
            if entry.is_dir():
                if not entry.is_symlink():
                    stack.append(entry)
            elif entry.is_file():
                files.append(entry)

    files.sort(
        key=lambda p: (
            [part.casefold() for part in p.relative_to(input_dir).parts],
            p.relative_to(input_dir).as_posix(),
        )
    )
    return files


def run_import(
    input_dir: Path,
    output_dir: Path,
    registry: Registry,
    ai: AiSupplier | None,
    today: str | None = None,
) -> Report:
    """Import all recipe files from input_dir into output_dir and write import-report.md."""
    input_dir = Path(input_dir)
    output_dir = Path(output_dir)

    # 1. Validate input_dir
    if not input_dir.is_dir():
        raise FileNotFoundError(f"Input directory does not exist: {input_dir}")

    # 2. Never overwrite an earlier import
    report_path = output_dir / REPORT_FILENAME
    recipes_dir = output_dir / "recipes"
    if report_path.exists() or (
        recipes_dir.is_dir() and any(recipes_dir.iterdir())
    ):
        raise FileExistsError(
            f"Output directory '{output_dir}' already contains an import; "
            "please choose an empty folder."
        )

    # 3. Resolve capture date
    capture_date = today if today is not None else datetime.date.today().isoformat()

    # 4. Collect input files before writing anything
    input_files = _collect_input_files(input_dir, output_dir)

    # 5. Create recipes output directory
    recipes_dir.mkdir(parents=True, exist_ok=True)

    # 6. Process each file and write converted Markdown
    taken_ids: set[str] = set()
    outcomes: list[Outcome] = []
    converted_entries: list[tuple[Outcome, str]] = []

    for path in input_files:
        rel_source = path.relative_to(input_dir)
        category = rel_source.parts[0] if len(rel_source.parts) > 1 else None
        results = process_file_all(
            path, registry, ai, taken_ids, capture_date, category=category
        )
        total_cards = len(results)

        for card_idx, (outcome, markdown) in enumerate(results, start=1):
            outcome = dataclasses.replace(outcome, source=rel_source)

            if markdown is not None and outcome.recipe_id is not None:
                rel_target = f"recipes/{outcome.recipe_id}.md"
                target = recipes_dir / f"{outcome.recipe_id}.md"
                try:
                    with target.open("x", encoding="utf-8", newline="\n") as fh:
                        fh.write(markdown)
                except OSError as exc:
                    if exc.filename is not None:
                        err_msg = f'{exc.strerror or "could not write file"} ({rel_target})'
                    else:
                        err_msg = str(exc).replace(str(target), rel_target)
                    detail = _clean_detail(
                        f"write error: {type(exc).__name__}: {err_msg}"
                    )
                    if total_cards > 1:
                        detail = _clean_detail(
                            f"card {card_idx} of {total_cards}: {detail}"
                        )
                    outcome = dataclasses.replace(
                        outcome,
                        kind="failed",
                        recipe_id=None,
                        detail=detail,
                    )
                else:
                    converted_entries.append((outcome, markdown))

            outcomes.append(outcome)

    # 7. Detect duplicates among converted outcomes (dropping same-file variants)
    titles = [parse_markdown(md).title for _, md in converted_entries]
    dup_groups = find_duplicates(titles)
    duplicates: list[list[Path]] = []
    duplicate_ids: list[list[str]] = []
    for group in dup_groups:
        distinct_sources = {converted_entries[idx][0].source for idx in group}
        if len(distinct_sources) <= 1:
            continue
        group_paths: list[Path] = []
        group_ids: list[str] = []
        for idx in group:
            member_outcome, _ = converted_entries[idx]
            if "duplicate" not in member_outcome.flags:
                member_outcome.flags.append("duplicate")
            group_paths.append(member_outcome.source)
            group_ids.append(member_outcome.recipe_id or member_outcome.source.as_posix())
        duplicates.append(group_paths)
        duplicate_ids.append(group_ids)

    # 8. Write import report and return
    report = Report(
        outcomes=outcomes, duplicates=duplicates, duplicate_ids=duplicate_ids
    )
    with report_path.open("x", encoding="utf-8", newline="\n") as fh:
        fh.write(render_report(report))
    return report
