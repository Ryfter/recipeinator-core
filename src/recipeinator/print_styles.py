"""Registry and helpers for printable recipe styles."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
from typing import Any

__all__ = [
    "DEFAULT_STYLE",
    "DEFAULT_PAPER",
    "PAPER_SIZES",
    "SETTING_KEY",
    "PAPER_SETTING_KEY",
    "PrintStyle",
    "PRINT_STYLES",
    "STYLES_BY_NAME",
    "PRINT_SIZE_OPTIONS",
    "VALID_PRINT_SIZES",
    "resolve_style",
    "load_default_style",
    "save_default_style",
    "load_default_paper",
    "save_default_paper",
    "load_print_styles_css",
    "build_bom_sections",
    "build_procedure_sections",
    "extract_critical_parameters",
]

DEFAULT_STYLE = "plain"
DEFAULT_PAPER = "letter"
SETTING_KEY = "default_print_style"
PAPER_SETTING_KEY = "default_print_paper"

PAPER_SIZES: tuple[tuple[str, str], ...] = (
    ("letter", "US Letter (8.5 × 11 in)"),
    ("a4", "A4 (210 × 297 mm)"),
)
_VALID_PAPERS: frozenset[str] = frozenset(k for k, _ in PAPER_SIZES)

PRINT_SIZE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("card", "4×6 card"),
    ("card58", "5×8 card"),
    ("half", "Half page"),
    ("full", "US Letter"),
    ("a4", "A4"),
)
VALID_PRINT_SIZES: frozenset[str] = frozenset(k for k, _ in PRINT_SIZE_OPTIONS)


@dataclass(frozen=True)
class PrintStyle:
    """Metadata for one printable recipe style."""

    name: str
    label: str
    description: str
    paper_default: str = "full"
    template: str = "print.html"


PRINT_STYLES: tuple[PrintStyle, ...] = (
    PrintStyle(
        name="plain",
        label="Plain",
        description="Clean serif layout for everyday printing.",
        paper_default="full",
        template="print.html",
    ),
    PrintStyle(
        name="cute",
        label="Cute",
        description="Warm decorative card with dashed rules.",
        paper_default="full",
        template="print.html",
    ),
    PrintStyle(
        name="engineer",
        label="Engineer",
        description="Technical spec sheet with BOM table, step IDs, and critical parameters.",
        paper_default="full",
        template="print_styles/engineer.html",
    ),
    PrintStyle(
        name="index-card",
        label="Index card",
        description="4x6 or 5x8 card with front/back layout and wide ingredient column.",
        paper_default="card",
        template="print_styles/index-card.html",
    ),
    PrintStyle(
        name="cookbook",
        label="Cookbook page",
        description="Classic serif page with drop cap, story headnote, and two columns.",
        paper_default="full",
        template="print_styles/cookbook.html",
    ),
    PrintStyle(
        name="large-print",
        label="Large print",
        description="18pt high-contrast single column with generous spacing.",
        paper_default="full",
        template="print_styles/large-print.html",
    ),
    PrintStyle(
        name="minimal",
        label="Minimal",
        description="Compact text-only single-page layout.",
        paper_default="full",
        template="print_styles/minimal.html",
    ),
    PrintStyle(
        name="shopping-slip",
        label="Shopping slip",
        description="Scaled ingredient checklist with checkboxes for the store.",
        paper_default="half",
        template="print_styles/shopping-slip.html",
    ),
    PrintStyle(
        name="wall-poster",
        label="Wall poster",
        description="Oversized title and bold steps made to read across the kitchen.",
        paper_default="full",
        template="print_styles/wall-poster.html",
    ),
)

STYLES_BY_NAME: dict[str, PrintStyle] = {s.name: s for s in PRINT_STYLES}


def _normalize_style_name(name: str | None) -> str:
    return (name or "").strip().lower().replace("_", "-").replace(" ", "-")


def resolve_style(
    name: str | None,
    *,
    default: str = DEFAULT_STYLE,
) -> PrintStyle:
    """Resolve a style name to a registered PrintStyle, falling back to default."""
    cleaned = _normalize_style_name(name)
    if cleaned in STYLES_BY_NAME:
        return STYLES_BY_NAME[cleaned]
    fallback = _normalize_style_name(default)
    if fallback in STYLES_BY_NAME:
        return STYLES_BY_NAME[fallback]
    return STYLES_BY_NAME[DEFAULT_STYLE]


def load_default_style(store: Any) -> str:
    """Load the owner's saved default print style name from the store."""
    try:
        raw = store.get_setting(SETTING_KEY)
    except Exception:
        raw = None
    return resolve_style(raw, default=DEFAULT_STYLE).name


def save_default_style(store: Any, style: str | None) -> str:
    """Persist the owner's default print style and return the saved slug."""
    resolved = resolve_style(style, default=DEFAULT_STYLE).name
    store.set_setting(SETTING_KEY, resolved)
    return resolved


