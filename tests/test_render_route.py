from __future__ import annotations

import dataclasses
import inspect
import subprocess
import sys
import time
import types
from pathlib import Path
from urllib.parse import unquote, urlparse

import pytest
from fastapi.testclient import TestClient

from recipeinator import render as render_mod
from recipeinator.config import load_config
from recipeinator.format import render_markdown
from recipeinator.render import RunResult
from recipeinator.store import open_store
from recipeinator.web import create_app


def _empty_value(annotation):
    text = str(annotation).lower()
    if "dict" in text:
        return {}
    if "list" in text or "tuple" in text or "set" in text:
        return []
    if "bool" in text:
        return False
    if "int" in text:
        return 0
    if "float" in text:
        return 0.0
    return ""


def _build_object(cls, values):
    if dataclasses.is_dataclass(cls):
        kwargs = {}
        for field in dataclasses.fields(cls):
            if field.name in values:
                kwargs[field.name] = values[field.name]
            elif (
                field.default is dataclasses.MISSING
                and field.default_factory is dataclasses.MISSING
            ):
                kwargs[field.name] = _empty_value(field.type)
        return cls(**kwargs)
    params = inspect.signature(cls).parameters
    return cls(**{name: values[name] for name in params if name in values})


def _add_sample_recipe(db_path: Path) -> None:
    from recipeinator.model import Ingredient, Recipe

    ingredient = _build_object(
        Ingredient,
        {"amount": "2", "unit": "cups", "name": "Flour", "preparation": ""},
    )
    recipe = _build_object(
        Recipe,
        {
            "recipe_id": "sample-soup",
            "id": "sample-soup",
            "title": "Sample Soup",
            "info": {"Servings": "4"},
            "ingredients": [ingredient],
            "instructions": ["Mix well.", "Bake for 20 minutes."],
            "ingredient_groups": {},
            "instruction_groups": {},
            "story": "",
            "notes": "",
            "source_note": "",
            "picture": "",
        },
    )
    markdown = render_markdown(recipe)
    with open_store(db_path) as st:
        problems = st.add_markdown(markdown)
    assert problems == [], problems


def _path_from_file_uri(uri: str) -> Path:
    return Path(unquote(urlparse(uri).path))


def _make_fake_runner(mode: str = "ok"):
    captured_argv: list[list[str]] = []
    captured_html: list[str] = []

    def runner(argv, timeout):
        argv_list = list(argv)
        captured_argv.append(argv_list)
        output_path = None
        for arg in argv_list:
            if arg.startswith("--print-to-pdf=") or arg.startswith("--screenshot="):
                output_path = Path(arg.split("=", 1)[1])
        captured_html.append(
            _path_from_file_uri(argv_list[-1]).read_text(encoding="utf-8")
        )
        if mode == "timeout":
            raise subprocess.TimeoutExpired(argv_list, timeout)
        if output_path is not None:
            if mode == "bad":
                output_path.write_bytes(b"not a pdf or png")
            elif mode == "empty":
                pass
            elif any(arg.startswith("--print-to-pdf=") for arg in argv_list):
                output_path.write_bytes(b"%PDF-1.4 fake\n")
            else:
                output_path.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        return RunResult(
            returncode=1 if mode == "bad" else 0,
            stderr="fake failure" if mode == "bad" else "",
        )

    return runner, captured_argv, captured_html


def _make_client(tmp_path, monkeypatch, runner=None):
    db_path = tmp_path / "recipes.db"
    _add_sample_recipe(db_path)
    configured_seen: list[object] = []

    def fake_find_browser(configured=None, *args, **kwargs):
        configured_seen.append(configured)
        return Path("/fake/browser")

    monkeypatch.setattr(render_mod, "find_browser", fake_find_browser)
    app = create_app(
        db_path,
        render_browser="/configured/browser",
        render_runner=runner,
        render_timeout=7,
    )
    return TestClient(app), configured_seen


