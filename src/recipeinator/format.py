"""Known-good Markdown renderer and line-based parser for recipes."""

from __future__ import annotations

import re

from recipeinator.model import INFO_FIELDS, VERSION_MAX_CHARS, Ingredient, Recipe, normalize_source_type

_KNOWN_SECTIONS: frozenset[str] = frozenset(
    {"Recipe Info", "Story", "Picture", "Ingredient List", "Instructions", "Notes"}
)
_REQUIRED_SECTIONS: tuple[str, ...] = ("Recipe Info", "Ingredient List", "Instructions")

_SEP_CELL_RE = re.compile(r"^:?-{1,}:?$")
_PICTURE_RE = re.compile(r"^!\[lead image\]\((.+)\)$")
_EXTRA_PICTURE_RE = re.compile(r"^!\[picture\]\((.+)\)$")
_INSTRUCTION_RE = re.compile(r"^\d+\.\s+(.+)$")
_SOURCE_NOTE_RE = re.compile(r"^\\?>\s*\*\*Source note:\*\*(.*)$")
_BLOCKQUOTE_CONT_RE = re.compile(r"^\\?> ?(.*)$")


def _escape_cell(value: str) -> str:
    return value.replace("|", r"\|")


def _format_cell(value: str | None) -> str:
    if value is None or not value.strip():
        return ""
    return _escape_cell(value.strip())


def _split_table_row(line: str, line_no: int) -> list[str]:
    stripped = line.strip()
    if not stripped.startswith("|"):
        raise ValueError(f"line {line_no}: expected table row starting with '|'")

    cells: list[str] = []
    buf: list[str] = []
    i = 1
    n = len(stripped)
    closed = False
    while i < n:
        ch = stripped[i]
        if ch == "\\" and i + 1 < n and stripped[i + 1] == "|":
            buf.append("|")
            i += 2
        elif ch == "|":
            cells.append("".join(buf).strip())
            buf = []
            i += 1
            if i == n:
                closed = True
        else:
            buf.append(ch)
            i += 1

    if not closed:
        raise ValueError(f"line {line_no}: malformed table row (missing closing '|')")
    return cells


