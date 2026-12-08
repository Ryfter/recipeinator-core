"""Tests for the macOS launchd autostart parcel."""

from __future__ import annotations

import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

from recipeinator import autostart
from recipeinator.cli import main


class FakeRunner:
    """Record launchctl argv instead of running the real command."""

    def __init__(self, returncode: int = 0) -> None:
        self.returncode = returncode
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        recorded = list(argv)
        self.calls.append(recorded)
        return subprocess.CompletedProcess(
            recorded,
            self.returncode,
            stdout="",
            stderr="launchctl failed" if self.returncode else "",
        )


def _sample(tmp_path: Path) -> dict:
    return {
        "python_path": tmp_path / "bin" / "python",
        "db_path": tmp_path / "data" / "recipes.db",
        "config_path": tmp_path / "config.toml",
        "host": "127.0.0.1",
        "port": 8765,
        "allow_hosts": ["example.test", "host.invalid"],
        "log_path": tmp_path / "logs" / "recipeinator.log",
    }


def _plist_path_from(home: Path) -> Path:
    return home / "Library" / "LaunchAgents" / "com.recipeinator.web.plist"


def test_build_plist_contains_serve_flags_and_launchd_keys(tmp_path):
    sample = _sample(tmp_path)

    text = autostart.build_plist(**sample)

    data = plistlib.loads(text.encode("utf-8"))
    assert data["Label"] == "com.recipeinator.web"
    assert data["RunAtLoad"] is True
    assert data["KeepAlive"] is True
    assert data["ProgramArguments"] == [
        str(sample["python_path"]),
        "-m",
        "recipeinator",
        "serve",
        "--db",
        str(sample["db_path"]),
        "--config",
        str(sample["config_path"]),
        "--host",
        "127.0.0.1",
        "--port",
        "8765",
        "--allow-host",
        "example.test",
        "--allow-host",
        "host.invalid",
    ]
    assert data["StandardOutPath"] == str(sample["log_path"])
    assert data["StandardErrorPath"] == str(sample["log_path"])
    assert text.endswith("\n")


def test_build_plist_omits_config_and_log_when_not_given(tmp_path):
    text = autostart.build_plist(
        python_path=tmp_path / "python",
        db_path=tmp_path / "recipes.db",
    )

    data = plistlib.loads(text.encode("utf-8"))
    assert data["RunAtLoad"] is True
    assert data["KeepAlive"] is True
    assert "--config" not in data["ProgramArguments"]
    assert "--allow-host" not in data["ProgramArguments"]
    assert "StandardOutPath" not in data
    assert "StandardErrorPath" not in data


def test_install_writes_plist_and_bootstraps(tmp_path):
    sample = _sample(tmp_path)
    plist_path = _plist_path_from(tmp_path / "home")
    fake = FakeRunner()

    installed = autostart.install(
        plist_path=plist_path, runner=fake, uid=501, **sample
    )

    assert installed == plist_path
    data = plistlib.loads(plist_path.read_text(encoding="utf-8").encode("utf-8"))
    assert data["Label"] == "com.recipeinator.web"
    assert data["ProgramArguments"][0] == str(sample["python_path"])
    assert fake.calls == [
        [
            "launchctl",
            "bootstrap",
            "gui/501/com.recipeinator.web",
            str(plist_path),
        ]
    ]


def test_install_raises_when_launchctl_fails(tmp_path):
    plist_path = _plist_path_from(tmp_path / "home")
    fake = FakeRunner(returncode=1)

    with pytest.raises(autostart.AutostartError):
        autostart.install(
            plist_path=plist_path, runner=fake, uid=501, **_sample(tmp_path)
        )

    assert fake.calls[0][:2] == ["launchctl", "bootstrap"]


def test_remove_deletes_plist_and_boots_out(tmp_path):
    plist_path = _plist_path_from(tmp_path / "home")
    plist_path.parent.mkdir(parents=True)
    plist_path.write_text("old plist", encoding="utf-8")
    fake = FakeRunner()

    removed = autostart.remove(plist_path=plist_path, runner=fake, uid=501)

    assert removed is True
    assert not plist_path.exists()
    assert fake.calls == [["launchctl", "bootout", "gui/501/com.recipeinator.web"]]


def test_status_reports_installed_and_loaded(tmp_path):
    plist_path = _plist_path_from(tmp_path / "home")
    plist_path.parent.mkdir(parents=True)
    plist_path.write_text("plist", encoding="utf-8")
    fake = FakeRunner()

    result = autostart.get_status(plist_path=plist_path, runner=fake, uid=501)

    assert result.installed is True
    assert result.loaded is True
    assert result.plist_path == plist_path
    assert fake.calls == [["launchctl", "print", "gui/501/com.recipeinator.web"]]


def test_cli_install_dry_run_prints_plist_and_writes_nothing(
    tmp_path, monkeypatch, capsys
):
    home = tmp_path / "home"
    sample = _sample(tmp_path)
    fake = FakeRunner()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(autostart, "default_runner", fake)

    result = main(
        [
            "autostart",
            "install",
            "--dry-run",
            "--python-path",
            str(sample["python_path"]),
            "--db",
            str(sample["db_path"]),
            "--config",
            str(sample["config_path"]),
            "--host",
            "127.0.0.1",
            "--port",
            "8765",
            "--allow-host",
            "example.test",
            "host.invalid",
            "--log-path",
            str(sample["log_path"]),
        ]
    )

    out = capsys.readouterr().out
    data = plistlib.loads(out.encode("utf-8"))
    assert result == 0
    assert data["Label"] == "com.recipeinator.web"
    assert data["KeepAlive"] is True
    assert data["RunAtLoad"] is True
    assert "8765" in data["ProgramArguments"]
    assert "example.test" in data["ProgramArguments"]
    assert fake.calls == []
    assert not _plist_path_from(home).exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["autostart", "install"],
        ["autostart", "remove"],
        ["autostart", "status"],
    ],
)
def test_cli_non_macos_exits_2(tmp_path, monkeypatch, capsys, argv):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(autostart, "is_macos", lambda: False)

    result = main(argv)

    captured = capsys.readouterr()
    assert result == 2
    assert "macOS only" in captured.err


def test_cli_install_status_remove_with_fake_runner(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    sample = _sample(tmp_path)
    fake = FakeRunner()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(autostart, "default_runner", fake)

    install_argv = [
        "autostart",
        "install",
        "--python-path",
        str(sample["python_path"]),
        "--db",
        str(sample["db_path"]),
        "--config",
        str(sample["config_path"]),
        "--host",
        "127.0.0.1",
        "--port",
        "8765",
        "--allow-host",
        "example.test",
        "--log-path",
        str(sample["log_path"]),
    ]
    assert main(install_argv) == 0
    plist_path = _plist_path_from(home)
    assert plist_path.is_file()
    assert fake.calls[0][0] == "launchctl"
    assert fake.calls[0][1] == "bootstrap"
    capsys.readouterr()

    assert main(["autostart", "status"]) == 0
    status_out = capsys.readouterr().out
    assert "Installed: yes" in status_out
    assert "Loaded: yes" in status_out

    assert main(["autostart", "remove"]) == 0
    remove_out = capsys.readouterr().out
    assert "Removed:" in remove_out
    assert not plist_path.exists()
    assert fake.calls[-1][1] == "bootout"
