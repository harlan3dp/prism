import importlib
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from prism.klipper_native import ENDPOINT, load_extension

DEVICE = "neopixel disco"
RED = (1, 0, 0, 0)
BLUE = (0, 0, 1, 0)
OFF = (0, 0, 0, 0)


class CommandError(Exception):
    pass


class Request:
    error = CommandError

    def __init__(self, **params):
        self.params = params

    def get_str(self, key):
        return self.params[key]

    def get_dict(self, key):
        return self.params[key]

    def get_int(self, key, default):
        value = self.params.get(key, default)
        if type(value) is not int:
            raise self.error("Expected an integer")
        return value

    def send(self, reply):
        self.reply = reply


class Mutex:
    locked = False

    def test(self):
        return self.locked

    @contextmanager
    def __call__(self):
        assert not self.locked
        self.locked = True
        try:
            yield
        finally:
            self.locked = False

    def __enter__(self):
        self.context = self()
        self.context.__enter__()

    def __exit__(self, *args):
        return self.context.__exit__(*args)


class NeoPixel:
    def __init__(self):
        self.calls = []
        self.color_map = [
            (pixel * 3 + channel, (pixel, channel)) for pixel in range(2) for channel in range(3)
        ]
        self.led_helper = SimpleNamespace(
            led_count=2, led_state=[OFF, OFF], update_func=self.update_leds, mutex=Mutex()
        )
        self.led_helper.get_status = lambda: {"color_data": self.led_helper.led_state}

    def update_leds(self, frame, print_time):
        assert self.led_helper.mutex.test()
        assert print_time is None
        self.calls.append(tuple(frame))


class Reactor:
    NOW = 0.0
    NEVER = float("inf")
    time = 10.0

    def mutex(self):
        return Mutex()

    def monotonic(self):
        return self.time

    def register_timer(self, callback):
        self.timer = SimpleNamespace(callback=callback, deadline=self.NEVER)
        return self.timer

    def update_timer(self, timer, deadline):
        timer.deadline = deadline

    def run_timer(self, *, delay=0.0):
        assert self.timer.deadline != self.NEVER
        self.time = max(self.time, self.timer.deadline) + delay
        self.timer.deadline = self.timer.callback(self.time)


class Printer:
    command_error = CommandError

    def __init__(self, strip):
        self.reactor = Reactor()
        self.endpoints = {}
        self.handlers = {}
        self.state = "startup"
        self.motion_buffer = 0.0
        self.job = "standby"
        self.print_duration = 0.0
        self.heater = dict(temperature=20, target=0)
        self.objects = {
            DEVICE: strip,
            "webhooks": SimpleNamespace(register_endpoint=self.endpoints.__setitem__),
            "print_stats": SimpleNamespace(
                get_status=lambda _: {"state": self.job, "print_duration": self.print_duration}
            ),
            "heaters": SimpleNamespace(get_status=lambda _: {"available_heaters": ["heater_bed"]}),
            "heater_bed": SimpleNamespace(get_status=lambda _: self.heater),
            "toolhead": SimpleNamespace(
                get_status=lambda now: {
                    "print_time": now + self.motion_buffer,
                    "estimated_print_time": now,
                }
            ),
        }

    def lookup_object(self, name, default=None):
        assert name != "gcode" or name in self.objects, "G-code integration must be opt-in"
        return self.objects.get(name, default)

    def get_start_args(self):
        return {}

    def get_reactor(self):
        return self.reactor

    def get_state_message(self):
        return "", self.state

    def register_event_handler(self, name, handler):
        self.handlers.setdefault(name, []).append(handler)

    def event(self, name, *args):
        for handler in self.handlers.get(name, []):
            handler(*args)

    send_event = event

    def ready(self):
        self.state = "ready"
        self.event("klippy:ready")

    def request(self, **params):
        request = Request(**params)
        self.endpoints[ENDPOINT](request)
        return request.reply


class Config:
    error = CommandError

    def __init__(self, printer, **settings):
        self.printer = printer
        self.settings = {"devices": (DEVICE,), **settings}

    def get_printer(self):
        return self.printer

    def getlist(self, name):
        return self.settings[name]

    def get(self, name, default=None):
        return self.settings.get(name, default)

    def getfloat(self, name, default, **_):
        return self.settings.get(name, default)

    def getboolean(self, name, default):
        return self.settings.get(name, default)


