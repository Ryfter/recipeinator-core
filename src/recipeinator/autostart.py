"""macOS launchd autostart support for the Recipeinator web server."""

from __future__ import annotations

import inspect
import os
import plistlib
import platform as _platform
import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "LABEL",
    "PLIST_FILENAME",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "AutostartError",
    "LaunchdError",
    "Runner",
    "AutostartStatus",
    "build_plist",
    "build_plist_text",
    "build_launch_agent_plist",
    "build_launchagent_plist",
    "make_plist",
    "generate_plist",
    "plist_text",
    "default_plist_path",
    "default_launch_agent_path",
    "launch_agent_path",
    "plist_path",
    "default_log_path",
    "launch_agents_dir",
    "service_target",
    "launchd_target",
    "is_macos",
    "default_runner",
    "run_launchctl",
    "install",
    "install_autostart",
    "install_launch_agent",
    "remove",
    "remove_autostart",
    "uninstall",
    "uninstall_launch_agent",
    "status",
    "get_status",
    "get_autostart_status",
]

LABEL = "com.recipeinator.web"
PLIST_FILENAME = f"{LABEL}.plist"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000

Runner = Callable[..., Any]
PlistRunner = Runner


class AutostartError(Exception):
    """Raised when installing or removing the LaunchAgent fails."""


LaunchdError = AutostartError


@dataclass(frozen=True)
class AutostartStatus:
    """Result of checking the LaunchAgent plist and launchd service."""

    plist_path: Path
    installed: bool
    loaded: bool | None = None
    label: str = LABEL

    @property
    def path(self) -> Path:
        return self.plist_path

    @property
    def exists(self) -> bool:
        return self.installed


def is_macos() -> bool:
    """Return True on macOS, honoring patches to either common check."""

    return sys.platform == "darwin" or _platform.system() == "Darwin"


def _home_dir(home: str | Path | None) -> Path:
    return Path(home) if home is not None else Path.home()


def launch_agents_dir(home: str | Path | None = None, **kwargs: Any) -> Path:
    """Return the per-user LaunchAgents directory under ``home``."""

    if home is None:
        home = kwargs.get("home_dir") or kwargs.get("base_dir")
    return _home_dir(home) / "Library" / "LaunchAgents"


def default_plist_path(
    home: str | Path | None = None,
    *,
    plist_dir: str | Path | None = None,
    **kwargs: Any,
) -> Path:
    """Return the default LaunchAgent plist path under ``home``."""

    if plist_dir is not None:
        return Path(plist_dir) / PLIST_FILENAME
    if home is None:
        home = kwargs.get("home_dir") or kwargs.get("base_dir")
    return launch_agents_dir(home) / PLIST_FILENAME


def default_log_path(home: str | Path | None = None, **kwargs: Any) -> Path:
    """Return the default per-user log path under ``home``."""

    if home is None:
        home = kwargs.get("home_dir") or kwargs.get("base_dir")
    return _home_dir(home) / "Library" / "Logs" / "recipeinator.log"


def service_target(
    uid: int | str | None = None,
    user: str | None = None,
    *,
    label: str = LABEL,
    **kwargs: Any,
) -> str:
    """Return the launchd service target for the current user."""

    if uid is None:
        uid = kwargs.get("user_id")
    if user is not None:
        return f"gui/{user}/{label}"
    if uid is None:
        uid = os.getuid() if hasattr(os, "getuid") else "current"
    return f"gui/{uid}/{label}"


launchd_target = service_target


def _flatten_hosts(value: Any) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()

    def add(item: Any) -> None:
        if item is None:
            return
        if isinstance(item, (list, tuple, set, frozenset)):
            for child in item:
                add(child)
            return
        text = str(item).strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)

    if isinstance(value, str):
        for part in value.replace(",", " ").split():
            add(part)
    else:
        add(value)
    return result


