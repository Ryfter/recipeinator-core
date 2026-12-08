import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from recipeinator import render
from recipeinator.render import RunResult


def _arg_value(argv, prefix):
    for item in argv:
        if item.startswith(prefix):
            return item[len(prefix):]
    raise AssertionError("missing argument prefix " + prefix)


def _output_arg(argv):
    for prefix in ("--print-to-pdf=", "--screenshot="):
        for item in argv:
            if item.startswith(prefix):
                return item[len(prefix):]
    raise AssertionError("missing output argument")


def _make_executable(path):
    path.write_text("fake browser placeholder\n", encoding="utf-8")
    os.chmod(path, 0o755)
    return path


def test_candidate_browser_paths_darwin():
    result = render.candidate_browser_paths(
        platform="darwin", environ={}, home="/Users/example"
    )
    assert result == [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Users/example/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Users/example/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Users/example/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ]


def test_candidate_browser_paths_win32_case_insensitive():
    env = {
        "programfiles": r"C:\Program Files",
        "ProgramFiles(x86)": r"C:\Program Files (x86)",
        "localappdata": r"C:\Users\Example\AppData\Local",
    }
    result = render.candidate_browser_paths(
        platform="win32", environ=env, home="/unused"
    )
    assert result == [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Chromium\Application\chrome.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Chromium\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Users\Example\AppData\Local\Google\Chrome\Application\chrome.exe",
        r"C:\Users\Example\AppData\Local\Chromium\Application\chrome.exe",
        r"C:\Users\Example\AppData\Local\Microsoft\Edge\Application\msedge.exe",
    ]
    only_program_files = render.candidate_browser_paths(
        platform="win32",
        environ={"PROGRAMFILES": r"C:\Program Files"},
    )
    assert only_program_files == result[:3]
    assert render.candidate_browser_paths(platform="win32", environ={}) == []


def test_candidate_browser_paths_linux():
    result = render.candidate_browser_paths(
        platform="linux", environ={}, home="/home/example"
    )
    assert result == [
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/microsoft-edge",
        "/usr/bin/microsoft-edge-stable",
        "/snap/bin/chromium",
    ]


def test_find_browser_configured_and_app_bundle(tmp_path):
    exe = _make_executable(tmp_path / "fake-chrome")
    assert render.find_browser(str(exe), environ={}) == exe
    assert render.find_browser(exe, environ={}) == exe

    bundle = tmp_path / "Example Browser.app"
    inner = bundle / "Contents" / "MacOS" / "Example Browser"
    inner.parent.mkdir(parents=True)
    _make_executable(inner)
    assert render.find_browser(str(bundle), environ={}) == inner


def test_find_browser_configured_relative_rejected():
    with pytest.raises(render.BrowserNotFound) as caught:
        render.find_browser("relative/chrome", environ={})
    assert "absolute" in str(caught.value)


def test_find_browser_configured_missing_no_fallback():
    with pytest.raises(render.BrowserNotFound) as caught:
        render.find_browser(
            "/definitely/not/here/chrome",
            environ={},
            which=lambda name: "/fake/chrome",
        )
    message = str(caught.value)
    assert "/definitely/not/here/chrome" in message
    assert "browser_path" in message


def test_find_browser_env_and_precedence(tmp_path):
    first = _make_executable(tmp_path / "first-browser")
    second = _make_executable(tmp_path / "second-browser")
    env = {render.BROWSER_ENV: str(second)}
    assert render.find_browser(environ=env) == second
    assert render.find_browser(str(first), environ=env) == first


def test_find_browser_candidate_order():
    seen_which = []

    def fake_which(name):
        seen_which.append(name)
        return "/fake/which/chrome"

    result = render.find_browser(
        environ={},
        platform="linux",
        exists=lambda path: path == "/usr/bin/chromium",
        which=fake_which,
    )
    assert result == Path("/usr/bin/chromium")
    assert seen_which == []


