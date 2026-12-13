import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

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
        fail_next_start = fail == "initial"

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
