"""Tests for recipeinator.loader and CLI load subcommand."""

from __future__ import annotations

from pathlib import Path

import pytest

from recipeinator.cli import main as cli_main
from recipeinator.format import render_markdown
from recipeinator.loader import load_folder
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store


def _recipe_md(
    recipe_id: str,
    title: str,
    *,
    category: str | None = None,
    notes: str | None = None,
) -> str:
    info = {"Recipe ID": recipe_id}
    if category:
        info["Category"] = category
    rec = Recipe(
        title=title,
        recipe_id=recipe_id,
        info=info,
        ingredients=[Ingredient("1", "cup", "water", None)],
        instructions=["Boil water."],
        notes=notes,
    )
    return render_markdown(rec)


def test_loader_missing_folder_raises(tmp_path: Path) -> None:
    with open_store(tmp_path / "recipes.db") as st:
        with pytest.raises(FileNotFoundError):
            load_folder(st, tmp_path / "does-not-exist")


def test_loader_ignores_dotfiles_non_md_report_and_symlink_dirs(tmp_path: Path) -> None:
    root = tmp_path / "recipes"
    (root / ".hidden").mkdir(parents=True)
    (root / "sub").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    (root / "valid.md").write_text(_recipe_md("valid-soup", "Valid Soup"), encoding="utf-8")
    (root / "import-report.md").write_text("# Import report\n", encoding="utf-8")
    (root / "sub" / "import-report.md").write_text("# Nested report\n", encoding="utf-8")
    (root / ".hidden" / "secret.md").write_text(
        _recipe_md("hidden-soup", "Hidden Soup"), encoding="utf-8"
    )
    (root / ".dotfile.md").write_text(
        _recipe_md("dot-soup", "Dot Soup"), encoding="utf-8"
    )
    (root / "notes.txt").write_text("ignore me", encoding="utf-8")
    (outside / "linked.md").write_text(
        _recipe_md("linked-soup", "Linked Soup"), encoding="utf-8"
    )
    (root / "linkdir").symlink_to(outside, target_is_directory=True)

    with open_store(tmp_path / "recipes.db") as st:
        report = load_folder(st, root)
        assert [item.path.as_posix() for item in report.items] == ["valid.md"]
        assert report.counts() == {
            "added": 1,
            "updated": 0,
            "unchanged": 0,
            "conflict": 0,
            "overwritten": 0,
            "invalid": 0,
            "duplicate": 0,
        }


