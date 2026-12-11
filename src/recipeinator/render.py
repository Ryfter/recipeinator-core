"""Render print-view HTML to PDF or PNG bytes with an installed browser.

This module locates and runs a browser that is already installed.  It
builds an argument list, writes the HTML to a temporary file, runs the
browser with a fresh temporary profile, and returns the file bytes.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "BROWSER_ENV",
    "FORMATS",
    "PAGE_SIZES_IN",
    "CSS_PX_PER_IN",
    "DEFAULT_TIMEOUT",
    "MAX_OUTPUT_BYTES",
    "RenderError",
    "BrowserNotFound",
    "RenderTimeout",
    "RunResult",
    "Runner",
    "candidate_browser_paths",
    "find_browser",
    "build_command",
    "run_browser",
    "render_html",
]

BROWSER_ENV = "RECIPEINATOR_BROWSER"
FORMATS = ("pdf", "png")
PAGE_SIZES_IN: dict[str, tuple[float, float]] = {
    "card": (6.0, 4.0),
    "card58": (8.0, 5.0),
    "half": (5.5, 8.5),
    "full": (8.5, 11.0),
    "a4": (8.27, 11.69),
}
CSS_PX_PER_IN = 96
DEFAULT_TIMEOUT = 60.0
MAX_OUTPUT_BYTES = 50 * 1024 * 1024


class RenderError(RuntimeError):
    """A rendering failure whose message is safe to show the user."""


class BrowserNotFound(RenderError):
    pass


class RenderTimeout(RenderError):
    pass


@dataclass(frozen=True)
class RunResult:
    returncode: int
    stderr: str


Runner = Callable[[Sequence[str], float], RunResult]

_LINUX_CANDIDATES = (
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/microsoft-edge",
    "/usr/bin/microsoft-edge-stable",
    "/snap/bin/chromium",
)

_WHICH_NAMES = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
    "microsoft-edge-stable",
    "chrome",
    "msedge",
)


def _is_executable_file(path: str | Path) -> bool:
    try:
        return os.path.isfile(path) and os.access(path, os.X_OK)
    except (OSError, ValueError):
        return False


def _env_case_insensitive(
    environ: Mapping[str, str], key: str
) -> str | None:
    try:
        exact = environ.get(key)
    except AttributeError:
        exact = None
    if exact:
        return str(exact)
    lowered = key.lower()
    try:
        items = environ.items()
    except AttributeError:
        return None
    for item_key, item_value in items:
        if str(item_key).lower() == lowered and item_value:
            return str(item_value)
    return None


def candidate_browser_paths(
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    home: str | None = None,
) -> list[str]:
    plat = sys.platform if platform is None else str(platform)
    env: Mapping[str, str] = os.environ if environ is None else environ

    if plat == "darwin":
        resolved_home: str | None = None
        if home is not None:
            resolved_home = str(home) or None
        else:
            env_home = None
            try:
                env_home = env.get("HOME")
            except AttributeError:
                env_home = None
            if env_home:
                resolved_home = str(env_home)
            else:
                expanded = os.path.expanduser("~")
                if expanded and expanded != "~":
                    resolved_home = expanded
                else:
                    try:
                        resolved_home = str(Path.home())
                    except Exception:
                        resolved_home = None
        bases = ["/Applications"]
        if resolved_home:
            bases.append(posixpath.join(resolved_home, "Applications"))
        suffixes = (
            ("Google Chrome.app", "Contents", "MacOS", "Google Chrome"),
            ("Chromium.app", "Contents", "MacOS", "Chromium"),
            ("Microsoft Edge.app", "Contents", "MacOS", "Microsoft Edge"),
        )
        return [
            posixpath.join(base, *suffix)
            for base in bases
            for suffix in suffixes
        ]

    if plat == "win32" or plat.startswith("win"):
        bases = []
        for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            value = _env_case_insensitive(env, key)
            if value:
                bases.append(value)
        suffixes = (
            ("Google", "Chrome", "Application", "chrome.exe"),
            ("Chromium", "Application", "chrome.exe"),
            ("Microsoft", "Edge", "Application", "msedge.exe"),
        )
        return [
            ntpath.join(base, *suffix)
            for base in bases
            for suffix in suffixes
        ]

    return list(_LINUX_CANDIDATES)


def find_browser(
    configured: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    platform: str | None = None,
    exists: Callable[[str], bool] | None = None,
    which: Callable[[str], str | None] | None = None,
) -> Path:
    env: Mapping[str, str] = os.environ if environ is None else environ
    plat = sys.platform if platform is None else str(platform)

    chosen: str | Path | None = None
    if configured is not None and str(configured) != "":
        chosen = configured
    else:
        env_value = None
        try:
            env_value = env.get(BROWSER_ENV)
        except AttributeError:
            try:
                env_value = env[BROWSER_ENV]
            except Exception:
                env_value = None
        if env_value is not None and str(env_value) != "":
            chosen = env_value

    if chosen is not None:
        chosen_path = Path(chosen)
        if not chosen_path.is_absolute():
            raise BrowserNotFound(
                f"browser_path setting ({BROWSER_ENV}) must be an absolute "
                f"path: {chosen_path}"
            )
        resolved = chosen_path
        if resolved.name.endswith(".app"):
            bundle_name = resolved.name[:-4]
            resolved = resolved / "Contents" / "MacOS" / bundle_name
        if _is_executable_file(resolved):
            return resolved
        if exists is not None:
            try:
                if exists(str(resolved)):
                    return resolved
            except Exception:
                pass
        raise BrowserNotFound(
            f"browser_path does not point to an existing executable "
            f"browser: {resolved} (configured: {chosen_path}; set "
            f"browser_path or {BROWSER_ENV} to an absolute browser path)"
        )

    checker = exists if exists is not None else _is_executable_file
    candidates = candidate_browser_paths(plat, env)
    for entry in candidates or []:
        entry_str = str(entry)
        try:
            found = checker(entry_str)
        except Exception:
            found = False
        if found:
            return Path(entry_str)

    which_fn = which if which is not None else shutil.which
    for name in _WHICH_NAMES:
        try:
            found_path = which_fn(name)
        except Exception:
            found_path = None
        if found_path:
            return Path(found_path)

    raise BrowserNotFound(
        "No Chrome, Chromium, or Edge browser was found. Set browser_path "
        f"in config or {BROWSER_ENV} to a browser executable; the print "
        "view's Print dialog still works."
    )


def build_command(
    browser: str | Path,
    *,
    fmt: str,
    size: str,
    input_url: str,
    output_path: Path,
    profile_dir: Path,
    scale: int = 2,
) -> list[str]:
    if fmt not in FORMATS:
        raise ValueError(f"unknown render format: {fmt!r}")
    if size not in PAGE_SIZES_IN:
        raise ValueError(f"unknown page size: {size!r}")

    command = [
        str(browser),
        "--headless",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-background-networking",
        "--disable-sync",
        "--disable-component-update",
        "--disable-gpu",
        "--mute-audio",
        "--host-resolver-rules=MAP * ~NOTFOUND",
    ]

    if fmt == "pdf":
        command.append(f"--print-to-pdf={output_path}")
        command.append("--no-pdf-header-footer")
    else:
        width_in, height_in = PAGE_SIZES_IN[size]
        width_px = int(round(width_in * CSS_PX_PER_IN))
        height_px = int(round(height_in * CSS_PX_PER_IN))
        command.append(f"--screenshot={output_path}")
        command.append(f"--window-size={width_px},{height_px}")
        command.append(f"--force-device-scale-factor={scale}")
        command.append("--hide-scrollbars")
        command.append("--default-background-color=ffffffff")

    command.append(str(input_url))
    return command


def run_browser(argv: Sequence[str], timeout: float) -> RunResult:
    argv_list = list(argv)
    is_windows = sys.platform.startswith("win")
    if is_windows:
        creationflags = getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        ) | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        proc = subprocess.Popen(
            argv_list,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            close_fds=True,
            creationflags=creationflags,
        )
    else:
        proc = subprocess.Popen(
            argv_list,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            close_fds=True,
            start_new_session=True,
        )

    try:
        _stdout, stderr_bytes = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        if is_windows:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                subprocess.run(
                    [
                        "taskkill",
                        "/F",
                        "/T",
                        "/PID",
                        str(proc.pid),
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    check=False,
                )
            except Exception:
                pass
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        try:
            proc.communicate()
        except Exception:
            pass
        raise exc

    if stderr_bytes is None:
        stderr_text = ""
    elif isinstance(stderr_bytes, str):
        stderr_text = stderr_bytes
    else:
        stderr_text = bytes(stderr_bytes).decode("utf-8", "replace")
    stderr_text = stderr_text[-4000:]
    return RunResult(returncode=proc.returncode, stderr=stderr_text)


def render_html(
    html: str,
    *,
    fmt: str,
    size: str,
    browser: str | Path,
    timeout: float = DEFAULT_TIMEOUT,
    runner: Runner | None = None,
) -> bytes:
    if fmt not in FORMATS:
        raise ValueError(f"unknown render format: {fmt!r}")
    if size not in PAGE_SIZES_IN:
        raise ValueError(f"unknown page size: {size!r}")

    runner_fn = run_browser if runner is None else runner
    max_output_bytes = MAX_OUTPUT_BYTES

    with tempfile.TemporaryDirectory(prefix="recipeinator-render-") as temp_dir:
        root = Path(temp_dir)
        page_path = root / "page.html"
        if isinstance(html, (bytes, bytearray)):
            page_path.write_bytes(bytes(html))
        else:
            page_path.write_text(str(html), encoding="utf-8")
        output_path = root / ("out.pdf" if fmt == "pdf" else "out.png")
        profile_dir = root / "profile"
        profile_dir.mkdir(parents=True, exist_ok=True)

        argv = build_command(
            browser,
            fmt=fmt,
            size=size,
            input_url=page_path.as_uri(),
            output_path=output_path,
            profile_dir=profile_dir,
        )

        try:
            result = runner_fn(argv, timeout)
        except subprocess.TimeoutExpired as exc:
            raise RenderTimeout(
                f"The browser did not finish within {timeout:g} seconds."
            ) from exc
        except OSError as exc:
            raise RenderError(f"Could not start the browser: {exc}") from exc

        returncode = 0 if result is None else getattr(result, "returncode", 0)

        if not output_path.is_file():
            raise RenderError(
                "The browser did not produce an output file "
                f"(exit code {returncode})."
            )
        data = output_path.read_bytes()
        if not data:
            raise RenderError(
                "The browser produced an empty output file "
                f"(exit code {returncode})."
            )
        if len(data) > max_output_bytes:
            raise RenderError(
                "The browser output is too large "
                f"(exit code {returncode})."
            )
        if fmt == "pdf":
            if not data.startswith(b"%PDF-"):
                raise RenderError(
                    "The browser output is not a PDF file "
                    f"(exit code {returncode})."
                )
        else:
            if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                raise RenderError(
                    "The browser output is not a PNG file "
                    f"(exit code {returncode})."
                )
        return data