def load_default_paper(store: Any) -> str:
    """Load the owner's default paper size ('letter' or 'a4')."""
    try:
        raw = store.get_setting(PAPER_SETTING_KEY)
    except Exception:
        raw = None
    cleaned = (raw or "").strip().lower()
    return cleaned if cleaned in _VALID_PAPERS else DEFAULT_PAPER


def save_default_paper(store: Any, paper: str | None) -> str:
    """Persist the owner's default paper size ('letter' or 'a4')."""
    cleaned = (paper or "").strip().lower()
    chosen = cleaned if cleaned in _VALID_PAPERS else DEFAULT_PAPER
    store.set_setting(PAPER_SETTING_KEY, chosen)
    return chosen


def default_size_for_style(style: PrintStyle, default_paper: str = DEFAULT_PAPER) -> str:
    """Choose the default size key for a style when ?size= is not specified."""
    if style.paper_default != "full":
        return style.paper_default
    if default_paper == "a4":
        return "a4"
    return "full"


@lru_cache(maxsize=1)
def load_print_styles_css() -> str:
    """Load shared print_styles.css so print pages remain 100% standalone."""
    css_path = Path(__file__).resolve().parent / "web" / "static" / "print_styles.css"
    return css_path.read_text(encoding="utf-8")


def build_bom_sections(
    ingredient_sections: Sequence[tuple[str | None, Sequence[Any]]],
) -> list[dict[str, Any]]:
    """Number ingredients sequentially across groups for the Engineer BOM table."""
    sections: list[dict[str, Any]] = []
    item_no = 1
    for group_idx, (label, items) in enumerate(ingredient_sections, start=1):
        rows: list[dict[str, Any]] = []
        for ing in items:
            rows.append(
                {
                    "item_no": f"{item_no:02d}",
                    "item_index": item_no,
                    "description": getattr(ing, "name", "") or "",
                    "qty": getattr(ing, "amount", "") or "",
                    "unit": getattr(ing, "unit", "") or "",
                    "notes": getattr(ing, "preparation", "") or "",
                    "scale_status": getattr(ing, "scale_status", "original"),
                    "approximate": bool(getattr(ing, "approximate", False)),
                }
            )
            item_no += 1
        sections.append(
            {
                "group_code": f"G{group_idx:02d}",
                "label": label,
                "rows": rows,
            }
        )
    return sections


def build_procedure_sections(
    instruction_sections: Sequence[tuple[str | None, Sequence[str]]],
) -> list[dict[str, Any]]:
    """Assign hierarchical step IDs (1.1, 1.2, 2.1, ...) for the Engineer PROCEDURE."""
    sections: list[dict[str, Any]] = []
    for sec_idx, (label, steps) in enumerate(instruction_sections, start=1):
        numbered: list[dict[str, str]] = []
        for step_idx, text in enumerate(steps, start=1):
            numbered.append(
                {
                    "step_id": f"{sec_idx}.{step_idx}",
                    "text": text,
                }
            )
        sections.append(
            {
                "section_no": str(sec_idx),
                "label": label,
                "steps": numbered,
            }
        )
    return sections


# Simple regexes for temperatures and durations found in recipe steps.
_TEMP_RE = re.compile(
    r"\b\d{2,3}(?:\s*(?:[-–]|to)\s*\d{2,3})?\s*(?:°\s*[FCfc]|degrees?\s*[FCfc])\b"
    r"|\b\d{2,3}(?:\s*(?:[-–]|to)\s*\d{2,3})?\s*°(?=\s|$|[.,;)])"
    r"|\bgas\s+mark\s+\d+\b",
    re.IGNORECASE,
)

_TIME_RE = re.compile(
    r"\b\d+(?:\.\d+|/\d+)?(?:\s*(?:[-–]|to)\s*\d+(?:\.\d+|/\d+)?)?\s*"
    r"(?:hours?|hrs?|minutes?|mins?|seconds?|secs?)\b",
    re.IGNORECASE,
)


def extract_critical_parameters(
    procedure_sections: Sequence[dict[str, Any]],
) -> list[dict[str, str]]:
    """Extract temperatures and times from numbered procedure sections."""
    params: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for section in procedure_sections:
        for step in section.get("steps", ()):
            step_id = str(step.get("step_id", ""))
            text = str(step.get("text", ""))
            for match in _TEMP_RE.finditer(text):
                value = re.sub(r"\s+", " ", match.group(0)).strip()
                key = ("Temperature", value.casefold())
                if key not in seen:
                    seen.add(key)
                    params.append(
                        {
                            "kind": "Temperature",
                            "value": value,
                            "step_ref": f"Step {step_id}" if step_id else "",
                        }
                    )
            for match in _TIME_RE.finditer(text):
                value = re.sub(r"\s+", " ", match.group(0)).strip()
                key = ("Time", value.casefold())
                if key not in seen:
                    seen.add(key)
                    params.append(
                        {
                            "kind": "Time",
                            "value": value,
                            "step_ref": f"Step {step_id}" if step_id else "",
                        }
                    )
    return params
