import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy/klipper/manage.py"
LAYOUT = SCRIPT.parents[2] / "layouts/voron-v0.toml"


@pytest.fixture
def manager():
    spec = importlib.util.spec_from_file_location("manage_native_prism", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_include_is_above_save_config_and_preserves_other_edits(manager):
    original = b"[printer]\nkinematics: corexy\n#*# <---------------------- SAVE_CONFIG ---\n"
    installed = manager.insert_include(original)
    assert installed.index(manager.INCLUDE) < installed.index(manager.SAVE_CONFIG)
    edited = installed.replace(b"corexy", b"cartesian")
    assert manager.remove_include(edited) == original.replace(b"corexy", b"cartesian")
    with pytest.raises(ValueError, match="already"):
        manager.insert_include(installed)


def test_native_preflight_rejects_overlapping_effect_and_bad_pixel_count(manager):
    config = {
        "settings": {
            "neopixel daylight": {"color_order": ["GRB"]},
            "neopixel displayStatus": {"color_order": ["GRB"]},
        },
        "config": {"led_effect pulse": {"leds": "\n  neopixel:daylight"}},
    }
    counts = {"neopixel daylight": 20, "neopixel displayStatus": 1}
    enabled = False

    class Printer:
        def query(self, *objects):
            values = {
                "configfile": config,
                "led_effect pulse": {"enabled": enabled},
                **{name: {"color_data": [[0, 0, 0, 0]] * count} for name, count in counts.items()},
            }
            return {name: values[name] for name in objects}

    assert manager.validate_layout(Printer(), LAYOUT)[0] == list(counts)
    enabled = True
    with pytest.raises(ValueError, match="overlapping led_effect pulse"):
        manager.validate_layout(Printer(), LAYOUT)
    counts["neopixel daylight"] = 19
    with pytest.raises(ValueError, match="different pixel count"):
        manager.validate_layout(Printer(), LAYOUT)


def test_snapshot_loader_imports_staged_prism_without_editable_install(tmp_path):
    loader = tmp_path / "release/deploy/klipper/prism_led.py"
    loader.parent.mkdir(parents=True)
    shutil.copyfile(SCRIPT.with_name("prism_led.py"), loader)
    package = tmp_path / "release/src/prism"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "klipper_native.py").write_text(
        "def load_extension(config, driver):\n    return 'staged', config, driver\n"
    )
    link = tmp_path / "extras/prism_led.py"
    link.parent.mkdir()
    link.symlink_to(loader)
    probe = """
import importlib.util
import sys
from types import ModuleType, SimpleNamespace

sys.modules["extras"] = ModuleType("extras")
driver = object()
sys.modules["extras.neopixel"] = SimpleNamespace(
    PrinterNeoPixel=driver, BACKGROUND_PRIORITY_CLOCK=1
)
spec = importlib.util.spec_from_file_location("extras.prism_led", sys.argv[1])
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)
assert plugin.load_config("config") == ("staged", "config", driver)
"""
    subprocess.run([sys.executable, "-I", "-B", "-c", probe, link], check=True)