@pytest.fixture
def layout_file(tmp_path):
    path = tmp_path / "example.toml"
    path.write_text(
        '[devices."neopixel disco"]\npixel_count = 2\n'
        '[[zones.bars.segments]]\ndevice = "neopixel disco"\npixels = [1]\n'
    )
    return path


@pytest.mark.parametrize("operation", ["PRINT_START", "M190", "G28", "QUAD_GANTRY_LEVEL"])
def test_live_frame_while_gcode_is_busy(operation):
    strip = NeoPixel()
    printer = Printer(strip)
    load_extension(Config(printer), NeoPixel)
    printer.ready()
    # The fake dispatcher is inaccessible. Any future attempt to take its mutex fails.
    if operation in {"G28", "QUAD_GANTRY_LEVEL"}:
        printer.event("homing:homing_move_begin", object())
    elif operation in {"PRINT_START", "M190"}:
        printer.heater["target"] = 100
    assert printer.request(device=DEVICE, pixels={"1": list(RED)}) == {"accepted": True}
    assert strip.calls == []
    printer.reactor.run_timer()
    assert strip.calls == [(RED, OFF)]


def test_rate_limit_coalesces_updates_and_yields_when_reactor_is_late():
    strip = NeoPixel()
    printer = Printer(strip)
    load_extension(Config(printer), NeoPixel)
    printer.ready()
    printer.request(device=DEVICE, pixels={"1": list(RED)})
    printer.request(device=DEVICE, pixels={"1": list(BLUE), "2": list(RED)})
    printer.reactor.run_timer(delay=0.3)
    assert strip.calls == []
    printer.reactor.run_timer()
    assert strip.calls == [(BLUE, RED)]
    assert printer.reactor.timer.deadline - printer.reactor.time >= 0.5
    printer.request(device=DEVICE, pixels={"1": list(BLUE)})
    printer.reactor.run_timer()
    assert strip.calls == [(BLUE, RED)]


def test_motion_and_led_mutex_slow_output_without_delaying_requests():
    strip = NeoPixel()
    printer = Printer(strip)
    load_extension(Config(printer), NeoPixel)
    printer.ready()
    printer.motion_buffer = 1.0
    strip.led_helper.mutex.locked = True
    printer.request(device=DEVICE, pixels={"1": list(RED)})
    printer.reactor.run_timer()
    assert strip.calls == []
    assert printer.reactor.timer.deadline - printer.reactor.time >= 1
    strip.led_helper.mutex.locked = False
    printer.reactor.run_timer()
    assert strip.calls == [(RED, OFF)]
    assert printer.reactor.timer.deadline - printer.reactor.time >= 1


@pytest.mark.parametrize(
    "timing",
    [
        {},
        {"print_time": None, "estimated_print_time": 10.0},
        {"print_time": 10.0, "estimated_print_time": "unknown"},
    ],
)
def test_invalid_toolhead_timing_does_not_disable_output(timing):
    strip = NeoPixel()
    printer = Printer(strip)
    printer.objects["toolhead"].get_status = lambda _: timing
    extension = load_extension(Config(printer), NeoPixel)
    printer.ready()
    printer.request(device=DEVICE, pixels={"1": list(RED)})
    printer.reactor.run_timer()
    assert strip.calls == [(RED, OFF)]
    assert extension.get_status(0)["fault"] is None
    assert printer.reactor.timer.deadline - printer.reactor.time == extension.interval


def test_automatic_effects_follow_heating_homing_and_job_then_resume(layout_file):
    strip = NeoPixel()
    printer = Printer(strip)
    extension = load_extension(Config(printer, layout=str(layout_file)), NeoPixel)
    printer.ready()
    printer.job = "printing"
    printer.heater["target"] = 100
    printer.reactor.run_timer()
    assert extension.get_status(0)["state"] == "heating"
    printer.reactor.run_timer()
    assert len(strip.calls) == 2
    move = object()
    printer.event("homing:homing_move_begin", move)
    printer.reactor.run_timer()
    assert extension.get_status(0)["state"] == "homing"
    printer.event("homing:homing_move_end", move)
    printer.heater["temperature"] = 100
    printer.request(device=DEVICE, pixels={"1": list(BLUE)}, hold_seconds=1)
    printer.reactor.run_timer()
    assert strip.calls[-1] == (BLUE, OFF)
    printer.reactor.run_timer()
    assert strip.calls[-1] == (BLUE, OFF)
    printer.reactor.run_timer()
    assert extension.get_status(0)["state"] == "printing"
    assert strip.calls[-1] == ((1, 1, 1, 0), OFF)