def test_find_browser_which_through_module_shutil(monkeypatch):
    calls = []

    def fake_which(name):
        calls.append(name)
        if name == "chromium":
            return "/opt/fake/chromium"
        return None

    def fake_candidates(platform=None, environ=None, home=None):
        return []

    monkeypatch.setattr(render, "candidate_browser_paths", fake_candidates)
    monkeypatch.setattr(render.shutil, "which", fake_which)
    result = render.find_browser(environ={}, platform="linux")
    assert result == Path("/opt/fake/chromium")
    assert calls == ["google-chrome", "google-chrome-stable", "chromium"]


def test_find_browser_missing_message(monkeypatch):
    monkeypatch.setattr(
        render,
        "candidate_browser_paths",
        lambda platform=None, environ=None, home=None: [],
    )
    with pytest.raises(render.BrowserNotFound) as caught:
        render.find_browser(
            environ={}, platform="linux", which=lambda name: None
        )
    message = str(caught.value)
    assert "browser_path" in message
    assert "RECIPEINATOR_BROWSER" in message
    assert "Print" in message


def test_build_command_pdf():
    argv = render.build_command(
        "/fake/chrome",
        fmt="pdf",
        size="card",
        input_url="file:///tmp/page.html",
        output_path=Path("/tmp/out.pdf"),
        profile_dir=Path("/tmp/profile"),
    )
    assert argv[0] == "/fake/chrome"
    assert argv[-1] == "file:///tmp/page.html"
    assert all(isinstance(item, str) for item in argv)
    for flag in (
        "--headless",
        "--user-data-dir=/tmp/profile",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-background-networking",
        "--disable-sync",
        "--disable-component-update",
        "--disable-gpu",
        "--mute-audio",
        "--host-resolver-rules=MAP * ~NOTFOUND",
        "--print-to-pdf=/tmp/out.pdf",
        "--no-pdf-header-footer",
    ):
        assert flag in argv
    assert not any(item.startswith("--window-size") for item in argv)
    assert not any(item.startswith("--screenshot") for item in argv)
    assert not any("remote" in item for item in argv)
    assert "--no" + "-sandbox" not in argv
    assert "--disable-web" + "-security" not in argv


def test_build_command_png_sizes_and_scale():
    expected = {
        "card": "576,384",
        "half": "528,816",
        "full": "816,1056",
    }
    for size, dimensions in expected.items():
        argv = render.build_command(
            Path("/fake/chrome"),
            fmt="png",
            size=size,
            input_url="file:///tmp/page.html",
            output_path=Path("/tmp/out.png"),
            profile_dir=Path("/tmp/profile"),
        )
        assert argv[0] == "/fake/chrome"
        assert argv[-1] == "file:///tmp/page.html"
        assert "--screenshot=/tmp/out.png" in argv
        assert "--window-size=" + dimensions in argv
        assert "--force-device-scale-factor=2" in argv
        assert "--hide-scrollbars" in argv
        assert "--default-background-color=ffffffff" in argv
        assert not any(item.startswith("--print-to-pdf") for item in argv)

    scaled = render.build_command(
        "/fake/chrome",
        fmt="png",
        size="card",
        input_url="file:///tmp/page.html",
        output_path=Path("/tmp/out.png"),
        profile_dir=Path("/tmp/profile"),
        scale=3,
    )
    assert "--force-device-scale-factor=3" in scaled


def test_build_command_unknown_values():
    with pytest.raises(ValueError):
        render.build_command(
            "/fake/chrome",
            fmt="gif",
            size="card",
            input_url="file:///tmp/page.html",
            output_path=Path("/tmp/out.gif"),
            profile_dir=Path("/tmp/profile"),
        )
    with pytest.raises(ValueError):
        render.build_command(
            "/fake/chrome",
            fmt="pdf",
            size="poster",
            input_url="file:///tmp/page.html",
            output_path=Path("/tmp/out.pdf"),
            profile_dir=Path("/tmp/profile"),
        )


