"""Prism's opt-in Klipper reactor backend for stock NeoPixel objects."""

import logging
import re
from collections import deque
from dataclasses import replace
from functools import partial
from math import isfinite
from pathlib import Path

from prism.effects import Pattern
from prism.klipper_led import RGBW, neopixel_target, output_frame, read_rgbw
from prism.layout import DeviceKind, load_layout
from prism.print_start import ACTIVE_JOBS, PrintStartHandoff
from prism.profiles import read_profiles, resolve_effect
from prism.simulator import render_zones
from prism.state import (
    PRINT_START_OBJECT,
    Activity,
    Lifecycle,
    State,
    active_conditions,
    primary_state,
    to_snapshot,
)

ENDPOINT = "prism/led"
MAX_DEVICES = 8
MAX_CHAIN_BYTES = 192
MOTION_INTERVAL = 1.0
MAX_TIMER_LATENESS = 0.2
MOTION_BUFFER = 0.15


class NeoPixelOutput:
    """Use the stock LED helper's own mutex and driver callback."""

    def __init__(self, name, device, driver_type):
        helper = getattr(device, "led_helper", None)
        if (
            type(device) is not driver_type
            or not callable(getattr(helper, "get_status", None))
            or not callable(getattr(getattr(helper, "mutex", None), "test", None))
            or not hasattr(helper, "led_state")
            or getattr(helper, "update_func", None) != getattr(device, "update_leds", None)
            or not callable(getattr(helper, "update_func", None))
            or not hasattr(device, "color_map")
        ):
            raise ValueError(f"{name} is not a compatible NeoPixel object")
        if not 0 < len(device.color_map) <= MAX_CHAIN_BYTES:
            raise ValueError(f"{name} exceeds the native limit of {MAX_CHAIN_BYTES} chain bytes")
        self.helper = helper
        self.orders = [""] * helper.led_count
        for _, (index, channel) in device.color_map:
            self.orders[index] += "RGBW"[channel]
        if any(len(order) not in (3, 4) for order in self.orders):
            raise ValueError(f"{name} has an unsupported NeoPixel colour map")

    def write(self, pixels: dict[int, RGBW]) -> bool:
        previous = self.helper.get_status()["color_data"]
        frame = list(previous)
        for index, colour in pixels.items():
            frame[index - 1] = colour
        if frame == self.helper.led_state:
            return False
        # No reactor yield between checking/acquiring this mutex and publishing the frame.
        # The stock driver may yield waiting for an MCU reply with the LED mutex held.
        with self.helper.mutex:
            self.helper.led_state = frame
            try:
                self.helper.update_func(frame, None)
            except Exception:
                if self.helper.led_state is frame:
                    self.helper.led_state = previous
                raise
        return True