def test_stationary_heating_pulse_uses_fast_interval_until_motion(layout_file):
    strip = NeoPixel()
    printer = Printer(strip)
    extension = load_extension(
        Config(printer, layout=str(layout_file), stationary_heating_interval=0.1), NeoPixel
    )
    reactor = printer.reactor
    printer.ready()
    reactor.run_timer()
    assert reactor.timer.deadline - reactor.time == pytest.approx(0.5)

    printer.heater["target"] = 100
    for _ in range(3):
        reactor.run_timer()
        assert extension.state.value == "heating"
        assert reactor.timer.deadline - reactor.time == pytest.approx(0.1)
    assert len(set(strip.calls[-3:])) == 3
    assert extension.get_status(0)["frames_sent"] == len(strip.calls)

    for motion_ahead, interval in ((0.05, 0.5), (0.16, 1.0), (0, 0.1)):
        printer.motion_buffer = motion_ahead
        reactor.run_timer()
        assert reactor.timer.deadline - reactor.time == pytest.approx(interval)

    printer.event("homing:homing_move_begin", object())
    reactor.run_timer()
    assert extension.state.value == "homing"
    assert reactor.timer.deadline - reactor.time == pytest.approx(1.0)


@pytest.mark.parametrize("animation_fps", [None, 30])
def test_motion_pulse_rate_with_optional_override_for_all_animations(layout_file, animation_fps):
    strip = NeoPixel()
    printer = Printer(strip)
    extension = load_extension(
        Config(
            printer,
            layout=str(layout_file),
            motion_pulse_fps=30,
            stationary_heating_interval=0.1,
            animation_fps=animation_fps,
        ),
        NeoPixel,
    )
    reactor = printer.reactor
    printer.ready()
    printer.heater["target"] = 100
    reactor.run_timer()
    assert extension.state.value == "heating"
    assert reactor.timer.deadline - reactor.time == pytest.approx(
        0.1 if animation_fps is None else 1 / 30
    )
    printer.motion_buffer = 1.0
    reactor.run_timer()
    assert reactor.timer.deadline - reactor.time == pytest.approx(1 / 30)

    move = object()
    printer.event("homing:homing_move_begin", move)
    reactor.run_timer()
    assert extension.state.value == "homing"
    assert reactor.timer.deadline - reactor.time == pytest.approx(
        1.0 if animation_fps is None else 1 / 30
    )
    printer.event("homing:homing_move_end", move)

    printer.job = "printing"
    printer.print_duration = 1.0
    reactor.run_timer()
    assert extension.state.value == "printing"
    assert reactor.timer.deadline - reactor.time == pytest.approx(1.0)


def test_shutdown_discards_pending_output_and_rejects_requests():
    strip = NeoPixel()
    printer = Printer(strip)
    load_extension(Config(printer), NeoPixel)
    printer.ready()
    printer.request(device=DEVICE, pixels={"1": list(RED)})
    printer.state = "shutdown"
    printer.event("klippy:shutdown")
    assert printer.reactor.timer.deadline == printer.reactor.NEVER
    assert strip.calls == []
    with pytest.raises(CommandError, match="unavailable"):
        printer.request(device=DEVICE, pixels={"1": list(RED)})


@pytest.mark.parametrize(
    "pixels",
    [
        {},
        {"1": [True, 0, 0, 0]},
        {"1": [float("nan"), 0, 0, 0]},
        {"1": list(RED), "3": list(BLUE)},
        {"01": list(RED)},
        {"1": [1, 0, 0]},
    ],
)
def test_invalid_frames_are_rejected_atomically(pixels):
    strip = NeoPixel()
    printer = Printer(strip)
    load_extension(Config(printer), NeoPixel)
    printer.ready()
    with pytest.raises(CommandError):
        printer.request(device=DEVICE, pixels=pixels)
    printer.reactor.run_timer()
    assert strip.calls == []


