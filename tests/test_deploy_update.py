import os
import pwd
import runpy
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

UPDATE = Path(__file__).resolve().parents[1] / "deploy/update.sh"


@pytest.mark.skipif(not shutil.which("bash"), reason="Bash required")
def test_install_renders_service_units_for_the_current_account(tmp_path):
    venv = tmp_path / "custom % venv"
    config = tmp_path / "config with spaces"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").touch()
    python = venv / "bin/python"
    python.write_text(
        f'#!/bin/sh\ncase "$1" in -c|-m) exit 0 ;; esac\nexec {shlex.quote(sys.executable)} "$@"\n'
    )
    python.chmod(0o755)
    installer = UPDATE.with_name("install.sh")
    layout = installer.parents[1] / "layouts/voron-v0.toml"
    args = [
        "bash",
        installer,
        "--render-services",
        "--layout",
        layout,
        "--device",
        "neopixel daylight",
        "--device",
        "neopixel displayStatus",
        venv,
    ]
    env = {**os.environ, "XDG_CONFIG_HOME": str(config)}

    subprocess.run(args, cwd=tmp_path, env=env, check=True)
    output = config / "prism/systemd"
    lighting = output / "prism.service"
    web = output / "prism-web.service"
    account = pwd.getpwuid(os.getuid()).pw_name
    assert f"User={account}\n" in lighting.read_text()
    assert f'--layout "{layout}"' in lighting.read_text()
    assert '--device "neopixel daylight" --device "neopixel displayStatus"' in lighting.read_text()
    assert "--apply" not in lighting.read_text()
    assert f"EnvironmentFile=-{config}/prism/moonraker.env\n" in web.read_text()
    assert 'custom %% venv/bin/python" -m prism.web' in web.read_text()
    assert str(installer.parents[1] / "layouts/voron-v0.toml") in web.read_text()
    lighting.write_text("printer-specific settings\n")
    subprocess.run(args, cwd=tmp_path, env=env, check=True)
    assert lighting.read_text() == "printer-specific settings\n"


def test_install_services_requires_confirmation_per_unit(tmp_path, monkeypatch):
    generator = runpy.run_path(str(UPDATE.with_name("render_services.py")))
    files = [tmp_path / "prism.service", tmp_path / "prism-web.service"]
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda args, **_: calls.append(args))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(ValueError, match="interactive terminal"):
        generator["install_services"](files)
    assert not calls

    answers = iter(["", "yes"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    generator["install_services"](files)
    assert calls[0][-2:] == [files[1], Path("/etc/systemd/system/prism-web.service")]
    assert calls[1][-2:] == ["systemctl", "daemon-reload"]


@pytest.mark.skipif(
    not (shutil.which("git") and shutil.which("bash")), reason="Git and Bash required"
)
@pytest.mark.parametrize(
    "source", ["origin", "upstream", "no_tracking_remote", "bundle", "missing_remote", "conflict"]
)
def test_fast_forward_update_preserves_local_service_edits(tmp_path, source) -> None:
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    checkout = tmp_path / "printer checkout"
    venv = tmp_path / "custom venv"

    def git(path, *args):
        return subprocess.check_output(["git", "-C", path, *args], text=True).strip()

    git(upstream, "init", "-q", "-b", "main")
    git(upstream, "config", "user.email", "test@example.com")
    git(upstream, "config", "user.name", "Prism test")
    deploy = upstream / "deploy"
    deploy.mkdir()
    shutil.copyfile(UPDATE, deploy / "update.sh")
    (deploy / "install.sh").write_text(
        'printf "%s\\n" "$1" > "$(dirname "$0")/installed-venv"\n', encoding="utf-8"
    )
    (deploy / "prism.service").write_text("template\n", encoding="utf-8")
    git(upstream, "add", ".")
    git(upstream, "commit", "-qm", "initial")
    baseline = git(upstream, "rev-parse", "HEAD")
    git(tmp_path, "clone", "-q", str(upstream), str(checkout))
    local_service = checkout / "deploy/prism.service"
    local_service.write_text("printer settings\n", encoding="utf-8")
    if source == "conflict":
        (deploy / "prism.service").write_text("upstream change\n", encoding="utf-8")
    (upstream / "version").write_text("updated\n", encoding="utf-8")
    git(upstream, "add", ".")
    git(upstream, "commit", "-qm", "update")

    args = ["bash", str(checkout / "deploy/update.sh"), "--venv", str(venv)]
    if source == "upstream":
        git(checkout, "remote", "rename", "origin", "upstream")
    if source == "no_tracking_remote":
        git(checkout, "branch", "--unset-upstream")
    if source in {"bundle", "missing_remote"}:
        git(checkout, "remote", "set-url", "origin", str(tmp_path / "unavailable"))
    if source == "bundle":
        bundle = tmp_path / "prism update.bundle"
        git(upstream, "bundle", "create", str(bundle), "main", f"^{baseline}")
        args.extend(["--bundle", bundle.name])

    result = subprocess.run(args, cwd=tmp_path, capture_output=True, text=True, check=False)
    assert local_service.read_text(encoding="utf-8") == "printer settings\n"
    install_record = checkout / "deploy/installed-venv"
    if source in {"origin", "upstream", "no_tracking_remote", "bundle"}:
        assert result.returncode == 0, result.stderr
        assert git(checkout, "rev-parse", "HEAD") == git(upstream, "rev-parse", "HEAD")
        assert install_record.read_text(encoding="utf-8").strip() == str(venv)
    else:
        assert result.returncode != 0
        assert git(checkout, "rev-parse", "HEAD") == baseline
        assert not install_record.exists()