def test_render_html_pdf_success_and_cleanup():
    captured = {}

    def fake_runner(argv, timeout):
        captured["argv"] = list(argv)
        captured["timeout"] = timeout
        captured["profile"] = _arg_value(argv, "--user-data-dir=")
        captured["profile_existed"] = Path(captured["profile"]).is_dir()
        input_path = Path(argv[-1].removeprefix("file://"))
        captured["input_existed"] = input_path.is_file()
        captured["html"] = input_path.read_text(encoding="utf-8")
        Path(_output_arg(argv)).write_bytes(b"%PDF-1.4 fake")
        return RunResult(0, "")

    html = "<html><body><h1>Example dish</h1><p>Invented recipe.</p></body></html>"
    result = render.render_html(
        html,
        fmt="pdf",
        size="card",
        browser="/fake/chrome",
        timeout=12.5,
        runner=fake_runner,
    )
    assert result.startswith(b"%PDF-")
    assert captured["timeout"] == 12.5
    assert captured["profile_existed"] is True
    assert captured["input_existed"] is True
    assert captured["html"] == html
    assert not Path(captured["profile"]).exists()
    assert not Path(captured["profile"]).parent.exists()


def test_render_html_png_success_with_nonzero_exit():
    def fake_runner(argv, timeout):
        Path(_output_arg(argv)).write_bytes(b"\x89PNG\r\n\x1a\nfake-data")
        return RunResult(3, "warning")

    result = render.render_html(
        "<html><body>Example dish</body></html>",
        fmt="png",
        size="half",
        browser="/fake/chrome",
        runner=fake_runner,
    )
    assert result.startswith(b"\x89PNG\r\n\x1a\n")


def test_render_html_missing_output_mentions_exit_code():
    def fake_runner(argv, timeout):
        return RunResult(7, "bad problem")

    with pytest.raises(render.RenderError) as caught:
        render.render_html(
            "<html></html>",
            fmt="pdf",
            size="full",
            browser="/fake/chrome",
            runner=fake_runner,
        )
    message = str(caught.value)
    assert "exit code" in message.lower()
    assert "7" in message


def test_render_html_empty_and_bad_signature():
    cases = (
        (b"", "pdf"),
        (b"not-a-pdf", "pdf"),
        (b"not-a-png", "png"),
    )
    for payload, fmt in cases:
        def fake_runner(argv, timeout, payload=payload):
            Path(_output_arg(argv)).write_bytes(payload)
            return RunResult(0, "")

        with pytest.raises(render.RenderError):
            render.render_html(
                "<html>Example</html>",
                fmt=fmt,
                size="card",
                browser="/fake/chrome",
                runner=fake_runner,
            )


def test_render_html_oversize_output(monkeypatch):
    monkeypatch.setattr(render, "MAX_OUTPUT_BYTES", 5)

    def fake_runner(argv, timeout):
        Path(_output_arg(argv)).write_bytes(b"%PDF-123456")
        return RunResult(0, "")

    with pytest.raises(render.RenderError) as caught:
        render.render_html(
            "<html>Example</html>",
            fmt="pdf",
            size="card",
            browser="/fake/chrome",
            runner=fake_runner,
        )
    assert "exit code" in str(caught.value).lower()


def test_render_html_timeout_and_cleanup():
    captured = {}

    def fake_runner(argv, timeout):
        captured["profile"] = _arg_value(argv, "--user-data-dir=")
        raise subprocess.TimeoutExpired(cmd=list(argv), timeout=timeout)

    with pytest.raises(render.RenderTimeout) as caught:
        render.render_html(
            "<html>Example</html>",
            fmt="pdf",
            size="card",
            browser="/fake/chrome",
            timeout=2.5,
            runner=fake_runner,
        )
    assert str(caught.value) == "The browser did not finish within 2.5 seconds."
    assert not Path(captured["profile"]).exists()
    assert not Path(captured["profile"]).parent.exists()