def _strip_blank_edges(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    start = 0
    end = len(lines)
    while start < end and lines[start][1].strip() == "":
        start += 1
    while end > start and lines[end - 1][1].strip() == "":
        end -= 1
    return lines[start:end]


def _contains_newline(value: str) -> bool:
    return bool(value) and value.splitlines() != [value]


def _validate_free_text(text: str, field_name: str) -> None:
    lines = text.splitlines()
    for line in lines:
        if line.startswith("#"):
            raise ValueError(
                f"{field_name} must not contain a line starting with '#'"
            )
    while lines and lines[-1].strip() == "":
        lines.pop()
    if not lines:
        return
    para_start = len(lines) - 1
    while para_start > 0 and lines[para_start - 1].strip() != "":
        para_start -= 1
    if _SOURCE_NOTE_RE.match(lines[para_start]):
        raise ValueError(
            f"{field_name} last paragraph must not start with '> **Source note:**'"
        )


def _validate_groups(
    groups: dict[int, str], count: int, kind: str
) -> list[tuple[int, str]]:
    validated: list[tuple[int, str]] = []
    for key, label in groups.items():
        if isinstance(key, bool) or not isinstance(key, int):
            raise ValueError(f"{kind} group key {key!r} must be an int")
        if key < 0 or key >= count:
            raise ValueError(
                f"{kind} group key {key} out of range for {count} {kind}s"
            )
        if _contains_newline(label):
            raise ValueError(
                f"{kind} group label for index {key} must not contain a newline"
            )
        stripped = label.strip()
        if not stripped:
            raise ValueError(
                f"{kind} group label for index {key} must not be empty"
            )
        if stripped.startswith("#"):
            raise ValueError(
                f"{kind} group label for index {key} must not start with '#'"
            )
        validated.append((key, stripped))
    validated.sort(key=lambda pair: pair[0])
    return validated


def _format_ingredient_table(
    ingredients: list[Ingredient], start_idx: int
) -> str:
    ing_lines = [
        "| Amount | Unit | Ingredient | Preparation |",
        "|---:|---|---|---|",
    ]
    for offset, ing in enumerate(ingredients):
        idx = start_idx + offset
        for field_name, val in (
            ("amount", ing.amount),
            ("unit", ing.unit),
            ("name", ing.name),
            ("preparation", ing.preparation),
        ):
            if val is not None and _contains_newline(val):
                raise ValueError(
                    f"ingredient {idx} {field_name} must not contain a newline"
                )
        if not ing.name.strip():
            raise ValueError(f"ingredient {idx} name must not be empty")
        ing_lines.append(
            f"| {_format_cell(ing.amount)} | {_format_cell(ing.unit)} "
            f"| {_format_cell(ing.name)} | {_format_cell(ing.preparation)} |"
        )
    return "\n".join(ing_lines)


def _format_instruction_list(steps: list[str], start_idx: int) -> str:
    step_lines: list[str] = []
    for num, step in enumerate(steps, start=1):
        idx = start_idx + num - 1
        if _contains_newline(step):
            raise ValueError(f"instruction {idx} must not contain a newline")
        stripped = step.strip()
        if not stripped:
            raise ValueError(f"instruction {idx} must not be empty")
        step_lines.append(f"{num}. {stripped}")
    return "\n".join(step_lines)


def render_markdown(recipe: Recipe) -> str:
    """Render a Recipe to the canonical known-good Markdown format."""
    if _contains_newline(recipe.title):
        raise ValueError("title must not contain a newline")
    title = recipe.title.strip()
    if not title:
        raise ValueError("title must not be empty")

    if _contains_newline(recipe.recipe_id):
        raise ValueError("recipe_id must not contain a newline")
    recipe_id = recipe.recipe_id.strip()
    if not recipe_id:
        raise ValueError("recipe_id must not be empty")

    version_raw = recipe.info.get("Version")
    if version_raw is not None and len(version_raw.strip()) > VERSION_MAX_CHARS:
        raise ValueError(
            f"Recipe Info 'Version' exceeds maximum length of {VERSION_MAX_CHARS} characters"
        )

    blocks: list[str] = [f"# {title}"]

    # ## Recipe Info
    info_rows: list[tuple[str, str]] = [("Recipe ID", recipe_id)]

    known_set = set(INFO_FIELDS)
    for field_name in INFO_FIELDS:
        if field_name == "Recipe ID":
            continue
        raw_val = recipe.info.get(field_name)
        if raw_val is None:
            continue
        if _contains_newline(raw_val):
            raise ValueError(f"Recipe Info {field_name!r} must not contain a newline")
        if raw_val.strip():
            info_rows.append((field_name, raw_val.strip()))

    for key, raw_val in recipe.info.items():
        if key in known_set:
            continue
        if raw_val is None:
            continue
        if _contains_newline(key):
            raise ValueError(f"Recipe Info key {key!r} must not contain a newline")
        if _contains_newline(raw_val):
            raise ValueError(f"Recipe Info {key!r} must not contain a newline")
        if key.strip() == "Private":
            private_clean = raw_val.strip()
            if private_clean.casefold() == "yes":
                info_rows.append(("Private", "Yes"))
            elif private_clean.casefold() in ("", "no", "n", "false", "0", "off"):
                continue
            else:
                raise ValueError("Recipe Info 'Private' must be 'Yes' when present")
            continue
        if raw_val.strip():
            stripped_key = key.strip()
            if not stripped_key:
                raise ValueError("Recipe Info key must not be empty")
            info_rows.append((stripped_key, raw_val.strip()))

    info_lines = ["| Field | Value |", "|---|---|"]
    for key, val in info_rows:
        info_lines.append(f"| {_escape_cell(key)} | {_escape_cell(val)} |")
    blocks.append("## Recipe Info")
    blocks.append("\n".join(info_lines))

    # Optional ## Story
    if recipe.story is not None and recipe.story.strip():
        _validate_free_text(recipe.story, "story")
        blocks.append("## Story")
        blocks.append(recipe.story.strip("\n"))

    # Optional ## Picture
    lead_pic: str | None = None
    if recipe.picture is not None:
        if _contains_newline(recipe.picture):
            raise ValueError("picture must not contain a newline")
        stripped_lead = recipe.picture.strip()
        if stripped_lead:
            lead_pic = stripped_lead

    extra_pics: list[str] = []
    if recipe.extra_pictures:
        if lead_pic is None:
            raise ValueError("extra_pictures cannot be set without a lead picture")
        for idx, raw_extra in enumerate(recipe.extra_pictures):
            if _contains_newline(raw_extra):
                raise ValueError(f"extra picture {idx} must not contain a newline")
            stripped_extra = raw_extra.strip()
            if not stripped_extra:
                raise ValueError(f"extra picture {idx} must not be empty")
            extra_pics.append(stripped_extra)

    if lead_pic is not None:
        seen_pics: set[str] = {lead_pic}
        pic_lines = [f"![lead image]({lead_pic})"]
        for extra in extra_pics:
            if extra in seen_pics:
                raise ValueError(f"duplicate picture path {extra!r}")
            seen_pics.add(extra)
            pic_lines.append(f"![picture]({extra})")
        blocks.append("## Picture")
        blocks.append("\n".join(pic_lines))

    # ## Ingredient List
    ing_groups = _validate_groups(
        recipe.ingredient_groups, len(recipe.ingredients), "ingredient"
    )
    blocks.append("## Ingredient List")
    if not ing_groups:
        blocks.append(_format_ingredient_table(recipe.ingredients, 1))
    else:
        first_key = ing_groups[0][0]
        if first_key > 0:
            blocks.append(
                _format_ingredient_table(recipe.ingredients[:first_key], 1)
            )
        for pos, (start, label) in enumerate(ing_groups):
            end = (
                ing_groups[pos + 1][0]
                if pos + 1 < len(ing_groups)
                else len(recipe.ingredients)
            )
            blocks.append(f"### {label}")
            blocks.append(
                _format_ingredient_table(recipe.ingredients[start:end], start + 1)
            )

    # ## Instructions
    instr_groups = _validate_groups(
        recipe.instruction_groups, len(recipe.instructions), "instruction"
    )
    blocks.append("## Instructions")
    if not instr_groups:
        if recipe.instructions:
            blocks.append(_format_instruction_list(recipe.instructions, 1))
    else:
        first_key = instr_groups[0][0]
        if first_key > 0:
            blocks.append(
                _format_instruction_list(recipe.instructions[:first_key], 1)
            )
        for pos, (start, label) in enumerate(instr_groups):
            end = (
                instr_groups[pos + 1][0]
                if pos + 1 < len(instr_groups)
                else len(recipe.instructions)
            )
            blocks.append(f"### {label}")
            blocks.append(
                _format_instruction_list(recipe.instructions[start:end], start + 1)
            )

    # Optional ## Notes
    if recipe.notes is not None and recipe.notes.strip():
        _validate_free_text(recipe.notes, "notes")
        blocks.append("## Notes")
        blocks.append(recipe.notes.strip("\n"))

    # Optional final Source note blockquote
    if recipe.source_note is not None and recipe.source_note.strip():
        note_lines = recipe.source_note.strip().splitlines()
        bq_lines = [f"> **Source note:** {note_lines[0]}"]
        for cont in note_lines[1:]:
            bq_lines.append(f"> {cont}" if cont else ">")
        blocks.append("\n".join(bq_lines))

    return "\n\n".join(blocks) + "\n"


def _parse_recipe_info(
    body: list[tuple[int, str]], section_line: int
) -> tuple[dict[str, str], str]:
    trimmed = _strip_blank_edges(body)
    if not trimmed:
        raise ValueError(f"line {section_line}: expected Recipe Info table")

    header_no, header_line = trimmed[0]
    header_cells = _split_table_row(header_line, header_no)
    if [c.lower() for c in header_cells] != ["field", "value"]:
        raise ValueError(
            f"line {header_no}: expected '| Field | Value |' header in Recipe Info"
        )

    if len(trimmed) < 2:
        raise ValueError(
            f"line {header_no}: missing table separator row in Recipe Info"
        )

    sep_no, sep_line = trimmed[1]
    sep_cells = _split_table_row(sep_line, sep_no)
    if len(sep_cells) != 2 or not all(_SEP_CELL_RE.match(c) for c in sep_cells):
        raise ValueError(f"line {sep_no}: expected table separator row in Recipe Info")

    info: dict[str, str] = {}
    for row_no, row_line in trimmed[2:]:
        if row_line.strip() == "":
            raise ValueError(f"line {row_no}: unexpected blank line inside Recipe Info table")
        cells = _split_table_row(row_line, row_no)
        if len(cells) != 2:
            raise ValueError(
                f"line {row_no}: expected 2 columns in Recipe Info row, got {len(cells)}"
            )
        key, value = cells
        if not key:
            raise ValueError(f"line {row_no}: empty field name in Recipe Info")
        if key == "Source type":
            value = normalize_source_type(value)  # 'Recipe book' is read as 'Cookbook'
        info[key] = value

    return info, info.get("Recipe ID", "")


def _parse_ingredients(
    body: list[tuple[int, str]], section_line: int
) -> list[Ingredient]:
    trimmed = _strip_blank_edges(body)
    if not trimmed:
        raise ValueError(f"line {section_line}: expected Ingredient List table")

    header_no, header_line = trimmed[0]
    header_cells = _split_table_row(header_line, header_no)
    if [c.lower() for c in header_cells] != [
        "amount",
        "unit",
        "ingredient",
        "preparation",
    ]:
        raise ValueError(
            f"line {header_no}: expected '| Amount | Unit | Ingredient | Preparation |' "
            "header in Ingredient List"
        )

    if len(trimmed) < 2:
        raise ValueError(
            f"line {header_no}: missing table separator row in Ingredient List"
        )

    sep_no, sep_line = trimmed[1]
    sep_cells = _split_table_row(sep_line, sep_no)
    if len(sep_cells) != 4 or not all(_SEP_CELL_RE.match(c) for c in sep_cells):
        raise ValueError(
            f"line {sep_no}: expected 4-column table separator row in Ingredient List"
        )

    ingredients: list[Ingredient] = []
    for row_no, row_line in trimmed[2:]:
        if row_line.strip() == "":
            raise ValueError(
                f"line {row_no}: unexpected blank line inside Ingredient List table"
            )
        cells = _split_table_row(row_line, row_no)
        if len(cells) != 4:
            raise ValueError(
                f"line {row_no}: expected 4 columns in Ingredient List row, got {len(cells)}"
            )
        amount, unit, name, preparation = cells
        if not name:
            raise ValueError(f"line {row_no}: missing ingredient name in Ingredient List")
        ingredients.append(
            Ingredient(
                amount=amount or None,
                unit=unit or None,
                name=name,
                preparation=preparation or None,
            )
        )
    return ingredients


def _parse_instructions(body: list[tuple[int, str]]) -> list[str]:
    trimmed = _strip_blank_edges(body)
    steps: list[str] = []
    for ln_no, ln in trimmed:
        if ln.strip() == "":
            raise ValueError(f"line {ln_no}: unexpected blank line inside Instructions list")
        match = _INSTRUCTION_RE.match(ln)
        if not match or not match.group(1).strip():
            raise ValueError(
                f"line {ln_no}: expected numbered instruction ('1. ...')"
            )
        steps.append(match.group(1))
    return steps


def _is_group_heading(line: str) -> bool:
    return line.startswith("### ") or line.rstrip() == "###"


def _split_group_body(
    body: list[tuple[int, str]],
) -> tuple[list[tuple[int, str]], list[tuple[int, str, list[tuple[int, str]]]]]:
    lead: list[tuple[int, str]] = []
    groups: list[tuple[int, str, list[tuple[int, str]]]] = []
    for ln_no, ln in body:
        if _is_group_heading(ln):
            groups.append((ln_no, ln[3:].strip(), []))
        elif groups:
            groups[-1][2].append((ln_no, ln))
        else:
            lead.append((ln_no, ln))
    return lead, groups


def _parse_ingredient_section(
    body: list[tuple[int, str]], section_line: int
) -> tuple[list[Ingredient], dict[int, str]]:
    lead, groups = _split_group_body(body)
    if not groups:
        return _parse_ingredients(body, section_line), {}

    ingredients: list[Ingredient] = []
    group_map: dict[int, str] = {}
    if _strip_blank_edges(lead):
        ingredients.extend(_parse_ingredients(lead, section_line))

    for grp_line, label, grp_body in groups:
        if not label:
            raise ValueError(f"line {grp_line}: empty group label after '###'")
        if not _strip_blank_edges(grp_body):
            raise ValueError(
                f"line {grp_line}: group '### {label}' has no ingredients"
            )
        grp_items = _parse_ingredients(grp_body, grp_line)
        if not grp_items:
            raise ValueError(
                f"line {grp_line}: group '### {label}' has no ingredients"
            )
        group_map[len(ingredients)] = label
        ingredients.extend(grp_items)

    return ingredients, group_map


def _parse_instruction_section(
    body: list[tuple[int, str]],
) -> tuple[list[str], dict[int, str]]:
    lead, groups = _split_group_body(body)
    if not groups:
        return _parse_instructions(body), {}

    instructions: list[str] = []
    group_map: dict[int, str] = {}
    if _strip_blank_edges(lead):
        instructions.extend(_parse_instructions(lead))

    for grp_line, label, grp_body in groups:
        if not label:
            raise ValueError(f"line {grp_line}: empty group label after '###'")
        if not _strip_blank_edges(grp_body):
            raise ValueError(
                f"line {grp_line}: group '### {label}' has no instructions"
            )
        grp_steps = _parse_instructions(grp_body)
        if not grp_steps:
            raise ValueError(
                f"line {grp_line}: group '### {label}' has no instructions"
            )
        group_map[len(instructions)] = label
        instructions.extend(grp_steps)

    return instructions, group_map


def _parse_picture(
    body: list[tuple[int, str]], section_line: int
) -> tuple[str, list[str]]:
    trimmed = _strip_blank_edges(body)
    if not trimmed:
        raise ValueError(
            f"line {section_line}: empty Picture section; expected '![lead image](PATH)'"
        )
    ln_no, ln = trimmed[0]
    match = _PICTURE_RE.match(ln.strip())
    if not match or not match.group(1).strip():
        raise ValueError(
            f"line {ln_no}: expected '![lead image](PATH)' in Picture section"
        )
    lead = match.group(1).strip()
    seen: set[str] = {lead}
    extras: list[str] = []
    for extra_no, extra_ln in trimmed[1:]:
        stripped = extra_ln.strip()
        if not stripped:
            continue
        extra_match = _EXTRA_PICTURE_RE.match(stripped)
        if not extra_match or not extra_match.group(1).strip():
            raise ValueError(
                f"line {extra_no}: unexpected extra content in Picture section"
            )
        extra_path = extra_match.group(1).strip()
        if extra_path in seen:
            raise ValueError(
                f"line {extra_no}: duplicate picture path {extra_path!r} in Picture section"
            )
        seen.add(extra_path)
        extras.append(extra_path)
    return lead, extras


def _parse_free_text(body: list[tuple[int, str]]) -> str | None:
    trimmed = _strip_blank_edges(body)
    if not trimmed:
        return None
    return "\n".join(ln for _, ln in trimmed)


def parse_markdown(text: str) -> Recipe:
    """Parse known-good recipe Markdown into a Recipe.

    Raises ValueError with a 1-based 'line N' reference on unreadable structure.
    """
    raw_lines = text.splitlines()
    indexed: list[tuple[int, str]] = [(i + 1, ln) for i, ln in enumerate(raw_lines)]

    while indexed and indexed[-1][1].strip() == "":
        indexed.pop()

    if not indexed:
        raise ValueError("line 1: empty document; expected '# <title>' heading")

    last_line_no = indexed[-1][0]

    # Extract optional final Source note blockquote (standalone trailing block)
    source_note: str | None = None
    block_start = len(indexed) - 1
    while block_start > 0 and indexed[block_start - 1][1].strip() != "":
        block_start -= 1
    last_block = indexed[block_start:]
    sn_match = _SOURCE_NOTE_RE.match(last_block[0][1])
    if sn_match:
        note_parts = [sn_match.group(1).strip()]
        for cont_no, cont_line in last_block[1:]:
            cont_match = _BLOCKQUOTE_CONT_RE.match(cont_line)
            if not cont_match:
                raise ValueError(
                    f"line {cont_no}: expected '>' continuation in source note blockquote"
                )
            note_parts.append(cont_match.group(1))
        combined = "\n".join(note_parts).strip()
        if not combined:
            raise ValueError(f"line {last_block[0][0]}: empty source note")
        source_note = combined
        indexed = indexed[:block_start]
        while indexed and indexed[-1][1].strip() == "":
            indexed.pop()

    # Find title heading
    idx = 0
    while idx < len(indexed) and indexed[idx][1].strip() == "":
        idx += 1
    if idx >= len(indexed):
        raise ValueError("line 1: missing '# <title>' heading")

    title_no, title_line = indexed[idx]
    if not title_line.startswith("# ") or title_line.startswith("## "):
        raise ValueError(f"line {title_no}: expected '# <title>' heading")
    title = title_line[2:].strip()
    if not title:
        raise ValueError(f"line {title_no}: empty recipe title")
    idx += 1

    # Partition remaining lines into ## sections
    sections: dict[str, tuple[int, list[tuple[int, str]]]] = {}
    current_name: str | None = None
    current_line: int = 0
    current_body: list[tuple[int, str]] = []

    for ln_no, ln in indexed[idx:]:
        if ln.startswith("## ") and not ln.startswith("### "):
            if current_name is not None:
                sections[current_name] = (current_line, current_body)
            sec_name = ln[3:].strip()
            if sec_name not in _KNOWN_SECTIONS:
                raise ValueError(f"line {ln_no}: unknown section '## {sec_name}'")
            if sec_name in sections:
                raise ValueError(f"line {ln_no}: duplicate section '## {sec_name}'")
            current_name = sec_name
            current_line = ln_no
            current_body = []
        else:
            if current_name is None:
                if ln.strip() != "":
                    raise ValueError(
                        f"line {ln_no}: unexpected content before first '##' section"
                    )
            else:
                current_body.append((ln_no, ln))

    if current_name is not None:
        sections[current_name] = (current_line, current_body)

    for req in _REQUIRED_SECTIONS:
        if req not in sections:
            raise ValueError(f"line {last_line_no}: missing required section '## {req}'")

    info_line, info_body = sections["Recipe Info"]
    info, recipe_id = _parse_recipe_info(info_body, info_line)

    story: str | None = None
    if "Story" in sections:
        story = _parse_free_text(sections["Story"][1])

    picture: str | None = None
    extra_pictures: list[str] = []
    if "Picture" in sections:
        pic_line, pic_body = sections["Picture"]
        picture, extra_pictures = _parse_picture(pic_body, pic_line)

    ing_line, ing_body = sections["Ingredient List"]
    ingredients, ingredient_groups = _parse_ingredient_section(ing_body, ing_line)

    instructions, instruction_groups = _parse_instruction_section(
        sections["Instructions"][1]
    )

    notes: str | None = None
    if "Notes" in sections:
        notes = _parse_free_text(sections["Notes"][1])

    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info=info,
        ingredients=ingredients,
        instructions=instructions,
        story=story,
        picture=picture,
        notes=notes,
        source_note=source_note,
        ingredient_groups=ingredient_groups,
        instruction_groups=instruction_groups,
        extra_pictures=extra_pictures,
    )
