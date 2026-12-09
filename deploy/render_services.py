"""Generate systemd units for the account running the Prism installer."""

import argparse
import json
import os
import pwd
import re
import subprocess
import sys
from pathlib import Path


def unit_value(value: Path | str) -> str:
    value = str(value)
    if not value.isprintable():
        raise ValueError("Service paths must not contain control characters.")
    return value.replace("%", "%%")


def command_arg(value: Path | str) -> str:
    return json.dumps(unit_value(value), ensure_ascii=False)


def render_services(
    venv: Path, layout: Path | None, devices: list[str], *, install: bool = False
) -> None:
    account = pwd.getpwuid(os.getuid())
    deploy = Path(__file__).resolve().parent
    layouts = deploy.parent / "layouts"
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path(account.pw_dir) / ".config")
    config = config.resolve() / "prism"
    output = config / "systemd"
    venv = venv.resolve()
    if layout is not None:
        from prism.automatic import selected_layout
        from prism.layout import load_layout

        layout = layout.resolve()
        selected_layout(load_layout(layout), devices)
    else:
        layout = config / "voron-v2.4.toml"
        devices = ["neopixel disco"]
    values = {
        "USER": account.pw_name,
        "ENV_FILE": unit_value(config / "moonraker.env"),
        "PRISM": command_arg(venv / "bin/prism"),
        "PYTHON": command_arg(venv / "bin/python"),
        "V0_LAYOUT": command_arg(layouts / "voron-v0.toml"),
        "V24_LAYOUT": command_arg(layouts / "voron-v2.4.toml"),
        "LIGHTING_LAYOUT": command_arg(layout),
        "DEVICES": " ".join(f"--device {command_arg(device)}" for device in devices),
        "CUSTOM_LAYOUT": command_arg(config / "custom.toml"),
        "EFFECTS": command_arg(config / "effects.json"),
    }
    output.mkdir(parents=True, exist_ok=True)
    ready = []
    for name in ("prism.service", "prism-web.service"):
        template = (deploy / name).read_text(encoding="utf-8")
        content = re.sub(r"@([A-Z0-9_]+)@", lambda match: values[match[1]], template)
        destination = output / name
        try:
            with destination.open("x", encoding="utf-8") as unit:
                unit.write(content)
        except FileExistsError:
            print(f"Kept existing service file at {destination}")
            if destination.is_symlink() or destination.read_text(encoding="utf-8") != content:
                print(f"Review {destination} manually. Its contents differ from this run.")
                continue
        else:
            print(f"Generated {destination}")
        ready.append(destination)
    if install:
        install_services(ready)


def install_services(units: list[Path]) -> None:
    if not sys.stdin.isatty():
        raise ValueError(
            "Installing units requires an interactive terminal. Generated files are saved."
        )
    sudo = ["sudo"] if os.geteuid() else []
    installed = False
    for source in units:
        destination = Path("/etc/systemd/system") / source.name
        action = "Replace" if destination.exists() or destination.is_symlink() else "Install"
        print(f"Source: {source}\nDestination: {destination}")
        try:
            answer = input(f"{action} {source.name} and reload systemd? [y/N] ")
        except EOFError:
            break
        if answer.strip().lower() not in {"y", "yes"}:
            continue
        subprocess.run([*sudo, "install", "-m", "0644", "--", source, destination], check=True)
        installed = True
    if installed:
        subprocess.run([*sudo, "systemctl", "daemon-reload"], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("venv", type=Path)
    parser.add_argument("--layout", type=Path)
    parser.add_argument("--device", action="append", default=[])
    parser.add_argument("--install", action="store_true")
    args = parser.parse_args()
    if bool(args.layout) != bool(args.device):
        parser.error("--layout and at least one --device must be supplied together")
    try:
        render_services(args.venv, args.layout, args.device, install=args.install)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")
