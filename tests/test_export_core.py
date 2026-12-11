"""Tests for tools/export_core.py (all repos created under pytest tmp_path)."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
EXPORT_CORE_PATH = REPO / "tools" / "export_core.py"
SHIPPED_ALLOWLIST = REPO / "tools" / "core-allowlist.txt"

if not EXPORT_CORE_PATH.is_file():
    pytest.skip(
        "tools/export_core.py is not present in exported Core",
        allow_module_level=True,
    )

_SPEC = importlib.util.spec_from_file_location(
    "export_core_under_test", EXPORT_CORE_PATH
)
assert _SPEC is not None and _SPEC.loader is not None
export_core_mod = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = export_core_mod
_SPEC.loader.exec_module(export_core_mod)

Hit = export_core_mod.Hit
ExportError = export_core_mod.ExportError
read_allowlist = export_core_mod.read_allowlist
select_files = export_core_mod.select_files
scan = export_core_mod.scan
format_hits = export_core_mod.format_hits
export_core = export_core_mod.export_core
main = export_core_mod.main


@pytest.fixture(autouse=True)
def _isolate_git_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty_cfg = tmp_path / ".empty-gitconfig"
    empty_cfg.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty_cfg))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test User")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test User")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@example.com")


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res.returncode == 0, f"git {args} failed: {res.stderr}"
    return res


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    return path


def _write_and_stage(
    repo: Path, files: dict[str, str | bytes], *, commit: bool = False
) -> None:
    rel_paths: list[str] = []
    for rel, content in files.items():
        dest = repo.joinpath(*rel.split("/"))
        dest.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            dest.write_bytes(content)
        else:
            dest.write_text(content, encoding="utf-8")
        rel_paths.append(rel)
    if rel_paths:
        _git(repo, "add", "-f", "--", *rel_paths)
    if commit:
        _git(repo, "commit", "-q", "-m", "snapshot")


def _write_allowlist(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Allowlist parsing and validation
# ---------------------------------------------------------------------------


def test_read_allowlist_comments_and_whitespace(tmp_path: Path) -> None:
    allow = _write_allowlist(
        tmp_path / "allow.txt",
        "\n  # comment line\n   src/**  \n\n\tpyproject.toml\t\n# another\n",
    )
    assert read_allowlist(allow) == ["src/**", "pyproject.toml"]


@pytest.mark.parametrize(
    "bad_entry",
    [
        "!src/secret.py",
        "/etc/passwd",
        "C:/repo/file.py",
        "d:relative.py",
        r"src\mod.py",
        "../outside.py",
        "src/../../outside.py",
        "a//b.py",
        "./src/a.py",
        "src/./a.py",
        "src/",
        ".",
    ],
)
def test_read_allowlist_rejects_invalid_entries(
    tmp_path: Path, bad_entry: str
) -> None:
    allow = _write_allowlist(tmp_path / "allow.txt", f"# ok\nsrc/**\n{bad_entry}\n")
    with pytest.raises(ExportError) as exc_info:
        read_allowlist(allow)
    msg = str(exc_info.value)
    assert "3" in msg
    assert bad_entry in msg


def test_read_allowlist_unreadable_raises(tmp_path: Path) -> None:
    with pytest.raises(ExportError):
        read_allowlist(tmp_path / "missing.txt")


def test_shipped_allowlist_exact_entries() -> None:
    assert read_allowlist(SHIPPED_ALLOWLIST) == [
        "src/**",
        "tests/**",
        "pyproject.toml",
        "docs/recipe-format.md",
        "README.md",
        "LICENSE",
        ".gitignore",
        "docs/user-guide.md",
        "docs/how-to-use.md",
        "docs/ai-setup.md",
        "docs/agents.md",
        "docs/devices.md",
        "docs/images/*.png",
    ]


# ---------------------------------------------------------------------------
# Glob semantics, selection, hard deny, symlinks, missing tracked files
# ---------------------------------------------------------------------------


def test_glob_semantics_and_unmatched_entries(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _write_and_stage(
        repo,
        {
            "top.py": "x = 1\n",
            "TOP.PY": "x = 2\n",
            "sub/inner.py": "x = 3\n",
            "src/a.py": "a = 1\n",
            "src/x/y/z.py": "z = 1\n",
            "notes.txt": "root note\n",
            "x/y/z.txt": "deep note\n",
            "docs/a.md": "ok\n",
            "docs/deep/b.md": "too deep\n",
            "item1.dat": "1\n",
            "item2.dat": "2\n",
            "item9.dat": "9\n",
            "item10.dat": "10\n",
            "tag_a.cfg": "a\n",
            "tag_b.cfg": "b\n",
            "tag_c.cfg": "c\n",
            "mid/end.rst": "zero folders\n",
            "mid/p/q/end.rst": "two folders\n",
        },
    )
    # Untracked file matching a glob must never be selected.
    (repo / "src" / "untracked.py").write_text("scratch\n", encoding="utf-8")

    allow = _write_allowlist(
        tmp_path / "allow.txt",
        "\n".join(
            [
                "*.py",
                "src/**",
                "**/*.txt",
                "docs/*.md",
                "item?.dat",
                "tag_[!b].cfg",
                "mid/**/end.rst",
                "no/such/file.md",
                "missing/*.json",
            ]
        ),
    )

    selected, unmatched = select_files(repo, allow)
    assert selected == sorted(
        [
            "top.py",
            "src/a.py",
            "src/x/y/z.py",
            "notes.txt",
            "x/y/z.txt",
            "docs/a.md",
            "item1.dat",
            "item2.dat",
            "item9.dat",
            "tag_a.cfg",
            "tag_c.cfg",
            "mid/end.rst",
            "mid/p/q/end.rst",
        ]
    )
    assert "TOP.PY" not in selected
    assert "sub/inner.py" not in selected
    assert "docs/deep/b.md" not in selected
    assert "item10.dat" not in selected
    assert "tag_b.cfg" not in selected
    assert "src/untracked.py" not in selected
    assert unmatched == ["no/such/file.md", "missing/*.json"]


def test_trailing_double_star_does_not_match_bare_filename(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _write_and_stage(repo, {"src": "a file literally named src\n"})
    allow = _write_allowlist(tmp_path / "allow.txt", "src/**\n")
    selected, unmatched = select_files(repo, allow)
    assert selected == []
    assert unmatched == ["src/**"]


def test_hard_deny_overrides_double_star_allowlist(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    denied_files = {
        ".private/secret.txt": "nope\n",
        "output/report.md": "nope\n",
        "plugins/private_plugin.py": "nope\n",
        ".venv/lib/mod.py": "nope\n",
        "docs/superpowers/spec.md": "nope\n",
        "AGENTS.md": "nope\n",
        "nested/CLAUDE.md": "nope\n",
        "GEMINI.md": "nope\n",
        "GROK.md": "nope\n",
        ".cursorrules": "nope\n",
        ".github/copilot-instructions.md": "nope\n",
        "src/compiled.pyc": b"\x00\x01\x02",
        "src/__pycache__/mod.cpython-312.pyc": b"\x00",
        "src/__pycache__/note.txt": "nope\n",
        ".pytest_cache/README.md": "nope\n",
        "src/pkg.egg-info/PKG-INFO": "nope\n",
    }
    allowed_files = {
        "src/recipeinator/plugins/builtin.py": "ok = True\n",
        "docs/recipe-format.md": "# Format\n",
        "pyproject.toml": "[project]\nname = 'demo'\n",
    }
    _write_and_stage(repo, {**denied_files, **allowed_files})

    allow = _write_allowlist(
        tmp_path / "allow.txt",
        "**\ndocs/superpowers/spec.md\n",
    )
    selected, unmatched = select_files(repo, allow)
    assert selected == sorted(allowed_files)
    # A hard-denied match still counts as matched for unmatched tracking.
    assert unmatched == []


def test_select_files_skips_missing_working_tree_file(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _write_and_stage(repo, {"src/a.py": "a = 1\n", "src/gone.py": "b = 2\n"})
    (repo / "src" / "gone.py").unlink()
    allow = _write_allowlist(tmp_path / "allow.txt", "src/**\n")
    selected, unmatched = select_files(repo, allow)
    assert selected == ["src/a.py"]
    assert unmatched == []


def test_select_files_rejects_tracked_symlink(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _write_and_stage(repo, {"src/real.py": "x = 1\n"})
    link = repo / "src" / "link.py"
    try:
        link.symlink_to("real.py")
    except OSError:
        pytest.skip("symlinks not supported in this environment")
    _git(repo, "add", "-f", "--", "src/link.py")
    allow = _write_allowlist(tmp_path / "allow.txt", "src/**\n")
    with pytest.raises(ExportError) as exc_info:
        select_files(repo, allow)
    assert "src/link.py" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Export copy fidelity, mirroring, target validation, git subcommand spy
# ---------------------------------------------------------------------------


def test_export_copies_exact_bytes_and_leaves_fresh_target_uncommitted(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path / "repo")
    raw_bytes = b"\x00\x01binary\r\nline2\xff\n"
    _write_and_stage(
        repo,
        {
            "src/app.py": "print('hello')\n",
            "src/data.bin": raw_bytes,
            "README_PRIVATE.md": "not allowlisted\n",
        },
    )
    (repo / "src" / "scratch.py").write_text("untracked\n", encoding="utf-8")

    target = _init_repo(tmp_path / "target")
    allow = _write_allowlist(tmp_path / "allow.txt", "src/**\n")

    exported = export_core(repo, target, allow, None)
    assert exported == ["src/app.py", "src/data.bin"]
    assert (target / "src" / "app.py").read_text(encoding="utf-8") == "print('hello')\n"
    assert (target / "src" / "data.bin").read_bytes() == raw_bytes
    assert not (target / "README_PRIVATE.md").exists()
    assert not (target / "src" / "scratch.py").exists()

    # Fresh target still has no commits.
    head = subprocess.run(
        ["git", "-C", str(target), "rev-parse", "--verify", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert head.returncode != 0


def test_reexport_mirrors_deletes_stale_and_empty_dirs_keeps_ignored_and_head(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path / "repo")
    _write_and_stage(
        repo,
        {
            "src/keep.py": "v = 2\n",
            "src/new.py": "n = 1\n",
        },
    )
    target = _init_repo(tmp_path / "target")
    _write_and_stage(
        target,
        {
            "src/keep.py": "v = 1\n",
            "stale/deep/old.py": "old\n",
            "kept_dir/old.py": "old2\n",
        },
        commit=True,
    )
    head_before = _git(target, "rev-parse", "HEAD").stdout.strip()

    # Configure git-ignored files in target via .git/info/exclude.
    exclude = target / ".git" / "info" / "exclude"
    exclude.write_text("*.ignored\n", encoding="utf-8")
    root_ignored = target / "local.ignored"
    root_ignored.write_text("keep me\n", encoding="utf-8")
    nested_ignored = target / "kept_dir" / "notes.ignored"
    nested_ignored.write_text("keep me too\n", encoding="utf-8")

    allow = _write_allowlist(tmp_path / "allow.txt", "src/**\n")
    exported = export_core(repo, target, allow, None)
    assert exported == ["src/keep.py", "src/new.py"]

    assert (target / "src" / "keep.py").read_text(encoding="utf-8") == "v = 2\n"
    assert (target / "src" / "new.py").read_text(encoding="utf-8") == "n = 1\n"
    assert not (target / "stale" / "deep" / "old.py").exists()
    assert not (target / "stale" / "deep").exists()
    assert not (target / "stale").exists()
    assert not (target / "kept_dir" / "old.py").exists()
    assert root_ignored.read_text(encoding="utf-8") == "keep me\n"
    assert nested_ignored.read_text(encoding="utf-8") == "keep me too\n"
    assert (target / ".git").is_dir()
    assert _git(target, "rev-parse", "HEAD").stdout.strip() == head_before


def test_target_with_remote_refused_and_remote_kept(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _write_and_stage(repo, {"src/a.py": "a = 1\n"})
    target = _init_repo(tmp_path / "target")
    _git(target, "remote", "add", "origin", "https://example.com/demo/core.git")
    allow = _write_allowlist(tmp_path / "allow.txt", "src/**\n")

    with pytest.raises(ExportError) as exc_info:
        export_core(repo, target, allow, None)
    assert "remote" in str(exc_info.value).lower()
    assert _git(target, "remote").stdout.strip() == "origin"
    assert not (target / "src").exists()


def test_invalid_targets_refused(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _write_and_stage(repo, {"src/a.py": "a = 1\n"})
    allow = _write_allowlist(tmp_path / "allow.txt", "src/**\n")

    # Missing target (must not be created)
    missing = tmp_path / "does_not_exist"
    with pytest.raises(ExportError):
        export_core(repo, missing, allow, None)
    assert not missing.exists()

    # Plain folder (not a git repo)
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(ExportError):
        export_core(repo, plain, allow, None)

    # Sub-folder of a git repo
    outer_target = _init_repo(tmp_path / "outer_target")
    sub = outer_target / "subdir"
    sub.mkdir()
    with pytest.raises(ExportError):
        export_core(repo, sub, allow, None)

    # Target inside source repo
    nested_target = _init_repo(repo / "nested_target")
    with pytest.raises(ExportError):
        export_core(repo, nested_target, allow, None)

    # Same folder
    with pytest.raises(ExportError):
        export_core(repo, repo, allow, None)

    # Source repo inside target
    wrapper_target = _init_repo(tmp_path / "wrapper")
    inner_repo = _init_repo(wrapper_target / "inner_repo")
    _write_and_stage(inner_repo, {"src/a.py": "a = 1\n"})
    with pytest.raises(ExportError):
        export_core(inner_repo, wrapper_target, allow, None)


@pytest.mark.parametrize("dirty_kind", ["untracked", "modified", "staged"])
def test_dirty_target_refused_and_unchanged(
    tmp_path: Path, dirty_kind: str
) -> None:
    repo = _init_repo(tmp_path / "repo")
    _write_and_stage(repo, {"src/fresh.py": "fresh = 1\n"})
    target = _init_repo(tmp_path / "target")
    _write_and_stage(target, {"existing.txt": "v1\n"}, commit=True)

    if dirty_kind == "untracked":
        (target / "untracked.txt").write_text("hi\n", encoding="utf-8")
    elif dirty_kind == "modified":
        (target / "existing.txt").write_text("v2\n", encoding="utf-8")
    elif dirty_kind == "staged":
        (target / "staged.txt").write_text("new\n", encoding="utf-8")
        _git(target, "add", "--", "staged.txt")

    allow = _write_allowlist(tmp_path / "allow.txt", "src/**\n")
    with pytest.raises(ExportError):
        export_core(repo, target, allow, None)
    assert not (target / "src" / "fresh.py").exists()


def test_git_subcommands_spy_only_allows_readonly_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path / "repo")
    _write_and_stage(repo, {"src/a.py": "x = 1\n"})
    target = _init_repo(tmp_path / "target")
    _write_and_stage(target, {"old.py": "old = 1\n"}, commit=True)
    allow = _write_allowlist(tmp_path / "allow.txt", "src/**\n")
    pii = tmp_path / "pii.txt"
    pii.write_text("", encoding="utf-8")

    calls: list[list[str]] = []
    real_run = subprocess.run

    def spy_run(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        calls.append(list(cmd))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(export_core_mod.subprocess, "run", spy_run)

    export_core(repo, target, allow, pii)

    assert calls, "expected git to be invoked"
    allowed = {"rev-parse", "remote", "status", "ls-files"}
    for cmd in calls:
        assert cmd[0] == "git"
        assert cmd[1] == "-C"
        subcmd = cmd[3]
        assert subcmd in allowed
        if subcmd == "remote":
            assert len(cmd) == 4, f"remote must have no extra args: {cmd}"


# ---------------------------------------------------------------------------
# PII scanning: built-in detectors, deny-list, redaction, error safety
# ---------------------------------------------------------------------------


def test_email_hit_blocks_export_and_never_leaks_address(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    addr = "someone" + "@" + "mailhost.com"
    _write_and_stage(
        repo,
        {
            "src/a.py": "ok = 'user@example.com'\n",
            "src/b.py": f"line 1\ncontact = '{addr}'\nline 3\n",
        },
    )
    target = _init_repo(tmp_path / "target")
    allow = _write_allowlist(tmp_path / "allow.txt", "src/**\n")

    with pytest.raises(ExportError) as exc_info:
        export_core(repo, target, allow, None)

    exc = exc_info.value
    assert exc.hits == [Hit("src/b.py", 2, "email")]
    assert addr not in str(exc)
    formatted = format_hits(exc.hits)
    assert formatted == ["  src/b.py:2: email"]
    assert all(addr not in line for line in formatted)
    assert not (target / "src").exists()


def test_builtin_detectors_and_false_positive_guards() -> None:
    real_email = "person" + "@" + "mailhost.org"
    second_email = "other" + "@" + "mailhost.org"
    phone_paren = "(555) 555-" + "0100"
    phone_dash = "555-555-" + "0199"
    phone_dot = "555.555." + "0100"
    phone_intl = "+1 555 555 " + "0100"
    zip_abbr = "Anytown, OH " + "00000"
    zip_abbr_punct = "Anytown, OH., " + "00000"
    zip_full = "Anytown, Ohio " + "99999" + "-0000"
    zip_dc = "district of columbia " + "20001"
    zip_pr = "Puerto Rico, " + "00901"
    zip_label = "Zip code: " + "00000"
    postal_label = "Postal Code #" + "12345"

    clean_lines = "\n".join(
        [
            "docs email: alice@example.com, bob@sub.example.org, c@example.net",
            "reserved tlds: a@foo.test b@bar.example c@baz.invalid d@qux.localhost",
            "@dataclass",
            "class Recipe:",
            "    date = '2026-11-29'",
            "    version = '1.2.3'",
            "    bare_digits = '5555550100'",
            "    seven_digits = '555-0100'",
            "    note1 = 'mix in 12345 small batches'",
            "    note2 = 'id 12345'",
            "    note3 = 'Bake at 350 F'",
            "    note4 = 'OH 123456 and OH 12345-67 and OH 12345-67890'",
        ]
    )

    hits = scan(
        {
            "clean.py": clean_lines.encode("utf-8"),
            "hits.txt": "\n".join(
                [
                    f"{real_email} and {second_email}",
                    phone_paren,
                    phone_dash,
                    phone_dot,
                    phone_intl,
                    zip_abbr,
                    zip_abbr_punct,
                    zip_full,
                    zip_dc,
                    zip_pr,
                    zip_label,
                    postal_label,
                    f"{zip_label} | {phone_dash} | {real_email}",
                ]
            ).encode("utf-8"),
        },
        None,
    )

    assert hits == [
        Hit("hits.txt", 1, "email"),
        Hit("hits.txt", 2, "phone"),
        Hit("hits.txt", 3, "phone"),
        Hit("hits.txt", 4, "phone"),
        Hit("hits.txt", 5, "phone"),
        Hit("hits.txt", 6, "zip code"),
        Hit("hits.txt", 7, "zip code"),
        Hit("hits.txt", 8, "zip code"),
        Hit("hits.txt", 9, "zip code"),
        Hit("hits.txt", 10, "zip code"),
        Hit("hits.txt", 11, "zip code"),
        Hit("hits.txt", 12, "zip code"),
        # Fixed detector order on line 13: email, phone, zip code.
        Hit("hits.txt", 13, "email"),
        Hit("hits.txt", 13, "phone"),
        Hit("hits.txt", 13, "zip code"),
    ]


def test_denylist_case_insensitive_regex_redaction_and_zero_width(
    tmp_path: Path,
) -> None:
    token_a = "Quortle" + "beck"
    token_b = "Zim" + "blor"
    pii_file = tmp_path / "pii.txt"
    pii_file.write_text(
        "\n".join(
            [
                "# comment on line 1",
                "",
                token_a,
                rf"\b{token_b}\b",
                "^",  # zero-width regex must not produce hits
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    path_with_pii = f"src/{token_a.lower()}_notes.md"
    files = {
        path_with_pii: f"clean line\nmentions {token_b.upper()} and {token_b}x\n".encode(
            "utf-8"
        ),
        "src/no_partial.txt": f"prefix{token_b}suffix\n".encode("utf-8"),
    }

    hits = scan(files, pii_file)
    assert hits == [
        Hit("src/[redacted]_notes.md", 0, "deny-list line 3"),
        Hit("src/[redacted]_notes.md", 2, "deny-list line 4"),
    ]
    formatted = format_hits(hits)
    assert formatted == [
        "  src/[redacted]_notes.md:path: deny-list line 3",
        "  src/[redacted]_notes.md:2: deny-list line 4",
    ]
    joined = "\n".join(formatted)
    assert token_a.lower() not in joined.lower()
    assert token_b.lower() not in joined.lower()


def test_overlapping_path_redactions_merge(tmp_path: Path) -> None:
    tok1 = "Florp" + "ington"
    tok2 = "ington" + "ville"
    pii_file = tmp_path / "pii.txt"
    pii_file.write_text(f"{tok1}\n{tok2}\n", encoding="utf-8")

    hits = scan({f"src/{tok1}ville.txt": b"ok\n"}, pii_file)
    assert hits == [
        Hit("src/[redacted].txt", 0, "deny-list line 1"),
        Hit("src/[redacted].txt", 0, "deny-list line 2"),
    ]


def test_denylist_invalid_regex_names_line_not_pattern(tmp_path: Path) -> None:
    bad_pattern = "[unclosed" + "_SecretToken"
    pii_file = tmp_path / "pii.txt"
    pii_file.write_text(f"# header\n\n{bad_pattern}\n", encoding="utf-8")

    with pytest.raises(ExportError) as exc_info:
        scan({"a.txt": b"hello\n"}, pii_file)
    msg = str(exc_info.value)
    assert msg == "PII patterns file line 3 is not a valid regex"
    assert bad_pattern not in msg
    assert "SecretToken" not in msg


def test_missing_or_tracked_or_target_pii_patterns_refused(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    _write_and_stage(repo, {"src/a.py": "a = 1\n"})
    target = _init_repo(tmp_path / "target")
    allow = _write_allowlist(tmp_path / "allow.txt", "src/**\n")

    # Missing file raises
    with pytest.raises(ExportError):
        export_core(repo, target, allow, tmp_path / "missing_pii.txt")

    # Tracked inside repo raises
    _write_and_stage(repo, {"pii.txt": "Quortle" + "beck\n"})
    with pytest.raises(ExportError) as exc_info:
        export_core(repo, target, allow, repo / "pii.txt")
    assert ".private/" in str(exc_info.value)

    # Inside target raises
    in_target = target / ".git" / "pii.txt"
    in_target.write_text("", encoding="utf-8")
    with pytest.raises(ExportError):
        export_core(repo, target, allow, in_target)

    # Untracked inside repo (.private/) succeeds
    priv_pii = repo / ".private" / "pii-patterns.txt"
    priv_pii.parent.mkdir(parents=True, exist_ok=True)
    priv_pii.write_text("", encoding="utf-8")
    assert export_core(repo, target, allow, priv_pii) == ["src/a.py"]


# ---------------------------------------------------------------------------
# Export this worktree itself and self-scan this test file
# ---------------------------------------------------------------------------


def test_this_test_file_passes_pii_scan() -> None:
    own_bytes = Path(__file__).read_bytes()
    assert scan({"tests/test_export_core.py": own_bytes}, None) == []


def test_export_this_worktree_into_tmp_target(tmp_path: Path) -> None:
    target = _init_repo(tmp_path / "core_target")
    exported = export_core(REPO, target, SHIPPED_ALLOWLIST, None)

    assert "pyproject.toml" in exported
    assert "docs/recipe-format.md" in exported
    assert any(p.startswith("src/") for p in exported)
    assert any(p.startswith("tests/") for p in exported)

    for rel in exported:
        assert not rel.startswith("docs/superpowers/")
        assert not rel.startswith("tools/")
        assert not rel.startswith(".private/")
        assert Path(rel).name not in {
            "AGENTS.md",
            "CLAUDE.md",
            "GEMINI.md",
            "GROK.md",
            ".cursorrules",
            "copilot-instructions.md",
        }
        assert target.joinpath(*rel.split("/")).is_file()

    assert not (target / "docs" / "superpowers").exists()
    assert not (target / "tools").exists()
    assert not (target / "AGENTS.md").exists()


def test_simulated_core_export_passes_pytest(tmp_path: Path) -> None:
    selected, unmatched = select_files(REPO, SHIPPED_ALLOWLIST)
    assert unmatched == []

    core_dir = tmp_path / "core"
    for rel in selected:
        src = REPO.joinpath(*rel.split("/"))
        dst = core_dir.joinpath(*rel.split("/"))
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    assert not (core_dir / "tools").exists()

    env = {**os.environ, "PYTHONPATH": str(core_dir / "src")}
    res = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=core_dir,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res.returncode == 0, f"Core pytest failed:\n{res.stdout}\n{res.stderr}"
    summary = res.stdout.strip().splitlines()[-1].lower()
    assert "passed" in summary
    assert "failed" not in summary
    assert "error" not in summary


# ---------------------------------------------------------------------------
# CLI tests
# ---------------------------------------------------------------------------


def test_cli_help_and_missing_target(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--help"]) == 0
    out = capsys.readouterr().out
    assert "--repo" in out
    assert "--allowlist" in out
    assert "--pii-patterns" in out

    assert main([]) == 2
    err = capsys.readouterr().err
    assert "TARGET" in err


def test_cli_missing_pii_or_allowlist_returns_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path / "repo")
    _write_and_stage(repo, {"src/a.py": "x = 1\n"})
    target = _init_repo(tmp_path / "target")
    allow = _write_allowlist(tmp_path / "allow.txt", "src/**\n")
    missing_pii = tmp_path / "no-pii.txt"

    rc = main(
        [
            str(target),
            "--repo",
            str(repo),
            "--allowlist",
            str(allow),
            "--pii-patterns",
            str(missing_pii),
        ]
    )
    assert rc == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert (
        f"error: PII patterns file not found: {missing_pii} "
        "(create it, one regex per line; it may be empty)"
    ) in captured.err
    assert not (target / "src").exists()

    pii = tmp_path / "pii.txt"
    pii.write_text("", encoding="utf-8")
    rc2 = main(
        [
            str(target),
            "--repo",
            str(repo),
            "--allowlist",
            str(tmp_path / "missing-allow.txt"),
            "--pii-patterns",
            str(pii),
        ]
    )
    assert rc2 == 2
    assert not (target / "src").exists()


def test_cli_success_and_unmatched_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path / "repo")
    _write_and_stage(repo, {"src/a.py": "x = 1\n"})
    target = _init_repo(tmp_path / "target")
    allow = _write_allowlist(tmp_path / "allow.txt", "src/**\nmissing/*.md\n")
    pii = tmp_path / "pii.txt"
    pii.write_text("", encoding="utf-8")
    target_arg = str(target)

    rc = main(
        [
            target_arg,
            "--repo",
            str(repo),
            "--allowlist",
            str(allow),
            "--pii-patterns",
            str(pii),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert captured.out == (
        f"Exported 1 files to {target_arg}\n"
        f"Not committed and not pushed. Review with: git -C {target_arg} status\n"
    )
    assert (
        "warning: allowlist entry matched no tracked file: missing/*.md"
        in captured.err
    )


def test_cli_pii_hit_returns_1_without_leaking_token(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _init_repo(tmp_path / "repo")
    secret = "Bramble" + "quux"
    _write_and_stage(repo, {"src/note.txt": f"hello {secret}\n"})
    target = _init_repo(tmp_path / "target")
    allow = _write_allowlist(tmp_path / "allow.txt", "src/**\n")
    pii = tmp_path / "pii.txt"
    pii.write_text(f"{secret}\n", encoding="utf-8")

    rc = main(
        [
            str(target),
            "--repo",
            str(repo),
            "--allowlist",
            str(allow),
            "--pii-patterns",
            str(pii),
        ]
    )
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error: export refused:" in captured.err
    assert "  src/note.txt:1: deny-list line 1" in captured.err
    assert secret not in captured.err
    assert not (target / "src").exists()


def test_empty_selection_and_git_oserror_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path / "repo")
    _write_and_stage(repo, {"other/a.py": "x = 1\n"})
    target = _init_repo(tmp_path / "target")
    allow = _write_allowlist(tmp_path / "allow.txt", "src/**\n")

    with pytest.raises(ExportError, match="selected no files"):
        export_core(repo, target, allow, None)

    def fail_run(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError("git not found")

    monkeypatch.setattr(export_core_mod.subprocess, "run", fail_run)
    with pytest.raises(ExportError, match="failed to run git"):
        select_files(repo, allow)