def test_allowlist_and_native_interface_checks():
    printer = Printer(object())
    extension = load_extension(Config(printer), NeoPixel)
    printer.ready()
    assert "compatible NeoPixel" in extension.get_status(0)["fault"]
    with pytest.raises(CommandError):
        printer.request(device="output_pin heater", pixels={"1": list(RED)})


def test_actual_klipper_neopixel_and_webhook_contract(monkeypatch):
    """Exercise the stock driver and request parser without serial, CAN or hardware."""
    root = os.environ.get("PRISM_TEST_KLIPPER")
    if not root:
        pytest.skip("Set PRISM_TEST_KLIPPER to a Klipper checkout")
    monkeypatch.syspath_prepend(str(Path(root) / "klippy"))
    # Klipper's display/PWM setup imports hardware modules unrelated to this contract.
    monkeypatch.setitem(sys.modules, "extras.output_pin", ModuleType("extras.output_pin"))
    neopixel = importlib.import_module("extras.neopixel")
    gcode = importlib.import_module("gcode")
    webhooks = importlib.import_module("webhooks")
    strip = neopixel.PrinterNeoPixel.__new__(neopixel.PrinterNeoPixel)
    printer = Printer(strip)
    strip.printer = SimpleNamespace(get_start_args=lambda: {})
    strip.oid = 17
    strip.color_map = [(channel, (0, index)) for channel, index in enumerate((1, 0, 2))]
    strip.color_data = bytearray(3)
    strip.old_color_data = bytearray(3)
    helper = neopixel.led.LEDHelper.__new__(neopixel.led.LEDHelper)
    helper.led_count = 1
    helper.led_state = [OFF]
    helper.update_func = strip.update_leds
    helper.mutex = Mutex()
    strip.led_helper = helper
    calls = []

    def send(args, **clocks):
        calls.append((args, clocks))
        return {"success": True}

    strip.neopixel_update_cmd = strip.neopixel_send_cmd = SimpleNamespace(send=send)
    dispatcher = gcode.GCodeDispatch(printer)
    printer.objects["gcode"] = dispatcher
    path = Path(__file__).resolve().parents[1] / "deploy" / "klipper" / "prism_led.py"
    spec = importlib.util.spec_from_file_location("extras.prism_led", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    extension = module.load_config(
        Config(
            printer, track_gantry_levelling=True, track_bed_meshing=True, purge_macro="PURGE_LINE"
        )
    )
    printer.ready()

    def run_move(gcmd):
        assert dispatcher.get_mutex().test()
        assert gcmd.get_int("RETRIES") == 2
        request = webhooks.WebRequest(
            None,
            json.dumps(
                {
                    "id": 1,
                    "method": ENDPOINT,
                    "params": {"device": DEVICE, "pixels": {"1": list(RED)}},
                }
            ).encode(),
        )
        printer.endpoints[ENDPOINT](request)
        assert request.finish()["result"] == {"accepted": True}
        assert calls == []
        printer.reactor.run_timer()
        assert extension.get_status(0)["state"] == "gantry-levelling"
        assert dispatcher.get_mutex().test()
        assert strip.color_data == bytearray((0, 255, 0))

    dispatcher.register_command("QUAD_GANTRY_LEVEL", run_move)
    dispatcher.run_script("PRISM_QUAD_GANTRY_LEVEL RETRIES=2")
    assert helper.get_status()["color_data"] == [RED]
    assert len(calls) == 2
    assert all(clocks["reqclock"] == neopixel.BACKGROUND_PRIORITY_CLOCK for _, clocks in calls)
    assert calls[-1][1]["minclock"] == 0
    printer.reactor.run_timer()
    assert extension.get_status(0)["state"] == "idle"

    def check_phase(gcmd):
        assert gcmd.get_int("SPEED") == 42
        printer.reactor.run_timer()
        expected = {"BED_MESH_CALIBRATE": "bed-meshing", "PURGE_LINE": "purging"}
        assert extension.get_status(0)["state"] == expected[gcmd.get_command()]

    dispatcher.register_command("BED_MESH_CALIBRATE", check_phase)
    dispatcher.register_command("PURGE_LINE", check_phase)
    for command in ("PRISM_BED_MESH_CALIBRATE", "PRISM_PURGE"):
        dispatcher.run_script(f"{command} SPEED=42")
        printer.reactor.run_timer()
        assert extension.get_status(0)["state"] == "idle"


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("animation_fps", [None, 30])
def test_gantry_levelling_scans_between_probes_and_clears_on_exit(tmp_path, fails, animation_fps):
    layout = tmp_path / "levelling.toml"
    layout.write_text(
        f'[devices."{DEVICE}"]\npixel_count = 4\n'
        f'[[zones.bar.segments]]\ndevice = "{DEVICE}"\npixels = ["1-4"]\n'
    )
    strip = NeoPixel()
    strip.color_map = [(i * 3 + c, (i, c)) for i in range(4) for c in range(3)]
    strip.led_helper.led_count = 4
    strip.led_helper.led_state = [OFF] * 4
    printer = Printer(strip)
    commands = {}

    def run_qgl(command):
        assert command == "QUAD_GANTRY_LEVEL RETRIES=2"
        move = object()
        printer.event("homing:homing_move_begin", move)
        printer.reactor.run_timer()
        assert extension.get_status(0)["state"] == "gantry-levelling"
        first_frame = strip.calls[-1]
        assert first_frame == ((0.6, 0.24, 0.96, 0), OFF, OFF, OFF)
        assert printer.reactor.timer.deadline - printer.reactor.time == pytest.approx(
            1.0 if animation_fps is None else 1 / 30
        )
        printer.event("homing:homing_move_end", move)
        printer.reactor.run_timer()
        assert extension.get_status(0)["state"] == "gantry-levelling"
        assert strip.calls[-1] != first_frame
        if animation_fps is not None:
            assert strip.calls[-1][:2] == ((0.52, 0.20, 0.83, 0), (0.08, 0.03, 0.13, 0))
        if fails:
            raise CommandError("Probe failed")

    printer.objects["gcode"] = SimpleNamespace(
        register_command=lambda name, func, **_: commands.update({name: func}),
        run_script_from_command=run_qgl,
    )
    extension = load_extension(
        Config(
            printer,
            layout=str(layout),
            track_gantry_levelling=True,
            animation_fps=animation_fps,
        ),
        NeoPixel,
    )
    printer.ready()
    handler = commands["PRISM_QUAD_GANTRY_LEVEL"]
    args = SimpleNamespace(get_raw_command_parameters=lambda: "RETRIES=2")
    if fails:
        with pytest.raises(CommandError, match="Probe failed"):
            handler(args)
    else:
        handler(args)
    printer.reactor.run_timer()
    assert extension.get_status(0)["state"] == "idle"


def test_disabled_animations_hold_the_same_frame(layout_file):
    strip = NeoPixel()
    printer = Printer(strip)
    load_extension(Config(printer, layout=str(layout_file), animate=False), NeoPixel)
    printer.ready()
    printer.heater["target"] = 100
    printer.reactor.run_timer()
    printer.reactor.run_timer()
    assert len(strip.calls) == 1


def test_rate_limit_is_shared_across_chains():
    first = NeoPixel()
    second = NeoPixel()
    second_name = "neopixel second"
    printer = Printer(first)
    printer.objects[second_name] = second
    load_extension(Config(printer, devices=(DEVICE, second_name)), NeoPixel)
    printer.ready()
    printer.request(device=DEVICE, pixels={"1": list(RED)})
    printer.request(device=second_name, pixels={"1": list(RED)})
    printer.reactor.run_timer()
    assert first.calls == [(RED, OFF)]
    assert not second.calls
    printer.request(device=DEVICE, pixels={"1": list(BLUE)})
    printer.reactor.run_timer()
    assert second.calls == [(RED, OFF)]
    assert first.calls == [(RED, OFF)]
    printer.reactor.run_timer()
    assert first.calls[-1] == (BLUE, OFF)


def test_native_write_failure_disables_only_lighting():
    strip = NeoPixel()

    def fail(*args):
        raise CommandError("Simulated LED transmission failure")

    strip.update_leds = strip.led_helper.update_func = fail
    printer = Printer(strip)
    extension = load_extension(Config(printer), NeoPixel)
    printer.ready()
    printer.request(device=DEVICE, pixels={"1": list(RED)})
    printer.reactor.run_timer()
    assert printer.state == "ready"
    assert "Simulated LED transmission failure" in extension.get_status(0)["fault"]
    assert strip.led_helper.led_state == [OFF, OFF]
    assert printer.reactor.timer.deadline == printer.reactor.NEVER


def test_shutdown_during_a_yielding_led_transmit_stops_future_frames():
    strip = NeoPixel()
    printer = Printer(strip)

    def shutdown_during_send(*args):
        printer.request(device=DEVICE, pixels={"1": list(BLUE)})
        printer.state = "shutdown"
        printer.event("klippy:shutdown")

    strip.update_leds = strip.led_helper.update_func = shutdown_during_send
    extension = load_extension(Config(printer), NeoPixel)
    printer.ready()
    printer.request(device=DEVICE, pixels={"1": list(RED)})
    printer.reactor.run_timer()
    assert not extension.pending
    assert not extension.hold_until
    assert printer.reactor.timer.deadline == printer.reactor.NEVER


@pytest.mark.parametrize("job", ["standby", "printing"])
def test_heating_colours_follow_targets_without_a_macro_signal(layout_file, job):
    strip = NeoPixel()
    printer = Printer(strip)
    printer.job = job
    extension = load_extension(Config(printer, layout=str(layout_file)), NeoPixel)
    printer.ready()
    printer.reactor.run_timer()
    initial = strip.calls[-1]

    printer.heater["target"] = 100
    printer.reactor.run_timer()
    assert extension.get_status(0)["state"] == "heating"
    assert strip.calls[-1] != initial

    printer.heater["temperature"] = 100
    printer.reactor.run_timer()
    assert extension.get_status(0)["state"] == ("idle" if job == "standby" else "printing")
    assert strip.calls[-1] == initial


@pytest.mark.parametrize("completion", ["print_duration", "macro"])
def test_printing_keeps_priority_after_startup(layout_file, completion):
    strip = NeoPixel()
    printer = Printer(strip)
    handoff = {"sequence": 7}
    if completion == "macro":
        from prism.state import PRINT_START_OBJECT

        printer.objects[PRINT_START_OBJECT] = SimpleNamespace(get_status=lambda _: handoff)
    extension = load_extension(Config(printer, layout=str(layout_file)), NeoPixel)
    printer.ready()
    printer.reactor.run_timer()
    printer.job = "printing"
    printer.heater.update(temperature=97, target=100)
    printer.reactor.run_timer()
    assert extension.get_status(0)["state"] == "heating"

    if completion == "macro":
        printer.heater["temperature"] = 100
        printer.reactor.run_timer()
        status = extension.get_status(0)
        assert status["state"] == "startup"
        assert "startup" in status["conditions"]
        assert strip.calls[-1][0] != (1, 1, 1, 0)

        # Extrusion during a purge can start Klipper's clock before the handoff.
        printer.print_duration = 1.0
        printer.reactor.run_timer()
        assert extension.get_status(0)["state"] == "startup"
        printer.heater["temperature"] = 97
        printer.reactor.run_timer()
        assert extension.get_status(0)["state"] == "heating"
        handoff["sequence"] += 1
    else:
        printer.print_duration = 1.0
    printer.reactor.run_timer()
    assert extension.get_status(0)["state"] == "printing"
    assert strip.calls[-1][0] == (1, 1, 1, 0)

    printer.job = "paused"
    printer.reactor.run_timer()
    assert extension.get_status(0)["state"] == "paused"
    printer.job = "printing"
    printer.print_duration = 0.0
    printer.reactor.run_timer()
    assert extension.get_status(0)["state"] == "printing"

    printer.job = "complete"
    printer.reactor.run_timer()
    printer.job = "printing"
    printer.reactor.run_timer()
    assert extension.get_status(0)["state"] == "heating"


def test_home_rails_events_keep_homing_active_between_endstop_moves(layout_file):
    strip = NeoPixel()
    printer = Printer(strip)
    extension = load_extension(Config(printer, layout=str(layout_file)), NeoPixel)
    printer.ready()
    printer.reactor.run_timer()
    idle = strip.calls[-1]

    home, move = object(), object()
    printer.event("homing:home_rails_begin", home, [])
    printer.event("homing:homing_move_begin", move)
    printer.event("homing:homing_move_end", move)
    printer.reactor.run_timer()
    assert extension.get_status(0)["state"] == "homing"
    assert strip.calls[-1] != idle

    printer.event("homing:home_rails_end", home, [])
    printer.reactor.run_timer()
    assert extension.get_status(0)["state"] == "idle"
    assert strip.calls[-1] == idle
