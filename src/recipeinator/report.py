"""Import run outcomes and Markdown report rendering."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

Kind = Literal["converted", "skipped", "failed", "awaiting_ai"]
REPORT_FILENAME = "import-report.md"


@dataclass
class Outcome:
    source: Path
    kind: Kind
    recipe_id: str | None
    flags: list[str] = field(default_factory=list)
    detail: str = ""


@dataclass
class Report:
    outcomes: list[Outcome]
    duplicates: list[list[Path]]
    duplicate_ids: list[list[str]] = field(default_factory=list)


def _format_outcome_line(outcome: Outcome) -> str:
    parts = [f"- {outcome.source.as_posix()}"]
    if outcome.recipe_id:
        parts.append(f" -> {outcome.recipe_id}")
    if outcome.flags:
        parts.append(f" ({', '.join(outcome.flags)})")
    if outcome.detail:
        parts.append(f": {outcome.detail}")
    return "".join(parts)


def _format_converted_lines(converted: list[Outcome]) -> list[str]:
    lines: list[str] = []
    idx = 0
    total = len(converted)
    while idx < total:
        source = converted[idx].source
        end = idx + 1
        while end < total and converted[end].source == source:
            end += 1
        group = converted[idx:end]
        if len(group) == 1:
            lines.append(_format_outcome_line(group[0]))
        else:
            rendered_items: list[str] = []
            for outcome in group:
                item = outcome.recipe_id or ""
                if outcome.flags:
                    item = f"{item} ({', '.join(outcome.flags)})"
                rendered_items.append(item)
            lines.append(f"- {source.as_posix()} -> {', '.join(rendered_items)}")
        idx = end
    return lines


def _format_section_body(lines: list[str]) -> str:
    return "\n".join(lines) if lines else "_None._"


def render_report(report: Report) -> str:
    """Render an import Report to its exact Markdown representation."""
    converted = [o for o in report.outcomes if o.kind == "converted"]
    awaiting_ai = [o for o in report.outcomes if o.kind == "awaiting_ai"]
    skipped = [o for o in report.outcomes if o.kind == "skipped"]
    failed = [o for o in report.outcomes if o.kind == "failed"]

    duplicate_lines: list[str] = []
    if len(report.duplicate_ids) == len(report.duplicates):
        for group_ids in report.duplicate_ids:
            duplicate_lines.append(f"- {', '.join(group_ids)}")
    else:
        id_by_source: dict[Path, str] = {}
        for outcome in converted:
            if outcome.recipe_id and outcome.source not in id_by_source:
                id_by_source[outcome.source] = outcome.recipe_id
        for outcome in report.outcomes:
            if outcome.recipe_id and outcome.source not in id_by_source:
                id_by_source[outcome.source] = outcome.recipe_id
        for group in report.duplicates:
            member_ids = [id_by_source.get(path, path.as_posix()) for path in group]
            duplicate_lines.append(f"- {', '.join(member_ids)}")

    file_count = len({o.source for o in report.outcomes})
    summary_lines = [
        f"- Files: {file_count}",
        f"- Converted: {len(converted)}",
        f"- Awaiting AI: {len(awaiting_ai)}",
        f"- Skipped (menu plans): {len(skipped)}",
        f"- Duplicate groups: {len(report.duplicates)}",
        f"- Failed: {len(failed)}",
    ]

    blocks = [
        "# Import report",
        "\n".join(summary_lines),
        f"## Converted ({len(converted)})",
        _format_section_body(_format_converted_lines(converted)),
        f"## Awaiting AI ({len(awaiting_ai)})",
        _format_section_body([_format_outcome_line(o) for o in awaiting_ai]),
        f"## Skipped: menu plans ({len(skipped)})",
        _format_section_body([_format_outcome_line(o) for o in skipped]),
        f"## Duplicates ({len(report.duplicates)})",
        _format_section_body(duplicate_lines),
        f"## Failed ({len(failed)})",
        _format_section_body([_format_outcome_line(o) for o in failed]),
    ]

    return "\n\n".join(blocks) + "\n"