@pytest.mark.skipif(not shutil.which("git"), reason="Git required")
def test_cli_manages_native_snapshots_using_moonraker(tmp_path):
    checkout = tmp_path / "checkout"
    shutil.copytree(
        SCRIPT.parents[2] / "src/prism",
        checkout / "src/prism",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    deploy = checkout / "deploy/klipper"
    deploy.mkdir(parents=True)
    for name in ("manage.py", "prism_led.py"):
        shutil.copyfile(SCRIPT.with_name(name), deploy / name)

    def git(*args):
        return subprocess.check_output(["git", "-C", checkout, *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Prism test")
    git("config", "user.email", "prism@example.com")
    git("add", ".")
    git("commit", "-qm", "installable native snapshot")
    first = git("rev-parse", "HEAD")

    config = tmp_path / "printer.cfg"
    contents = b"[printer]\nkinematics: corexy\n"
    config.write_bytes(contents)
    klipper = tmp_path / "klipper"
    extras = klipper / "klippy/extras"
    extras.mkdir(parents=True)
    (extras / "neopixel.py").write_text(
        "BACKGROUND_PRIORITY_CLOCK = 1\nclass PrinterNeoPixel:\n    def update_leds(self): pass\n"
    )
    (extras / "led.py").write_text("class LEDHelper:\n    def get_status(self): pass\n")
    extra = extras / "prism_led.py"
    state_dir = tmp_path / "native"
    pidfile = tmp_path / "pid"
    binaries = tmp_path / "bin"
    binaries.mkdir()
    for name, source in {
        "systemctl": (
            f'#!/bin/sh\ncase "$2" in prism.service) printf "ActiveState=inactive\\n" ;;\n'
            f"klipper.service) cat {shlex.quote(str(pidfile))} ;; *) exit 1 ;; esac\n"
        ),
        "sudo": "#!/bin/sh\nexit 99\n",
    }.items():
        path = binaries / name
        path.write_text(source)
        path.chmod(0o755)

    active_native = False
    pending_restart = 0
    restarts = []
    stale_polls = 0

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def send(self, result):
            body = json.dumps({"result": result}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            nonlocal pending_restart
            assert self.path == "/machine/services/restart"
            assert json.loads(self.rfile.read(int(self.headers["Content-Length"]))) == {
                "service": "klipper"
            }
            pending_restart = 2
            self.send("ok")

        def do_GET(self):
            nonlocal active_native, pending_restart, stale_polls
            route = urlsplit(self.path)
            if route.path == "/machine/system_info":
                self.send({"system_info": {"available_services": ["klipper"]}})
            elif route.path == "/printer/info":
                self.send(
                    {
                        "state": "ready",
                        "process_id": int(pidfile.read_text()),
                        "config_file": str(config),
                        "klipper_path": str(klipper),
                        "python_path": sys.executable,
                        "software_version": "Klipper fixture",
                    }
                )
                if pending_restart:
                    # Moonraker briefly reports the old ready PID even after accepting restart.
                    pending_restart -= 1
                    stale_polls += 1
                    if not pending_restart:
                        pidfile.write_text(str(pids[len(restarts) % 2]))
                        active_native = b"[include prism-native.cfg]" in config.read_bytes()
                        restarts.append(extra.resolve().parents[2].name if active_native else None)
            else:
                assert route.path == "/printer/objects/query"
                leds = {"neopixel daylight": 20, "neopixel displayStatus": 1}
                status = {
                    "print_stats": {"state": "standby"},
                    "idle_timeout": {"state": "Idle"},
                    "heaters": {"available_heaters": ["heater_bed"]},
                    "heater_bed": {"target": 0},
                    "prism_led": ({"state": "idle", "fault": None} if active_native else {}),
                    "configfile": {"settings": {name: {"color_order": ["GRB"]} for name in leds}},
                    **{
                        name: {"color_data": [[0, 0, 0, 0]] * count}
                        for name, count in leds.items()
                    },
                }
                keys = dict(parse_qsl(route.query, keep_blank_values=True))
                self.send({"status": {name: status[name] for name in keys}})

    with ExitStack() as cleanup, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        cleanup.callback(child.wait)
        cleanup.callback(child.terminate)
        pids = [child.pid, os.getpid()]
        pidfile.write_text(str(pids[1]))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cleanup.callback(thread.join)
        cleanup.callback(server.shutdown)
        args = [
            sys.executable,
            str(deploy / "manage.py"),
            "--state-dir",
            str(state_dir),
            "--moonraker",
            f"http://127.0.0.1:{server.server_port}",
        ]
        env = {
            **os.environ,
            "PATH": f"{binaries}:{os.environ['PATH']}",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

        def cli(*options):
            result = subprocess.run(
                [*args, *options],
                cwd=checkout,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert result.returncode == 0, result.stderr

        cli("--restart-via-moonraker", "preflight", "--layout", str(LAYOUT))
        assert not state_dir.exists() and not extra.exists()
        cli("--restart-via-moonraker", "install", "--layout", str(LAYOUT))
        assert (state_dir / "current").resolve().name == first
        assert json.loads((state_dir / "install.json").read_text())["restart_via_moonraker"]

        module = checkout / "src/prism/klipper_native.py"
        module.write_text(module.read_text() + "\n# update fixture\n")
        git("commit", "-qam", "native update")
        second = git("rev-parse", "HEAD")
        cli("update")
        assert (state_dir / "current").resolve().name == second
        cli("rollback")
        assert (state_dir / "current").resolve().name == first
        cli("uninstall")
        assert config.read_bytes() == contents and not extra.is_symlink()
        assert restarts == [first, second, first, None]
        assert stale_polls == 8


@pytest.mark.skipif(not shutil.which("git"), reason="Git required")
@pytest.mark.parametrize("fail", ["", "initial", "update"])
def test_managed_native_lifecycle(manager, monkeypatch, tmp_path, fail):
    source = tmp_path / "checkout"
    source.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", source, *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Prism test")
    git("config", "user.email", "prism@example.com")
    (source / manager.EXTRA).parent.mkdir(parents=True)
    (source / manager.EXTRA).write_text("# loader\n")
    (source / "src/prism").mkdir(parents=True)
    code = source / "src/prism/klipper_native.py"
    code.write_text("# original\n")
    git("add", ".")
    git("commit", "-qm", "original")
    first = git("rev-parse", "HEAD")
    monkeypatch.setattr(manager, "REPO", source)
    config = tmp_path / "printer.cfg"
    extra = tmp_path / "klipper/klippy/extras/prism_led.py"
    extra.parent.mkdir(parents=True)
    managed = tmp_path / "prism-native.cfg"
    original = b"[printer]\nkinematics: corexy\n"
    generated = b"[prism_led]\ndevices: neopixel daylight\n"
    config.write_bytes(original)
    root = tmp_path / "native"
    root.mkdir()

    service = [True, "enabled"]
    monkeypatch.setattr(manager, "service_state", lambda: tuple(service))
    monkeypatch.setattr(
        manager, "stop_standalone", lambda: service.__setitem__(slice(None), [False, "disabled"])
    )
    monkeypatch.setattr(
        manager, "restore_standalone", lambda prior: service.__setitem__(slice(None), prior)
    )

    class Printer:
        service = "klipper.service"
        url = "http://127.0.0.1:7125"
        restart_via_moonraker = False
        fail_next_start = fail == "initial"

        def check_restart_method(self):
            pass

        def require_idle(self):
            return {"config_file": str(config), "klipper_path": str(extra.parents[2])}

        def restart(self, *, native):
            if native:
                assert manager.INCLUDE in config.read_bytes()
                assert extra.resolve().read_text() == "# loader\n"
                assert service == [False, "disabled"]
                if self.fail_next_start:
                    self.fail_next_start = False
                    raise RuntimeError("native is unhealthy")
            else:
                assert manager.INCLUDE not in config.read_bytes()

    printer = Printer()
    args = (None, config, extra, managed, original, generated, tuple(service))
    if fail == "initial":
        with pytest.raises(RuntimeError, match="unhealthy"):
            manager.install(printer, root, args)
        assert config.read_bytes() == original
        assert service == [True, "enabled"]
        assert not any(
            path.exists() or path.is_symlink()
            for path in (root / "current", root / "install.json", extra, managed)
        )
        return

    manager.install(printer, root, args)
    assert managed.read_bytes() == generated
    metadata = manager.verify_managed(printer, root)
    assert metadata["revision"] == first

    code.write_text("# updated source\n")
    git("commit", "-qam", "update")
    second = manager.stage_release(root)
    assert second != first
    assert (root / "current/src/prism/klipper_native.py").read_text() == "# original\n"
    printer.fail_next_start = fail == "update"
    if fail == "update":
        with pytest.raises(RuntimeError, match="unhealthy"):
            manager.select_release(printer, root, metadata, second)
        assert manager.verify_managed(printer, root)["revision"] == first
        assert (root / "current/src/prism/klipper_native.py").read_text() == "# original\n"
    else:
        manager.select_release(printer, root, metadata, second)
        updated = manager.verify_managed(printer, root)
        assert updated["revision"] == second and updated["previous"] == first
        assert (root / "current/src/prism/klipper_native.py").read_text() == "# updated source\n"
        manager.select_release(printer, root, updated, updated["previous"])
        assert manager.verify_managed(printer, root)["revision"] == first

    config.write_bytes(config.read_bytes() + b"\n# owner comment\n")
    managed.write_bytes(generated + b"animation_fps: 30\n")
    manager.uninstall(printer, root, manager.verify_managed(printer, root))
    assert config.read_bytes() == original + b"\n# owner comment\n"
    assert service == [True, "enabled"]
    assert not extra.is_symlink()
    assert not managed.exists()
    assert (root / "prism-native.cfg.removed").read_bytes().endswith(b"animation_fps: 30\n")