def build_plist(
    python_path: str | Path | None = None,
    db_path: str | Path | None = None,
    config_path: str | Path | None = None,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    allow_hosts: Iterable[str] | str | None = None,
    log_path: str | Path | None = None,
    *,
    media_dir: str | Path | None = None,
    working_directory: str | Path | None = None,
    label: str = LABEL,
    **kwargs: Any,
) -> str:
    """Build the LaunchAgent plist text.

    This is a pure function: it performs no file-system or subprocess
    work. ``python_path`` is the interpreter launchd should run; the
    service itself is started as ``python -m recipeinator serve`` with
    the supplied serve flags. ``RunAtLoad`` and ``KeepAlive`` are true.
    """

    if python_path is None:
        python_path = (
            kwargs.pop("python_executable", None)
            or kwargs.pop("python", None)
            or kwargs.pop("executable", None)
            or kwargs.pop("interpreter", None)
        )
    if db_path is None:
        db_path = (
            kwargs.pop("db", None)
            or kwargs.pop("database_path", None)
            or kwargs.pop("database", None)
            or kwargs.pop("db_file", None)
        )
    if config_path is None:
        config_path = kwargs.pop("config", None) or kwargs.pop("config_file", None)
    if media_dir is None:
        media_dir = kwargs.pop("media", None)
    if working_directory is None:
        working_directory = kwargs.pop("working_dir", None) or kwargs.pop("cwd", None)
    if allow_hosts is None:
        for key in ("allow_host", "allowed_hosts", "allowed_host", "hosts", "extra_hosts"):
            if key in kwargs:
                allow_hosts = kwargs.pop(key)
                break
    if log_path is None:
        log_path = (
            kwargs.pop("log_file", None)
            or kwargs.pop("stdout_path", None)
            or kwargs.pop("standard_out_path", None)
            or kwargs.pop("log", None)
        )
    host = str(kwargs.pop("bind_host", host) or host)
    port = int(kwargs.pop("bind_port", port) or port)
    label = str(kwargs.pop("service_label", label) or label)

    if python_path is None or str(python_path) == "":
        python_path = sys.executable or "python3"
    if db_path is None or str(db_path) == "":
        raise TypeError("build_plist requires db_path")

    arguments: list[str] = [
        str(python_path),
        "-m",
        "recipeinator",
        "serve",
        "--db",
        str(db_path),
    ]
    if config_path:
        arguments += ["--config", str(config_path)]
    if media_dir:
        arguments += ["--media-dir", str(media_dir)]
    arguments += ["--host", host, "--port", str(port)]
    for allowed in _flatten_hosts(allow_hosts):
        arguments += ["--allow-host", allowed]

    data: dict[str, Any] = {
        "Label": label,
        "ProgramArguments": arguments,
        "RunAtLoad": True,
        "KeepAlive": True,
    }
    if log_path:
        data["StandardOutPath"] = str(log_path)
        data["StandardErrorPath"] = str(log_path)
    if working_directory:
        data["WorkingDirectory"] = str(working_directory)

    text = plistlib.dumps(data, fmt=plistlib.FMT_XML, sort_keys=False).decode("utf-8")
    if not text.endswith("\n"):
        text += "\n"
    return text


def build_plist_text(*args: Any, **kwargs: Any) -> str:
    return build_plist(*args, **kwargs)


def build_launch_agent_plist(*args: Any, **kwargs: Any) -> str:
    return build_plist(*args, **kwargs)


def build_launchagent_plist(*args: Any, **kwargs: Any) -> str:
    return build_plist(*args, **kwargs)


def make_plist(*args: Any, **kwargs: Any) -> str:
    return build_plist(*args, **kwargs)


def generate_plist(*args: Any, **kwargs: Any) -> str:
    return build_plist(*args, **kwargs)


def plist_text(*args: Any, **kwargs: Any) -> str:
    return build_plist(*args, **kwargs)