def test_loader_outcomes_conflicts_overwrites_duplicates_and_invalid(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "in"
    folder.mkdir()

    f_soup = folder / "a-soup.md"
    f_soup.write_text(_recipe_md("corn-soup", "Corn Soup"), encoding="utf-8")
    f_dup = folder / "z-soup-copy.md"
    f_dup.write_text(_recipe_md("corn-soup", "Corn Soup Duplicate"), encoding="utf-8")
    f_bad = folder / "bad.md"
    f_bad.write_text("# Missing sections\n", encoding="utf-8")
    f_bad_id = folder / "bad-id.md"
    f_bad_id.write_text(_recipe_md("Bad_ID!", "Bad ID Recipe"), encoding="utf-8")
    f_binary = folder / "binary.md"
    f_binary.write_bytes(b"\xff\xfe\x00\x80")

    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as st:
        r1 = load_folder(st, folder)
        by_path = {i.path.as_posix(): i for i in r1.items}
        assert by_path["a-soup.md"].outcome == "added"
        assert by_path["z-soup-copy.md"].outcome == "duplicate"
        assert "a-soup.md" in by_path["z-soup-copy.md"].detail
        assert by_path["bad.md"].outcome == "invalid"
        assert by_path["bad-id.md"].outcome == "invalid"
        assert "BAD_RECIPE_ID" in by_path["bad-id.md"].detail
        assert by_path["binary.md"].outcome == "invalid"

        # Clean up bad/dup files for conflict lifecycle tests.
        for p in (f_dup, f_bad, f_bad_id, f_binary):
            p.unlink()

        # Reload identical file -> unchanged.
        r2 = load_folder(st, folder)
        assert r2.items[0].outcome == "unchanged"

        # Edit file on disk (no app edit) -> updated.
        f_soup.write_text(
            _recipe_md("corn-soup", "Sweet Corn Soup"), encoding="utf-8"
        )
        r3 = load_folder(st, folder)
        assert r3.items[0].outcome == "updated"
        assert st.get("corn-soup").title == "Sweet Corn Soup"  # type: ignore[union-attr]

        # Edit in app, reload unchanged file -> unchanged (keeps app edit).
        app_md = _recipe_md("corn-soup", "App Edited Corn Soup")
        assert st.save_markdown("corn-soup", app_md) == []
        r4 = load_folder(st, folder)
        assert r4.items[0].outcome == "unchanged"
        assert st.get("corn-soup").title == "App Edited Corn Soup"  # type: ignore[union-attr]

        # Now disk file also changes -> conflict without overwrite, DB unchanged.
        f_soup.write_text(
            _recipe_md("corn-soup", "Disk Changed Corn Soup"), encoding="utf-8"
        )
        r5 = load_folder(st, folder)
        assert r5.items[0].outcome == "conflict"
        assert "--overwrite" in r5.items[0].detail
        assert st.get("corn-soup").title == "App Edited Corn Soup"  # type: ignore[union-attr]

        # Reload again -> still conflict!
        r6 = load_folder(st, folder)
        assert r6.items[0].outcome == "conflict"

        # With overwrite=True -> overwritten and edited_in_app cleared.
        r7 = load_folder(st, folder, overwrite=True)
        assert r7.items[0].outcome == "overwritten"
        assert st.get("corn-soup").title == "Disk Changed Corn Soup"  # type: ignore[union-attr]
        assert st.list_recipes()[0].edited_in_app is False

        # Different file path with different content -> conflict without overwrite.
        folder2 = tmp_path / "other"
        folder2.mkdir()
        (folder2 / "relocated.md").write_text(
            _recipe_md("corn-soup", "Relocated Corn Soup"), encoding="utf-8"
        )
        r8 = load_folder(st, folder2)
        assert r8.items[0].outcome == "conflict"
        assert str(f_soup.resolve()) in r8.items[0].detail

        # Different file path with IDENTICAL content -> unchanged & updates source path.
        (folder2 / "relocated.md").write_text(
            _recipe_md("corn-soup", "Disk Changed Corn Soup"), encoding="utf-8"
        )
        r9 = load_folder(st, folder2)
        assert r9.items[0].outcome == "unchanged"

        # Missing file on disk does not delete recipe from DB.
        empty_folder = tmp_path / "empty"
        empty_folder.mkdir()
        r10 = load_folder(st, empty_folder)
        assert r10.items == []
        assert st.get("corn-soup") is not None


def test_cli_load_output_and_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "recipes.db"
    rc_missing = cli_main(["load", str(tmp_path / "nope"), "--db", str(db_path)])
    assert rc_missing == 2
    assert "error:" in capsys.readouterr().err

    folder = tmp_path / "recs"
    folder.mkdir()
    (folder / "chili.md").write_text(
        _recipe_md("bean-chili", "Bean Chili"), encoding="utf-8"
    )
    (folder / "bad.md").write_text("not a recipe", encoding="utf-8")

    rc = cli_main(["load", str(folder), "--db", str(db_path)])
    assert rc == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[:8] == [
        "Added: 1",
        "Updated: 0",
        "Unchanged: 0",
        "Conflicts: 0",
        "Overwritten: 0",
        "Invalid: 1",
        "Duplicates: 0",
        f"Database: {db_path}",
    ]
    assert any(line.startswith("invalid: bad.md (-):") for line in lines[8:])

    # Edit in app and change file on disk -> conflict line names id and --overwrite.
    with open_store(db_path) as st:
        st.save_markdown("bean-chili", _recipe_md("bean-chili", "App Bean Chili"))
    (folder / "chili.md").write_text(
        _recipe_md("bean-chili", "Disk Bean Chili"), encoding="utf-8"
    )
    rc2 = cli_main(["load", str(folder), "--db", str(db_path)])
    assert rc2 == 0
    out2 = capsys.readouterr().out
    assert "Conflicts: 1" in out2
    conflict_lines = [ln for ln in out2.splitlines() if ln.startswith("conflict:")]
    assert len(conflict_lines) == 1
    assert "bean-chili" in conflict_lines[0]
    assert "--overwrite" in conflict_lines[0]