def _executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("fake browser\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_candidate_browser_paths_by_platform():
    import ntpath

    darwin = render_mod.candidate_browser_paths(
        platform="darwin", environ={}, home="/Users/sample"
    )
    assert darwin[0] == "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    assert darwin[1].startswith("/Applications/Chromium.app/")
    assert (
        darwin[3]
        == "/Users/sample/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    )

    windows = render_mod.candidate_browser_paths(
        platform="win32",
        environ={
            "ProgramFiles": r"C:\PF",
            "programfiles(x86)": r"C:\PF86",
            "localappdata": r"C:\Users\Sample\Local",
        },
    )
    assert windows[0] == ntpath.join(
        r"C:\PF", "Google", "Chrome", "Application", "chrome.exe"
    )
    assert windows[3] == ntpath.join(
        r"C:\PF86", "Google", "Chrome", "Application", "chrome.exe"
    )
    assert windows[6] == ntpath.join(
        r"C:\Users\Sample\Local", "Google", "Chrome", "Application", "chrome.exe"
    )

    linux = render_mod.candidate_browser_paths(platform="linux", environ={})
    assert linux[0] == "/usr/bin/google-chrome"
    assert linux[-1] == "/snap/bin/chromium"


@pytest.mark.skipif(
    sys.platform.startswith("win"), reason="POSIX executable bits and .app paths"
)
def test_find_browser_configured_app_and_relative(tmp_path):
    exe = _executable(tmp_path / "browser" / "fake-browser")
    assert render_mod.find_browser(exe) == exe

    bundle = tmp_path / "Fake Browser.app"
    bundle_exe = _executable(bundle / "Contents" / "MacOS" / "Fake Browser")
    assert render_mod.find_browser(bundle) == bundle_exe

    with pytest.raises(render_mod.BrowserNotFound, match="absolute"):
        render_mod.find_browser("relative/browser")

    missing = tmp_path / "missing-browser"
    with pytest.raises(render_mod.BrowserNotFound) as excinfo:
        render_mod.find_browser(missing)
    assert str(missing) in str(excinfo.value)
    assert "browser_path" in str(excinfo.value)

    with pytest.raises(render_mod.BrowserNotFound):
        render_mod.find_browser(
            missing,
            exists=lambda path: path == "/usr/bin/google-chrome",
            platform="linux",
            environ={},
        )


def test_find_browser_autodetect_which_and_missing(monkeypatch):
    monkeypatch.setattr(
        render_mod,
        "candidate_browser_paths",
        lambda *args, **kwargs: ["/fake/first", "/fake/second"],
    )
    assert (
        render_mod.find_browser(
            exists=lambda path: path == "/fake/second",
            which=lambda name: None,
        )
        == Path("/fake/second")
    )

    monkeypatch.setattr(
        render_mod, "candidate_browser_paths", lambda *args, **kwargs: []
    )
    assert (
        render_mod.find_browser(
            exists=lambda path: False,
            which=lambda name: "/opt/browser" if name == "chromium" else None,
        )
        == Path("/opt/browser")
    )

    with pytest.raises(render_mod.BrowserNotFound) as excinfo:
        render_mod.find_browser(
            exists=lambda path: False, which=lambda name: None
        )
    text = str(excinfo.value)
    assert "browser_path" in text
    assert "RECIPEINATOR_BROWSER" in text
    assert "Print dialog" in text


def test_build_command_flags():
    expected_windows = {
        "card": "576,384",
        "half": "528,816",
        "full": "816,1056",
    }
    for size, window in expected_windows.items():
        cmd = render_mod.build_command(
            Path("/fake/browser"),
            fmt="png",
            size=size,
            input_url="file:///tmp/page.html",
            output_path=Path("/tmp/out.png"),
            profile_dir=Path("/tmp/profile"),
            scale=2,
        )
        assert all(isinstance(item, str) for item in cmd)
        assert cmd[0] == "/fake/browser"
        assert cmd[-1] == "file:///tmp/page.html"
        assert "--headless" in cmd
        assert "--host-resolver-rules=MAP * ~NOTFOUND" in cmd
        assert f"--window-size={window}" in cmd
        assert "--force-device-scale-factor=2" in cmd
        assert "--hide-scrollbars" in cmd
        assert "--default-background-color=ffffffff" in cmd
        assert not any("sandbox" in item or "remote-debugging" in item for item in cmd)

        pdf_cmd = render_mod.build_command(
            "/fake/browser",
            fmt="pdf",
            size=size,
            input_url="file:///tmp/page.html",
            output_path=Path("/tmp/out.pdf"),
            profile_dir=Path("/tmp/profile"),
        )
        assert "--print-to-pdf=/tmp/out.pdf" in pdf_cmd
        assert "--no-pdf-header-footer" in pdf_cmd
        assert pdf_cmd[-1] == "file:///tmp/page.html"

    with pytest.raises(ValueError):
        render_mod.build_command(
            "/fake/browser",
            fmt="gif",
            size="card",
            input_url="file:///tmp/page.html",
            output_path=Path("/tmp/out.gif"),
            profile_dir=Path("/tmp/profile"),
        )
    with pytest.raises(ValueError):
        render_mod.build_command(
            "/fake/browser",
            fmt="pdf",
            size="tiny",
            input_url="file:///tmp/page.html",
            output_path=Path("/tmp/out.pdf"),
            profile_dir=Path("/tmp/profile"),
        )


def test_render_html_success_and_cleanup():
    seen = {}

    def runner(argv, timeout):
        seen["argv"] = list(argv)
        seen["timeout"] = timeout
        output_path = Path(
            next(arg.split("=", 1)[1] for arg in argv if arg.startswith("--print-to-pdf="))
        )
        seen["temp_dir"] = output_path.parent
        seen["page_exists"] = _path_from_file_uri(argv[-1]).exists()
        output_path.write_bytes(b"%PDF-1.4 fake\n")
        return RunResult(returncode=3, stderr="file is fine despite exit code")

    result = render_mod.render_html(
        "<html>hello</html>",
        fmt="pdf",
        size="card",
        browser="/fake/browser",
        timeout=5,
        runner=runner,
    )
    assert result.startswith(b"%PDF-")
    assert seen["timeout"] == 5
    assert seen["page_exists"] is True
    assert any(
        arg.startswith("--user-data-dir=") and "profile" in arg
        for arg in seen["argv"]
    )
    assert not seen["temp_dir"].exists()


def test_render_html_timeout_and_bad_output_cleanup():
    seen = {}

    def timeout_runner(argv, timeout):
        seen["temp_dir"] = _path_from_file_uri(argv[-1]).parent
        raise subprocess.TimeoutExpired(argv, timeout)

    with pytest.raises(render_mod.RenderTimeout, match="within 5 seconds"):
        render_mod.render_html(
            "<html>hello</html>",
            fmt="png",
            size="half",
            browser="/fake/browser",
            timeout=5,
            runner=timeout_runner,
        )
    assert not seen["temp_dir"].exists()

    def bad_runner(argv, timeout):
        output_path = Path(
            next(arg.split("=", 1)[1] for arg in argv if arg.startswith("--print-to-pdf="))
        )
        output_path.write_bytes(b"hello")
        return RunResult(returncode=1, stderr="bad")

    with pytest.raises(render_mod.RenderError, match="not a PDF"):
        render_mod.render_html(
            "<html>hello</html>",
            fmt="pdf",
            size="full",
            browser="/fake/browser",
            timeout=5,
            runner=bad_runner,
        )


def test_render_html_max_output_bytes_read_at_call_time(monkeypatch):
    monkeypatch.setattr(render_mod, "MAX_OUTPUT_BYTES", 4)

    def runner(argv, timeout):
        output_path = Path(
            next(arg.split("=", 1)[1] for arg in argv if arg.startswith("--print-to-pdf="))
        )
        output_path.write_bytes(b"%PDF-12345")
        return RunResult(returncode=0, stderr="")

    with pytest.raises(render_mod.RenderError, match="too large"):
        render_mod.render_html(
            "<html>hello</html>",
            fmt="pdf",
            size="card",
            browser="/fake/browser",
            runner=runner,
        )


@pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX shell script")
def test_run_browser_with_fake_script(tmp_path):
    script = tmp_path / "fake-browser"
    output = tmp_path / "out.pdf"
    script.write_text(
        "#!/bin/sh\n"
        "for arg in \"$@\"; do\n"
        "  case \"$arg\" in\n"
        "    --print-to-pdf=*) out=${arg#--print-to-pdf=} ;;\n"
        "    --screenshot=*) out=${arg#--screenshot=} ;;\n"
        "  esac\n"
        "done\n"
        "printf '%s' '%PDF-1.4 fake' > \"$out\"\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    result = render_mod.run_browser(
        [str(script), f"--print-to-pdf={output}"], timeout=5
    )
    assert result.returncode == 0
    assert output.read_bytes().startswith(b"%PDF-")


@pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX process groups")
def test_run_browser_timeout_kills_helper(tmp_path):
    script = tmp_path / "hanging-browser"
    marker = tmp_path / "helper-finished.txt"
    script.write_text(
        "#!/bin/sh\n"
        "( sleep 1; printf done > \"$1\" ) &\n"
        "sleep 10\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    with pytest.raises(subprocess.TimeoutExpired):
        render_mod.run_browser([str(script), str(marker)], timeout=1)
    time.sleep(1.6)
    assert not marker.exists()


def test_config_browser_path(tmp_path):
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        'browser_path = "/opt/fake/browser"\n', encoding="utf-8"
    )
    config = load_config(config_path)
    assert config.browser_path == "/opt/fake/browser"


def test_web_download_all_layouts(tmp_path, monkeypatch):
    runner, captured_argv, captured_html = _make_fake_runner()
    client, configured_seen = _make_client(tmp_path, monkeypatch, runner=runner)

    for size in ("card", "half", "full"):
        for style in ("plain", "cute"):
            for fmt in ("pdf", "png"):
                resp = client.get(
                    f"/recipes/sample-soup/print/download?format={fmt}&size={size}&style={style}"
                )
                assert resp.status_code == 200, resp.text
                if fmt == "pdf":
                    assert resp.headers["content-type"].startswith("application/pdf")
                    assert resp.content.startswith(b"%PDF-")
                else:
                    assert resp.headers["content-type"].startswith("image/png")
                    assert resp.content.startswith(b"\x89PNG\r\n\x1a\n")
                assert (
                    resp.headers["content-disposition"]
                    == f'attachment; filename="sample-soup-{size}-{style}.{fmt}"'
                )
                assert resp.headers["cache-control"] == "no-store"
                assert captured_argv[-1][0] == "/fake/browser"
                html = captured_html[-1]
                assert f"render-{fmt}" in html
                assert f"size-{size}" in html
                assert "<script" not in html
                assert "onclick" not in html
                assert '<div class="no-print"' not in html
                assert 'src="/' not in html
                assert 'href="/' not in html

    assert configured_seen == ["/configured/browser"] * 12


def test_web_download_scaled_filename(tmp_path, monkeypatch):
    runner, captured_argv, captured_html = _make_fake_runner()
    client, _configured = _make_client(tmp_path, monkeypatch, runner=runner)
    resp = client.get("/recipes/sample-soup/print/download?format=pdf&scale=2")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-disposition"] == (
        'attachment; filename="sample-soup-full-plain-scaled.pdf"'
    )
    assert "Scaled" in captured_html[-1]


def test_web_download_bad_input_before_browser_lookup(tmp_path, monkeypatch):
    runner, captured_argv, _captured_html = _make_fake_runner()
    client, configured_seen = _make_client(tmp_path, monkeypatch, runner=runner)

    assert client.get("/recipes/sample-soup/print/download").status_code == 400
    assert (
        client.get("/recipes/sample-soup/print/download?format=gif").status_code
        == 400
    )
    assert (
        client.get(
            "/recipes/sample-soup/print/download?format=pdf&size=tiny"
        ).status_code
        == 400
    )
    assert (
        client.get(
            "/recipes/sample-soup/print/download?format=pdf&style=fancy"
        ).status_code
        == 400
    )
    assert (
        client.get(
            "/recipes/sample-soup/print/download?format=pdf&scale=nope"
        ).status_code
        == 400
    )
    assert (
        client.get("/recipes/missing-recipe/print/download?format=pdf").status_code
        == 404
    )
    assert configured_seen == []
    assert captured_argv == []


def test_web_download_cross_site(tmp_path, monkeypatch):
    runner, captured_argv, _captured_html = _make_fake_runner()
    client, _configured = _make_client(tmp_path, monkeypatch, runner=runner)
    resp = client.get(
        "/recipes/sample-soup/print/download?format=pdf",
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert resp.status_code == 403
    assert captured_argv == []


def test_web_download_no_browser(tmp_path, monkeypatch):
    runner, _captured_argv, _captured_html = _make_fake_runner()
    client, _configured = _make_client(tmp_path, monkeypatch, runner=runner)

    def no_browser(configured=None, *args, **kwargs):
        raise render_mod.BrowserNotFound(
            "No browser was found. Set browser_path; the Print dialog still works."
        )

    monkeypatch.setattr(render_mod, "find_browser", no_browser)
    resp = client.get("/recipes/sample-soup/print/download?format=png")
    assert resp.status_code == 503
    assert "browser_path" in resp.text


def test_web_download_timeout(tmp_path, monkeypatch):
    runner, _captured_argv, _captured_html = _make_fake_runner(mode="timeout")
    client, _configured = _make_client(tmp_path, monkeypatch, runner=runner)
    resp = client.get("/recipes/sample-soup/print/download?format=pdf")
    assert resp.status_code == 504
    assert "did not finish" in resp.text


def test_web_download_bad_output(tmp_path, monkeypatch):
    runner, _captured_argv, _captured_html = _make_fake_runner(mode="bad")
    client, _configured = _make_client(tmp_path, monkeypatch, runner=runner)
    resp = client.get("/recipes/sample-soup/print/download?format=pdf")
    assert resp.status_code == 502


def test_print_view_download_links_and_render_mode(tmp_path, monkeypatch):
    client, _configured = _make_client(tmp_path, monkeypatch)

    resp = client.get("/recipes/sample-soup/print?size=half&style=cute&scale=2")
    assert resp.status_code == 200, resp.text
    assert (
        "/recipes/sample-soup/print/download?format=pdf&size=half&style=cute&scale=2"
        in resp.text.replace("&amp;", "&")
    )
    assert (
        "/recipes/sample-soup/print/download?format=png&size=half&style=cute&scale=2"
        in resp.text.replace("&amp;", "&")
    )
    assert "PNG shows the first page; use PDF for long recipes" in resp.text

    render_resp = client.get(
        "/recipes/sample-soup/print?size=card&style=plain&render=png"
    )
    assert render_resp.status_code == 200, render_resp.text
    assert "render-png" in render_resp.text
    assert "width: 6in" in render_resp.text
    assert "min-height: 4in" in render_resp.text
    assert '<div class="no-print"' not in render_resp.text
    assert "onclick" not in render_resp.text
    assert "<script" not in render_resp.text
    assert 'src="/' not in render_resp.text
    assert 'href="/' not in render_resp.text

    assert (
        client.get("/recipes/sample-soup/print?render=bmp").status_code == 400
    )


def test_recipe_menu_download_links(tmp_path, monkeypatch):
    client, _configured = _make_client(tmp_path, monkeypatch)
    resp = client.get("/recipes/sample-soup")
    assert resp.status_code == 200, resp.text
    assert "Download PDF" in resp.text
    assert "Download PNG" in resp.text
    assert (
        "/recipes/sample-soup/print/download?format=pdf&size=card&style=plain"
        in resp.text.replace("&amp;", "&")
    )
    assert (
        "/recipes/sample-soup/print/download?format=png&size=full&style=cute"
        in resp.text.replace("&amp;", "&")
    )


def test_serve_passes_browser_path_to_create_app(tmp_path, monkeypatch, capsys):
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        'browser_path = "/opt/fake/browser"\n', encoding="utf-8"
    )
    captured = {}

    class FakeState:
        media_dir = tmp_path / "media"

    class FakeApp:
        state = FakeState()

    def fake_create_app(db_path, **kwargs):
        captured["db_path"] = db_path
        captured.update(kwargs)
        return FakeApp()

    fake_uvicorn = types.SimpleNamespace(
        run=lambda app, host=None, port=None: captured.update(
            {"host": host, "port": port}
        )
    )
    monkeypatch.setattr("recipeinator.web.create_app", fake_create_app)
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)

    from recipeinator.cli import main

    rc = main(
        [
            "serve",
            "--config",
            str(config_path),
            "--db",
            str(tmp_path / "recipes.db"),
            "--port",
            "8765",
        ]
    )
    assert rc == 0
    assert captured["render_browser"] == "/opt/fake/browser"
    assert captured["port"] == 8765
    out = capsys.readouterr().out
    assert "PDF/PNG: no Chrome/Edge found (set browser_path)" in out
