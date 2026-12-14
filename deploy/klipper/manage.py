"""Install, check, update, or roll back a managed native Prism deployment."""

import argparse
import fcntl
import io
import json
import math
import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from prism.klipper_led import neopixel_target  # noqa: E402
from prism.klipper_native import MAX_CHAIN_BYTES, MAX_DEVICES  # noqa: E402
from prism.layout import DeviceKind, load_layout, parse_color_order  # noqa: E402
from prism.profiles import read_profiles  # noqa: E402

INCLUDE = b"[include prism-native.cfg]\n"
SAVE_CONFIG = b"#*# <---------------------- SAVE_CONFIG"
EXTRA = Path("deploy/klipper/prism_led.py")
SERVICE = "prism.service"
SERVICE_NAME = re.compile(r"[A-Za-z0-9_.@-]+\.service")
REVISION = re.compile(r"[0-9a-f]{40,64}")
IDLE_JOBS = {"standby", "complete", "cancelled"}


def command(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def output(*args):
    return command(*args, stdout=subprocess.PIPE).stdout.strip()


def atomic_write(path, content, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        staged = Path(file.name)
        try:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
            staged.chmod(mode)
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def atomic_link(path, target):
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        link = Path(directory) / "link"
        link.symlink_to(target)
        link.replace(path)


def insert_include(contents):
    if INCLUDE.rstrip() in contents.splitlines():
        raise ValueError("The managed native include is already present.")
    before, marker, after = contents.partition(SAVE_CONFIG)
    separator = b"\n" if before and not before.endswith(b"\n") else b""
    return before + separator + INCLUDE + marker + after


def remove_include(contents):
    lines = contents.splitlines(keepends=True)
    matches = [line for line in lines if line.rstrip(b"\r\n") == INCLUDE.rstrip()]
    if len(matches) != 1:
        raise ValueError("Expected one Prism include in printer.cfg; restore it by hand.")
    lines.remove(matches[0])
    return b"".join(lines)


class Printer:
    def __init__(self, url, service, *, restart_via_moonraker=False):
        parsed = urllib.parse.urlsplit(url)
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parsed.path.rstrip("/")
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
        ):
            raise ValueError("Use the local Moonraker HTTP URL, such as http://127.0.0.1:7125.")
        if not SERVICE_NAME.fullmatch(service) or service == SERVICE:
            raise ValueError("Use the Klipper systemd service name, such as klipper.service.")
        self.url = url.rstrip("/")
        self.service = service
        self.restart_via_moonraker = restart_via_moonraker
        self.headers = {}
        if key := os.environ.get("PRISM_MOONRAKER_API_KEY"):
            self.headers["X-Api-Key"] = key

    def get(self, route):
        req = urllib.request.Request(self.url + route, headers=self.headers)
        with urllib.request.urlopen(req, timeout=5) as response:
            return json.load(response)["result"]

    def check_restart_method(self):
        if self.restart_via_moonraker:
            info = self.get("/machine/system_info")["system_info"]
            if self.service.removesuffix(".service") not in info["available_services"]:
                raise ValueError(f"Moonraker does not list {self.service} as a managed service.")

    def query(self, *objects):
        query = "&".join(urllib.parse.quote(obj) for obj in objects)
        return self.get("/printer/objects/query?" + query)["status"]

    def identify(self):
        info = self.get("/printer/info")
        if info["state"] != "ready":
            raise ValueError(f"Klipper is {info['state']}. Wait until the printer is ready.")
        pid = output("systemctl", "show", self.service, "-P", "MainPID")
        if info["process_id"] <= 1 or pid != str(info["process_id"]):
            raise ValueError("Moonraker's Klipper process does not match the selected service.")
        if Path(f"/proc/{pid}").stat().st_uid != os.getuid():
            raise ValueError("Run the manager as the account that runs Klipper.")
        return info

    def require_idle(self):
        info = self.identify()
        status = self.query("print_stats", "idle_timeout", "heaters")
        heaters = status["heaters"].get("available_heaters")
        if (
            status["print_stats"].get("state") not in IDLE_JOBS
            or status["idle_timeout"].get("state") not in {"Ready", "Idle"}
            or not isinstance(heaters, list)
        ):
            raise ValueError("The printer must be idle with readable heater and job status.")
        if heaters:
            targets = self.query(*heaters)
            if any(targets.get(heater, {}).get("target") != 0 for heater in heaters):
                raise ValueError("Turn off all heaters before changing the native installation.")
        return info

    def restart(self, *, native):
        previous_pid = output("systemctl", "show", self.service, "-P", "MainPID")
        if self.restart_via_moonraker:
            request = urllib.request.Request(
                self.url + "/machine/services/restart",
                data=json.dumps({"service": self.service.removesuffix(".service")}).encode(),
                headers={**self.headers, "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                if json.load(response)["result"] != "ok":
                    raise RuntimeError("Moonraker did not acknowledge the Klipper restart.")
        else:
            command("sudo", "systemctl", "restart", self.service)
        deadline = time.monotonic() + 45
        last = "Waiting for Klipper to reconnect."
        while time.monotonic() < deadline:
            try:
                info = self.identify()
                if str(info["process_id"]) == previous_pid:
                    last = "The previous Klipper process is still running."
                    time.sleep(0.5)
                    continue
                status = self.query("prism_led")["prism_led"]
                if status.get("fault"):
                    raise RuntimeError(f"Prism reported a fault: {status['fault']}")
                if bool(status) == native:
                    return
                last = "Klipper did not load the expected native configuration."
            except (OSError, ValueError, KeyError) as error:
                last = str(error)
            time.sleep(0.5)
        raise RuntimeError(last)


def service_state():
    info = dict(
        line.split("=", 1)
        for line in output(
            "systemctl",
            "show",
            SERVICE,
            "-p",
            "LoadState",
            "-p",
            "ActiveState",
            "-p",
            "UnitFileState",
        ).splitlines()
    )
    return info.get("ActiveState") in {"active", "activating", "reloading"}, info.get(
        "UnitFileState"
    )


def stop_standalone():
    command("sudo", "systemctl", "disable", "--now", SERVICE)
    active, enabled = service_state()
    if active or enabled == "enabled":
        raise RuntimeError("The standalone Prism service is still active or enabled.")


def restore_standalone(state):
    active, enabled = state
    if enabled == "enabled":
        command("sudo", "systemctl", "enable", SERVICE)
    if active:
        command("sudo", "systemctl", "start", SERVICE)


def validate_layout(printer, path):
    layout = load_layout(path)
    devices = [device.name for device in layout.devices]
    if not 1 <= len(devices) <= MAX_DEVICES:
        raise ValueError(f"Select from 1 to {MAX_DEVICES} stock NeoPixel chains.")
    config = printer.query("configfile")["configfile"]
    settings = config["settings"]
    inventory = printer.query(*devices)
    for device in layout.devices:
        neopixel_target(device.name)
        if device.kind is not DeviceKind.NEOPIXEL or device.name not in settings:
            raise ValueError(f"{device.name} is not a configured stock NeoPixel chain.")
        if len(inventory[device.name].get("color_data", [])) != device.pixel_count:
            raise ValueError(f"{device.name} reports a different pixel count from the layout.")
        configured = settings[device.name].get("color_order", ["GRB"])
        if isinstance(configured, list):
            configured = ",".join(configured)
        orders = parse_color_order(configured, device.pixel_count, device.name)
        if sum(len(order) for order in orders) > MAX_CHAIN_BYTES:
            raise ValueError(f"{device.name} exceeds the native limit of {MAX_CHAIN_BYTES} bytes.")
        if device.color_order is not None and device.color_order != orders:
            raise ValueError(f"{device.name} has a different color order from the layout.")
    raw = config.get("config", {})
    effect_names = []
    for name, options in raw.items():
        if not name.startswith("led_effect "):
            continue
        targets = options.get("leds", "")
        for device in devices:
            target = neopixel_target(device)
            if re.search(rf"(?m)^\s*neopixel(?::|\s+){re.escape(target)}(?:\s|\(|$)", targets):
                effect_names.append(name)
                break
    if effect_names:
        active_effects = printer.query(*effect_names)
        for name in effect_names:
            options = raw[name]
            if active_effects[name].get("enabled") or any(
                str(options.get(option, "")).strip().lower() in {"true", "yes", "1", "on"}
                for option in ("autostart", "run_on_error")
            ):
                raise ValueError(f"Disable the overlapping {name} before changing its LED writer.")
            print(f"Review macro calls to {name}; it targets a selected chain.")
    return devices, settings


def validate_install(printer, layout, effects, animation_fps, takeover):
    info = printer.require_idle()
    printer.check_restart_method()
    config = Path(info["config_file"])
    extra = Path(info["klipper_path"]) / "klippy/extras/prism_led.py"
    klipper_python = Path(info["python_path"])
    command(
        klipper_python,
        "-B",
        "-c",
        "import sys; sys.path.insert(0, sys.argv[1]); from extras import neopixel, led; "
        "assert sys.version_info >= (3, 11), 'Klipper needs Python 3.11+'; "
        "assert callable(neopixel.PrinterNeoPixel.update_leds) and "
        "neopixel.BACKGROUND_PRIORITY_CLOCK and callable(led.LEDHelper.get_status)",
        str(extra.parents[1]),
    )
    devices, settings = validate_layout(printer, layout)
    if "prism_led" in settings or extra.exists() or extra.is_symlink():
        raise ValueError("A native Prism installation already exists. Keep it or remove it first.")
    if effects is not None:
        read_profiles(effects)
    if animation_fps is not None and (
        not math.isfinite(animation_fps) or not 0.2 <= animation_fps <= 30
    ):
        raise ValueError("Use an animation target from 0.2 through 30 FPS.")
    for path in (layout, effects):
        if path is not None and any(c in str(path) for c in "\r\n#;"):
            raise ValueError(f"Klipper cannot safely read this config path: {path}")
    service = service_state()
    if (service[0] or service[1] in {"enabled", "enabled-runtime"}) and not takeover:
        raise ValueError(
            "The standalone Prism service can write LEDs. Use --take-over-service "
            "after reviewing its devices, or disable it first."
        )
    if service[1] == "enabled-runtime" and takeover:
        raise ValueError("Disable the runtime-enabled standalone Prism service first.")
    contents = config.read_bytes()
    insert_include(contents)
    managed_config = config.with_name("prism-native.cfg")
    if managed_config.exists() or managed_config.is_symlink():
        raise ValueError(f"Already exists: {managed_config}")
    lines = ["[prism_led]", "devices: " + ", ".join(devices), f"layout: {layout}"]
    if effects is not None:
        lines.append(f"effects: {effects}")
    if animation_fps is not None:
        lines.append(f"animation_fps: {animation_fps:g}")
    print(f"Klipper {info['software_version']} is idle; layout matches {len(devices)} chain(s).")
    return (
        info,
        config,
        extra,
        managed_config,
        contents,
        "\n".join(lines).encode() + b"\n",
        service,
    )


def stage_release(root):
    if output("git", "-C", REPO, "status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Commit tracked Prism changes before staging a native release.")
    revision = output("git", "-C", REPO, "rev-parse", "HEAD")
    if not REVISION.fullmatch(revision):
        raise ValueError("Git did not return a valid Prism revision.")
    release = root / "releases" / revision
    if release.exists():
        return revision
    release.parent.mkdir(parents=True, exist_ok=True)
    archive = subprocess.run(
        ["git", "-C", REPO, "archive", revision, "src/prism", str(EXTRA)],
        capture_output=True,
        check=True,
    ).stdout
    with tempfile.TemporaryDirectory(dir=release.parent) as temp:
        staged = Path(temp) / "snapshot"
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            for item in tar:
                relative = Path(item.name)
                if item.isdir():
                    continue
                if (
                    not item.isfile()
                    or relative.is_absolute()
                    or ".." in relative.parts
                    or (relative != EXTRA and not relative.is_relative_to("src/prism"))
                ):
                    raise ValueError(f"Unexpected entry in Prism snapshot: {item.name}")
                path = staged / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(tar.extractfile(item).read())
        if (
            not (staged / EXTRA).is_file()
            or not (staged / "src/prism/klipper_native.py").is_file()
        ):
            raise ValueError("The Prism snapshot is missing the native extension source.")
        staged.rename(release)
    return revision


def save_manifest(root, entry):
    atomic_write(root / "install.json", json.dumps(entry, indent=2).encode() + b"\n", 0o600)


def install(printer, root, validated):
    _, config, extra, managed, original, generated, service = validated
    if (
        (root / "install.json").exists()
        or (root / "current").exists()
        or (root / "current").is_symlink()
    ):
        raise ValueError("This state directory already has a managed installation.")
    revision = stage_release(root)
    atomic_write(root / "printer.cfg.before-prism", original, 0o600)
    save_manifest(
        root,
        {
            "config": str(config),
            "extra": str(extra),
            "managed": str(managed),
            "service": printer.service,
            "restart_via_moonraker": printer.restart_via_moonraker,
            "url": printer.url,
            "revision": revision,
            "previous": None,
            "standalone": service,
        },
    )
    mode = stat.S_IMODE(config.stat().st_mode)
    touched_config = False
    touched_service = False
    created_managed = False
    reload_attempted = False
    try:
        printer.require_idle()
        if config.read_bytes() != original:
            raise ValueError("printer.cfg changed during preflight. Run install again.")
        if service[0] or service[1] == "enabled":
            touched_service = True
            stop_standalone()
        atomic_link(root / "current", Path("releases") / revision)
        extra.symlink_to(root / "current" / EXTRA)
        with managed.open("xb") as file:
            created_managed = True
            file.write(generated)
        atomic_write(config, insert_include(original), mode)
        touched_config = True
        printer.require_idle()
        reload_attempted = True
        printer.restart(native=True)
    except (Exception, KeyboardInterrupt):
        try:
            if touched_config:
                active = config.read_bytes()
                previous = (
                    original if active == insert_include(original) else remove_include(active)
                )
                atomic_write(config, previous, mode)
            if reload_attempted:
                printer.restart(native=False)
            if touched_service:
                restore_standalone(service)
            remove_artifacts(root, extra)
            if created_managed:
                managed.unlink()
        except Exception as recovery:
            print(
                f"Recovery needs attention: {recovery}\nBackups and state are in {root}.",
                file=sys.stderr,
            )
        raise
    print(f"Native Prism {revision[:12]} is ready.")


def remove_artifacts(root, extra):
    if extra.is_symlink() and extra.readlink() == root / "current" / EXTRA:
        extra.unlink()
    (root / "current").unlink(missing_ok=True)
    (root / "install.json").unlink(missing_ok=True)


def verify_managed(printer, root):
    metadata = json.loads((root / "install.json").read_text())
    info = printer.require_idle()
    if (
        metadata["url"] != printer.url
        or metadata["service"] != printer.service
        or metadata["config"] != info["config_file"]
        or Path(metadata["extra"]).parents[2] != Path(info["klipper_path"])
    ):
        raise ValueError("The managed installation does not match this Klipper instance.")
    revision = metadata["revision"]
    if (root / "current").readlink() != Path("releases") / revision or Path(
        metadata["extra"]
    ).readlink() != root / "current" / EXTRA:
        raise ValueError("The managed release links have changed. Restore them before continuing.")
    printer.restart_via_moonraker |= metadata.get("restart_via_moonraker", False)
    printer.check_restart_method()
    return metadata


def select_release(printer, root, metadata, revision):
    current = metadata["revision"]
    if not REVISION.fullmatch(revision) or not (root / "releases" / revision / EXTRA).is_file():
        raise ValueError("The requested release snapshot is missing.")
    if current == revision:
        print(f"Native Prism is already at {current[:12]}.")
        return
    printer.require_idle()
    active, enabled = service_state()
    if active or enabled in {"enabled", "enabled-runtime"}:
        raise ValueError(
            "Stop and disable the standalone Prism service before updating native Prism."
        )
    atomic_link(root / "current", Path("releases") / revision)
    try:
        printer.restart(native=True)
        save_manifest(
            root,
            {
                **metadata,
                "revision": revision,
                "previous": current,
                "restart_via_moonraker": printer.restart_via_moonraker,
            },
        )
    except (Exception, KeyboardInterrupt):
        atomic_link(root / "current", Path("releases") / current)
        try:
            printer.restart(native=True)
        except Exception as recovery:
            print(
                f"Previous release selected. Restart Klipper to recover: {recovery}",
                file=sys.stderr,
            )
        raise
    print(f"Native Prism {revision[:12]} is ready.")


def uninstall(printer, root, metadata):
    config, extra, managed = (Path(metadata[key]) for key in ("config", "extra", "managed"))
    original = config.read_bytes()
    mode = stat.S_IMODE(config.stat().st_mode)
    baseline = (root / "printer.cfg.before-prism").read_bytes()
    previous = baseline if original == insert_include(baseline) else remove_include(original)
    saved = root / "prism-native.cfg.removed"
    atomic_write(saved, managed.read_bytes(), 0o600)
    atomic_write(config, previous, mode)
    try:
        printer.restart(native=False)
    except (Exception, KeyboardInterrupt):
        atomic_write(config, original, mode)
        try:
            printer.restart(native=True)
        except Exception as recovery:
            print(
                f"Original config restored. Restart Klipper to recover: {recovery}",
                file=sys.stderr,
            )
        raise
    restore_standalone(metadata["standalone"])
    managed.unlink()
    remove_artifacts(root, extra)
    print(f"Native Prism removed. The previous native configuration is saved at {saved}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--moonraker", default="http://127.0.0.1:7125")
    parser.add_argument("--klipper-service", default="klipper.service")
    parser.add_argument(
        "--restart-via-moonraker",
        action="store_true",
        help="restart the Klipper service through local Moonraker instead of sudo",
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
        / "prism/native",
    )
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("preflight", "install"):
        action = modes.add_parser(mode)
        action.add_argument("--layout", type=Path, required=True)
        action.add_argument("--effects", type=Path)
        action.add_argument("--animation-fps", type=float)
        action.add_argument("--take-over-service", action="store_true")
    for mode in ("update", "rollback", "uninstall"):
        modes.add_parser(mode)
    args = parser.parse_args()
    try:
        printer = Printer(
            args.moonraker, args.klipper_service, restart_via_moonraker=args.restart_via_moonraker
        )
        if args.mode == "preflight":
            validate_install(
                printer,
                args.layout.resolve(strict=True),
                args.effects.resolve(strict=True) if args.effects else None,
                args.animation_fps,
                args.take_over_service,
            )
            return
        root = args.state_dir.resolve()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (root / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.mode == "install":
                validated = validate_install(
                    printer,
                    args.layout.resolve(strict=True),
                    args.effects.resolve(strict=True) if args.effects else None,
                    args.animation_fps,
                    args.take_over_service,
                )
                install(printer, root, validated)
            else:
                entry = verify_managed(printer, root)
                if args.mode == "update":
                    select_release(printer, root, entry, stage_release(root))
                elif args.mode == "rollback":
                    if not entry["previous"]:
                        raise ValueError(
                            "There is no previous managed release. Use uninstall instead."
                        )
                    select_release(printer, root, entry, entry["previous"])
                else:
                    uninstall(printer, root, entry)
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