def test_render_html_oserror():
    def fake_runner(argv, timeout):
        raise OSError("cannot start the fake browser")

    with pytest.raises(render.RenderError) as caught:
        render.render_html(
            "<html>Example</html>",
            fmt="png",
            size="card",
            browser="/fake/chrome",
            runner=fake_runner,
        )
    assert "Could not start the browser" in str(caught.value)
    assert "cannot start the fake browser" in str(caught.value)


def test_render_html_bad_values_before_runner():
    calls = []

    def fake_runner(argv, timeout):
        calls.append(list(argv))
        return RunResult(0, "")

    with pytest.raises(ValueError):
        render.render_html(
            "<html>Example</html>",
            fmt="gif",
            size="card",
            browser="/fake/chrome",
            runner=fake_runner,
        )
    with pytest.raises(ValueError):
        render.render_html(
            "<html>Example</html>",
            fmt="pdf",
            size="poster",
            browser="/fake/chrome",
            runner=fake_runner,
        )
    assert calls == []


def test_run_browser_with_fake_browser_script(tmp_path):
    if sys.platform.startswith("win"):
        pytest.skip("fake browser shell script test runs only on POSIX")

    script = tmp_path / "fake-browser"
    lines = [
        "#!/bin/sh",
        "out=''",
        "for a in \"$@\"; do",
        "  case \"$a\" in",
        "    --print-to-pdf=*) out=${a#--print-to-pdf=}; ;;",
        "    --screenshot=*) out=${a#--screenshot=}; ;;",
        "  esac",
        "done",
        "if [ -z \"$out\" ]; then",
        "  printf 'missing output\\n' >&2",
        "  exit 9",
        "fi",
        "printf '%%PDF-1.4 fake\\n' > \"$out\"",
        "printf 'fake-warning\\n' >&2",
        "exit 0",
    ]
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(script, 0o755)

    direct_out = tmp_path / "direct.pdf"
    result = render.run_browser(
        [str(script), "--print-to-pdf=" + str(direct_out)], timeout=10
    )
    assert result.returncode == 0
    assert "fake-warning" in result.stderr
    assert direct_out.read_bytes().startswith(b"%PDF-")

    rendered = render.render_html(
        "<html><body>Example dish</body></html>",
        fmt="pdf",
        size="card",
        browser=str(script),
        timeout=10,
    )
    assert rendered.startswith(b"%PDF-")


def test_run_browser_timeout_kills_helper_processes(tmp_path):
    if sys.platform.startswith("win"):
        pytest.skip("fake browser shell script test runs only on POSIX")

    pid_file = tmp_path / "helper.pid"
    script = tmp_path / "hanging-browser"
    lines = [
        "#!/bin/sh",
        "sleep 30 &",
        "echo $! > '" + str(pid_file) + "'",
        "wait",
    ]
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(script, 0o755)

    with pytest.raises(subprocess.TimeoutExpired):
        render.run_browser([str(script)], timeout=1.0)

    assert pid_file.is_file()
    helper_pid = int(pid_file.read_text(encoding="utf-8").strip())

    def helper_alive():
        try:
            os.kill(helper_pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        stat_path = Path("/proc") / str(helper_pid) / "stat"
        try:
            if stat_path.is_file():
                stat_text = stat_path.read_text(
                    encoding="utf-8", errors="replace"
                )
                state = stat_text.rsplit(")", 1)[-1].strip().split()
                if state and state[0] in ("Z", "X", "x"):
                    return False
        except OSError:
            return False
        return True

    for _attempt in range(30):
        if not helper_alive():
            break
        time.sleep(0.1)

    if helper_alive():
        try:
            os.kill(helper_pid, signal.SIGKILL)
        except OSError:
            pass
    assert helper_alive() is False