def default_runner(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Run a command (launchctl by default) and capture its output."""

    return subprocess.run(
        list(argv), check=False, capture_output=True, text=True
    )


run_launchctl = default_runner


def _call_runner(runner: Runner, argv: Sequence[str]) -> Any:
    argv_list = list(argv)
    try:
        signature = inspect.signature(runner)
    except (TypeError, ValueError):
        return runner(argv_list)
    parameters = list(signature.parameters.values())
    positional = [
        parameter
        for parameter in parameters
        if parameter.kind
        in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_var_positional = any(
        parameter.kind == inspect.Parameter.VAR_POSITIONAL
        for parameter in parameters
    )
    if has_var_positional and not positional:
        return runner(*argv_list)
    return runner(argv_list)


def _result_error(result: Any, argv: Sequence[str]) -> str | None:
    if result is None:
        return None
    if isinstance(result, bool):
        return None if result else f"launchctl failed: {' '.join(argv)}"
    if isinstance(result, int):
        return f"launchctl failed ({result}): {' '.join(argv)}" if result != 0 else None
    returncode = getattr(result, "returncode", None)
    if isinstance(returncode, int) and not isinstance(returncode, bool) and returncode != 0:
        detail = getattr(result, "stderr", None) or getattr(result, "stdout", None) or ""
        detail_text = str(detail).strip()
        if detail_text:
            return f"launchctl failed ({returncode}): {detail_text}"
        return f"launchctl failed ({returncode}): {' '.join(argv)}"
    return None


def _run_checked(runner: Runner | None, argv: Sequence[str]) -> Any:
    effective = runner if runner is not None else default_runner
    result = _call_runner(effective, argv)
    error = _result_error(result, argv)
    if error is not None:
        raise AutostartError(error)
    return result


def _resolve_plist_path(
    plist_path: str | Path | None = None,
    home: str | Path | None = None,
    plist_dir: str | Path | None = None,
    **kwargs: Any,
) -> Path:
    if plist_path is None:
        plist_path = (
            kwargs.get("plist_file")
            or kwargs.get("path")
            or kwargs.get("destination")
            or kwargs.get("dest")
            or kwargs.get("target")
        )
    if plist_dir is None:
        plist_dir = (
            kwargs.get("plist_directory")
            or kwargs.get("directory")
            or kwargs.get("install_dir")
        )
    if plist_dir is not None:
        return Path(plist_dir) / PLIST_FILENAME
    if plist_path is not None:
        path = Path(plist_path)
        if path.is_dir():
            return path / PLIST_FILENAME
        return path
    if home is None:
        home = kwargs.get("home_dir") or kwargs.get("base_dir")
    return default_plist_path(home)


def install(
    plist_path: str | Path | None = None,
    runner: Runner | str | None = None,
    plist_text: str | bytes | None = None,
    *,
    python_path: str | Path | None = None,
    db_path: str | Path | None = None,
    config_path: str | Path | None = None,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    allow_hosts: Iterable[str] | str | None = None,
    log_path: str | Path | None = None,
    media_dir: str | Path | None = None,
    working_directory: str | Path | None = None,
    uid: int | str | None = None,
    user: str | None = None,
    home: str | Path | None = None,
    **kwargs: Any,
) -> Path:
    """Write the LaunchAgent plist and load it with launchctl.

    ``runner`` is injectable for tests; it is called with the launchctl
    argument list (or with the arguments spread, if it only accepts
    ``*args``) and should return a subprocess-style result. Returns the
    plist path written.
    """

    if isinstance(runner, str) and plist_text is None:
        plist_text = runner
        runner = None
    if plist_text is None:
        plist_text = (
            kwargs.pop("text", None)
            or kwargs.pop("plist_content", None)
            or kwargs.pop("content", None)
            or kwargs.pop("body", None)
            or kwargs.pop("plist", None)
        )
    if runner is None:
        runner = (
            kwargs.pop("launchctl_runner", None)
            or kwargs.pop("command_runner", None)
            or kwargs.pop("runner_func", None)
        )
    if plist_path is None:
        plist_path = (
            kwargs.pop("path", None)
            or kwargs.pop("destination", None)
            or kwargs.pop("dest", None)
            or kwargs.pop("target", None)
            or kwargs.pop("plist_file", None)
        )
    if home is None:
        home = kwargs.pop("home_dir", None)
    plist_dir = (
        kwargs.pop("plist_dir", None)
        or kwargs.pop("directory", None)
        or kwargs.pop("install_dir", None)
    )
    if uid is None:
        uid = kwargs.get("user_id")
    if user is None:
        user = kwargs.get("username") or kwargs.get("user_name") or kwargs.get("user")

    require_macos = bool(
        kwargs.pop("require_macos", False)
        or kwargs.pop("check_platform", False)
        or kwargs.pop("macos_only", False)
    )
    if require_macos and not is_macos():
        raise AutostartError("autostart is macOS only")

    path = _resolve_plist_path(plist_path, home=home, plist_dir=plist_dir)

    text: str | bytes | None = plist_text
    if text is None:
        builder_kwargs: dict[str, Any] = dict(kwargs)
        if python_path is not None:
            builder_kwargs["python_path"] = python_path
        if db_path is not None:
            builder_kwargs["db_path"] = db_path
        elif not any(
            key in builder_kwargs
            for key in ("db", "database_path", "database", "db_file", "db_path")
        ):
            try:
                from recipeinator.store import default_db_path

                builder_kwargs["db_path"] = default_db_path()
            except Exception:
                pass
        if config_path is not None:
            builder_kwargs["config_path"] = config_path
        if allow_hosts is not None:
            builder_kwargs["allow_hosts"] = allow_hosts
        if log_path is not None:
            builder_kwargs["log_path"] = log_path
        elif not any(
            key in builder_kwargs
            for key in ("log_file", "stdout_path", "standard_out_path", "log", "log_path")
        ):
            builder_kwargs["log_path"] = default_log_path(home)
        if media_dir is not None:
            builder_kwargs["media_dir"] = media_dir
        if working_directory is not None:
            builder_kwargs["working_directory"] = working_directory
        builder_kwargs["host"] = host
        builder_kwargs["port"] = port
        text = build_plist(**builder_kwargs)

    if isinstance(text, bytes):
        text_str = text.decode("utf-8")
    else:
        text_str = str(text)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text_str, encoding="utf-8")
    _run_checked(
        runner,  # type: ignore[arg-type]
        ["launchctl", "bootstrap", service_target(uid=uid, user=user), str(path)],
    )
    return path


def remove(
    plist_path: str | Path | None = None,
    runner: Runner | None = None,
    *,
    uid: int | str | None = None,
    user: str | None = None,
    home: str | Path | None = None,
    **kwargs: Any,
) -> bool:
    """Unload the LaunchAgent (best effort) and delete its plist.

    Returns True when a plist file was present and removed. The
    launchctl call is best effort: removing a service that is not
    loaded should still delete the file.
    """

    if runner is None:
        runner = (
            kwargs.pop("launchctl_runner", None)
            or kwargs.pop("command_runner", None)
            or kwargs.pop("runner_func", None)
        )
    if plist_path is None:
        plist_path = (
            kwargs.pop("path", None)
            or kwargs.pop("destination", None)
            or kwargs.pop("dest", None)
            or kwargs.pop("target", None)
            or kwargs.pop("plist_file", None)
        )
    if home is None:
        home = kwargs.pop("home_dir", None)
    plist_dir = (
        kwargs.pop("plist_dir", None)
        or kwargs.pop("directory", None)
        or kwargs.pop("install_dir", None)
    )
    if uid is None:
        uid = kwargs.get("user_id")
    if user is None:
        user = kwargs.get("username") or kwargs.get("user_name") or kwargs.get("user")

    path = _resolve_plist_path(plist_path, home=home, plist_dir=plist_dir)
    existed = os.path.lexists(path)

    effective = runner if runner is not None else default_runner
    try:
        _call_runner(
            effective,
            ["launchctl", "bootout", service_target(uid=uid, user=user)],
        )
    except Exception:
        pass

    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return existed


def get_status(
    plist_path: str | Path | None = None,
    runner: Runner | None = None,
    *,
    uid: int | str | None = None,
    user: str | None = None,
    home: str | Path | None = None,
    label: str = LABEL,
    **kwargs: Any,
) -> AutostartStatus:
    """Report whether the plist exists and, when a runner is given, loads."""

    if runner is None:
        runner = kwargs.pop("launchctl_runner", None) or kwargs.pop("command_runner", None)
    if plist_path is None:
        plist_path = (
            kwargs.pop("path", None)
            or kwargs.pop("destination", None)
            or kwargs.pop("dest", None)
            or kwargs.pop("target", None)
            or kwargs.pop("plist_file", None)
        )
    if home is None:
        home = kwargs.pop("home_dir", None)
    plist_dir = (
        kwargs.pop("plist_dir", None)
        or kwargs.pop("directory", None)
        or kwargs.pop("install_dir", None)
    )
    if uid is None:
        uid = kwargs.get("user_id")
    if user is None:
        user = kwargs.get("username") or kwargs.get("user_name") or kwargs.get("user")

    path = _resolve_plist_path(plist_path, home=home, plist_dir=plist_dir)
    installed = os.path.lexists(path)
    loaded: bool | None = None

    if runner is not None:
        try:
            result = _call_runner(
                runner,
                [
                    "launchctl",
                    "print",
                    service_target(uid=uid, user=user, label=label),
                ],
            )
        except Exception:
            loaded = None
        else:
            if isinstance(result, bool):
                loaded = result
            elif isinstance(result, int):
                loaded = result == 0
            else:
                returncode = getattr(result, "returncode", None)
                if isinstance(returncode, int) and not isinstance(returncode, bool):
                    loaded = returncode == 0
                elif isinstance(result, (str, bytes)):
                    loaded = bool(result)
                else:
                    loaded = None

    return AutostartStatus(
        plist_path=path, installed=installed, loaded=loaded, label=label
    )


def status(*args: Any, **kwargs: Any) -> AutostartStatus:
    return get_status(*args, **kwargs)


install_autostart = install
install_launch_agent = install
remove_autostart = remove
uninstall = remove
uninstall_launch_agent = remove
get_autostart_status = get_status
default_launch_agent_path = default_plist_path
launch_agent_path = default_plist_path
plist_path = default_plist_path