class PrismLED:
    def __init__(self, config, driver_type):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.driver_type = driver_type
        self.outputs = {}
        self.device_order = deque()
        self.pending = {}
        self.hold_until = {}
        self.homing_moves = set()
        self.activity = None
        self.status_objects = {}
        self.heater_names = []
        self.start_handoff = PrintStartHandoff()
        self.print_started = False
        self.state = State.STARTUP
        self.conditions = {State.STARTUP}
        self.fault = None
        self.frames_sent = 0
        self.effects = {}
        self.has_animation = False
        self.last_frames = None
        self.routed = {}
        self.state_started = 0.0
        self.deadline = self.reactor.NEVER
        self.names = tuple(config.getlist("devices"))
        self.interval = config.getfloat("update_interval", 0.5, minval=0.5, maxval=5.0)
        self.heating_interval = config.getfloat(
            "stationary_heating_interval", self.interval, minval=0.1, maxval=self.interval
        )
        motion_pulse_fps = config.getfloat(
            "motion_pulse_fps", 1.0 / max(self.interval, MOTION_INTERVAL), minval=0.2, maxval=30.0
        )
        animation_fps = config.getfloat("animation_fps", None, minval=0.2, maxval=30.0)
        self.animate = config.getboolean("animate", True)
        self.layout = None
        self.profiles = None

        try:
            if not isfinite(self.interval):
                raise ValueError("update_interval must be finite")
            if not isfinite(self.heating_interval):
                raise ValueError("stationary_heating_interval must be finite")
            if not isfinite(motion_pulse_fps):
                raise ValueError("motion_pulse_fps must be finite")
            self.motion_pulse_interval = 1.0 / motion_pulse_fps
            if animation_fps is not None and not isfinite(animation_fps):
                raise ValueError("animation_fps must be finite")
            self.animation_interval = None if animation_fps is None else 1.0 / animation_fps
            if not 1 <= len(self.names) <= MAX_DEVICES or len(set(self.names)) != len(self.names):
                raise ValueError(f"select 1 to {MAX_DEVICES} distinct NeoPixel devices")
            for name in self.names:
                neopixel_target(name)
            layout_path = config.get("layout", None)
            effects_path = config.get("effects", None)
            purge_macro = config.get("purge_macro", None)
            if purge_macro and not re.fullmatch(r"[A-Z_][A-Z_0-9]*", purge_macro):
                raise ValueError("purge_macro must be an uppercase Klipper macro name")
            if effects_path and not layout_path:
                raise ValueError("effects requires a Prism layout")
            if layout_path:
                path = Path(layout_path).expanduser()
                self.layout = load_layout(path)
                if {device.name for device in self.layout.devices} != set(self.names):
                    raise ValueError("layout devices must match the native device allowlist")
                if any(device.kind is not DeviceKind.NEOPIXEL for device in self.layout.devices):
                    raise ValueError("the native layout must contain only NeoPixels")
                if effects_path:
                    self.profiles = read_profiles(Path(effects_path).expanduser()).get(path.stem)
        except (OSError, ValueError) as error:
            raise config.error(f"Prism LED: {error}") from error

        self.timer = self.reactor.register_timer(self._tick)
        self.printer.lookup_object("webhooks").register_endpoint(ENDPOINT, self._request)
        self.printer.register_event_handler("klippy:ready", self._ready)
        self.printer.register_event_handler("klippy:shutdown", self._stop)
        self.printer.register_event_handler("klippy:disconnect", self._stop)
        self.printer.register_event_handler("homing:homing_move_begin", self._homing_begin)
        self.printer.register_event_handler("homing:homing_move_end", self._homing_end)
        self.printer.register_event_handler("homing:home_rails_begin", self._homing_begin)
        self.printer.register_event_handler("homing:home_rails_end", self._homing_end)
        self.printer.register_event_handler("gcode:command_error", self.homing_moves.clear)
        if config.getboolean("track_gantry_levelling", False):
            self._register_activity(
                "PRISM_QUAD_GANTRY_LEVEL", "QUAD_GANTRY_LEVEL", Activity.GANTRY_LEVELLING
            )
        if config.getboolean("track_bed_meshing", False):
            self._register_activity(
                "PRISM_BED_MESH_CALIBRATE", "BED_MESH_CALIBRATE", Activity.BED_MESHING
            )
        if purge_macro:
            self._register_activity("PRISM_PURGE", purge_macro, Activity.PURGING)

    def _ready(self):
        now = self.reactor.monotonic()
        try:
            outputs = {
                name: NeoPixelOutput(
                    name, self.printer.lookup_object(name, None), self.driver_type
                )
                for name in self.names
            }
            if self.layout:
                for device in self.layout.devices:
                    orders = outputs[device.name].orders
                    if device.pixel_count != len(orders):
                        raise ValueError(f"{device.name} pixel count differs from Klipper")
                    if device.color_order is not None and tuple(orders) != device.color_order:
                        raise ValueError(f"{device.name} colour order differs from Klipper")

            heaters = self.printer.lookup_object("heaters", None)
            if heaters is not None:
                self.heater_names = heaters.get_status(now)["available_heaters"]
            for name in (
                "print_stats",
                "virtual_sdcard",
                "toolhead",
                PRINT_START_OBJECT,
                *self.heater_names,
            ):
                obj = self.printer.lookup_object(name, None)
                if obj is not None:
                    self.status_objects[name] = obj
        except Exception as error:
            self._disable(error)
            return
        self.outputs = outputs
        self.device_order.extend(outputs)
        self.deadline = now
        self.reactor.update_timer(self.timer, now)

    def _homing_begin(self, move, *args):
        self.homing_moves.add(move)

    def _homing_end(self, move, *args):
        self.homing_moves.discard(move)

    def _register_activity(self, wrapper, command, activity):
        gcode = self.printer.lookup_object("gcode")
        gcode.register_command(
            wrapper,
            partial(self._run_activity, gcode, command, activity),
            desc=f"Run {command} with Prism lighting",
        )

    def _run_activity(self, gcode, command, activity, gcmd):
        if self.activity is not None:
            raise gcmd.error("Prism activity wrappers cannot be nested")
        self.activity = activity
        try:
            gcode.run_script_from_command(f"{command} {gcmd.get_raw_command_parameters()}")
        finally:
            self.activity = None

    def _stop(self, *args):
        self.outputs.clear()
        self.device_order.clear()
        self.pending.clear()
        self.hold_until.clear()
        self.homing_moves.clear()
        self.activity = None
        self.start_handoff = PrintStartHandoff()
        self.print_started = False
        self.reactor.update_timer(self.timer, self.reactor.NEVER)

    def _disable(self, error):
        # A lighting failure must not escape a reactor or printer lifecycle callback.
        self.fault = str(error)
        logging.exception("Prism LED output disabled")
        self._stop()

    def _available(self):
        return bool(self.outputs) and self.fault is None and self._lifecycle() is Lifecycle.READY

    def _lifecycle(self):
        return Lifecycle(self.printer.get_state_message()[1])

    def get_status(self, eventtime):
        lifecycle = self._lifecycle()
        if lifecycle is not Lifecycle.READY:
            return {"state": lifecycle.value, "conditions": [lifecycle.value], "fault": self.fault}
        return {
            "state": self.state.value,
            "conditions": sorted(state.value for state in self.conditions),
            "fault": self.fault,
            "frames_sent": self.frames_sent,
        }

    def _request(self, request):
        if not self._available():
            raise request.error("Prism LED output is unavailable")
        name = request.get_str("device")
        output = self.outputs.get(name)
        if output is None:
            raise request.error("Device is outside the Prism LED allowlist")
        raw = request.get_dict("pixels")
        hold = request.get_int("hold_seconds", 5)
        if not 1 <= hold <= 60 or not 1 <= len(raw) <= len(output.orders):
            raise request.error("Send a nonempty pixel map and a hold from 1 to 60 seconds")
        pixels = {}
        for index, raw_colour in raw.items():
            if len(index) > 3 or not index.isascii() or not index.isdecimal():
                raise request.error("Use one-based pixel indices")
            pixel = int(index)
            colour = read_rgbw(raw_colour)
            if (
                index != str(pixel)
                or not 1 <= pixel <= len(output.orders)
                or colour is None
                or (colour[3] and "W" not in output.orders[pixel - 1])
            ):
                raise request.error("Invalid pixel index or RGBW colour for this chain")
            pixels[pixel] = colour
        # Store a single bounded patch per device. Newer values replace older indices.
        queued, _ = self.pending.get(name, ({}, 0))
        queued.update(pixels)
        self.pending[name] = queued, hold
        request.send({"accepted": True})

    def _tick(self, eventtime):
        if not self._available():
            return self.reactor.NEVER

        interval = self.interval
        try:
            if eventtime - self.deadline <= MAX_TIMER_LATENESS:
                status = {
                    name: obj.get_status(eventtime) for name, obj in self.status_objects.items()
                }
                toolhead = status.get("toolhead", {})
                print_time = toolhead.get("print_time")
                estimated_print_time = toolhead.get("estimated_print_time")
                motion_ahead = (
                    print_time - estimated_print_time
                    if isinstance(print_time, int | float)
                    and isinstance(estimated_print_time, int | float)
                    else None
                )
                self._render_and_send(eventtime, status)
                if self.animation_interval is not None and self.has_animation:
                    interval = self.animation_interval
                elif self.activity or self.homing_moves:
                    interval = max(interval, MOTION_INTERVAL)
                elif motion_ahead is not None and motion_ahead > MOTION_BUFFER:
                    interval = (
                        self.motion_pulse_interval
                        if self._pulsing()
                        else max(interval, MOTION_INTERVAL)
                    )
                elif (
                    self.heating_interval < interval
                    and self.state is State.HEATING
                    and motion_ahead is not None
                    and isfinite(motion_ahead)
                    and motion_ahead <= 0
                    and self._pulsing()
                ):
                    interval = self.heating_interval
        except Exception as error:
            self._disable(error)
            return self.reactor.NEVER

        # A NeoPixel send can yield and permit shutdown while it waits for the MCU.
        if not self._available():
            return self.reactor.NEVER
        now = self.reactor.monotonic()
        # Include render/send time in the fast cadence. Skip overdue frames instead of catching up.
        next_frame = eventtime + interval
        self.deadline = (
            next_frame if interval < self.interval and next_frame > now else now + interval
        )
        return self.deadline

    def _pulsing(self):
        return self.animate and any(
            effect.pattern is Pattern.PULSE and effect.brightness > 0
            for effect in self.effects.values()
        )

    def _render_and_send(self, eventtime, status):
        snapshot = to_snapshot(status, self.heater_names)
        if self.activity is not None:
            snapshot = replace(snapshot, activity=self.activity)
        elif self.homing_moves:
            snapshot = replace(snapshot, activity=Activity.HOMING)
        self.conditions = active_conditions(snapshot)
        state = primary_state(self.conditions)
        duration = status.get("print_stats", {}).get("print_duration")
        has_print_time = type(duration) in (int, float) and isfinite(duration)
        uses_handoff = PRINT_START_OBJECT in self.status_objects
        startup_complete = (
            self.start_handoff.observe(snapshot)
            if uses_handoff
            else has_print_time and duration > 0
        )
        self.print_started = snapshot.job in ACTIVE_JOBS and (
            self.print_started or startup_complete
        )
        if state is State.PRINTING and not self.print_started:
            if snapshot.heating and (uses_handoff or has_print_time):
                state = State.HEATING
            elif uses_handoff:
                state = State.STARTUP
            if state is not State.PRINTING:
                self.conditions = self.conditions | {state}
        state_changed = state != self.state
        if state_changed:
            self.state = state
            self.state_started = eventtime

        if self.layout:
            if state_changed or not self.effects:
                self.effects = {
                    zone.name: resolve_effect(state, zone, self.profiles, animate=self.animate)
                    for zone in self.layout.zones
                }
                self.has_animation = self.animate and any(
                    self.effects[zone.name].is_animated(len(zone.pixels))
                    for zone in self.layout.zones
                )
            progress = (snapshot.progress or 0.0) if state is State.PRINTING else None
            frames = render_zones(
                self.layout,
                self.effects,
                eventtime - self.state_started if self.animate else 0.0,
                progress=progress,
                smooth_scanner=self.animation_interval is not None,
            )
            if frames != self.last_frames:
                self.routed = output_frame(self.layout, frames)
                self.last_frames = frames

        # One changed chain per tick, shared across all MCUs, in round-robin order.
        for _ in self.outputs:
            name = self.device_order[0]
            self.device_order.rotate(-1)
            output = self.outputs[name]
            if output.helper.mutex.test():
                continue
            manual = self.pending.pop(name, None)
            if manual is not None:
                pixels, hold = manual
                self.hold_until[name] = eventtime + hold
            elif eventtime >= self.hold_until.get(name, 0.0):
                pixels = self.routed.get(name, {})
            else:
                continue
            if pixels and output.write(pixels):
                self.frames_sent += 1
                return


def load_extension(config, driver_type):
    return PrismLED(config, driver_type)
