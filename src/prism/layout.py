"""LED layout and routing, independent of the printer and LED transport."""

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from math import isfinite
from pathlib import Path
from typing import Any

from prism.effects import MAX_ANIMATION_SPEED, MIN_ANIMATION_SPEED, RGB, Frame, Pattern

PixelAddress = tuple[str, int]


class DeviceKind(StrEnum):
    NEOPIXEL = "neopixel"
    PWM = "pwm"


@dataclass(frozen=True, slots=True)
class Device:
    name: str
    pixel_count: int
    color_order: tuple[str, ...] | None = None
    kind: DeviceKind = DeviceKind.NEOPIXEL
    scale: float = 1.0


@dataclass(frozen=True, slots=True)
class Animation:
    pattern: Pattern = Pattern.PULSE
    speed: float = 1.0
    brightness: float = 1.0


@dataclass(frozen=True, slots=True)
class Zone:
    name: str
    pixels: tuple[PixelAddress, ...]
    prefer_white: bool = False
    progress_bar: bool = False
    paused_animation: Animation = Animation()
    error_animation: Animation = Animation()


@dataclass(frozen=True, slots=True)
class Layout:
    devices: tuple[Device, ...]
    zones: tuple[Zone, ...]

    def route(self, frames: Mapping[str, Frame]) -> dict[str, dict[int, RGB]]:
        """Place zone frames at their one-based device addresses.

        Leave unassigned pixels absent so a backend can preserve their state.
        """
        devices: dict[str, dict[int, RGB]] = {device.name: {} for device in self.devices}
        for zone in self.zones:
            for (device, index), colour in zip(zone.pixels, frames[zone.name], strict=True):
                devices[device][index] = colour
        return devices


class LayoutError(ValueError):
    """The layout could not be parsed or contains an invalid LED assignment."""


def parse_color_order(value: object, pixel_count: int, path: str) -> tuple[str, ...]:
    """Expand a chain-wide NeoPixel order or validate one order per pixel."""
    entries = value.split(",") if isinstance(value, str) else value
    if not isinstance(entries, list) or not all(isinstance(entry, str) for entry in entries):
        raise LayoutError(f"{path} must be a string or an array of strings")
    orders = tuple(entry.strip().upper() for entry in entries)
    if len(orders) not in (1, pixel_count):
        raise LayoutError(f"{path} must specify one order or {pixel_count} pixel orders")
    if any("".join(sorted(order)) not in ("BGR", "BGRW") for order in orders):
        raise LayoutError(f"{path} entries must each contain R, G, B and optionally W")
    return orders if len(orders) == pixel_count else orders * pixel_count


def load_layout(path: Path) -> Layout:
    try:
        with path.open("rb") as file:
            return parse_layout(tomllib.load(file))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError, LayoutError) as error:
        raise LayoutError(f"{path}: {error}") from error


def parse_layout(data: dict[str, Any]) -> Layout:
    _table(data, "layout", {"devices", "zones"})
    device_tables = _table(data.get("devices"), "devices")
    zone_tables = _table(data.get("zones"), "zones")
    if not device_tables or not zone_tables:
        raise LayoutError("declare at least one device and one zone")

    devices = {}
    for name, raw_device in device_tables.items():
        path = f"devices.{name}"
        if not name.strip():
            raise LayoutError("device names must not be empty")
        device = _table(raw_device, path, {"pixel_count", "color_order", "kind", "scale"})
        count = device.get("pixel_count")
        if type(count) is not int or count < 1:
            raise LayoutError(f"{path}.pixel_count must be a positive integer")
        try:
            kind = DeviceKind(device.get("kind", DeviceKind.NEOPIXEL))
        except ValueError as error:
            raise LayoutError(f"{path}.kind must be 'neopixel' or 'pwm'") from error
        scale = device.get("scale", 1.0)
        if kind is DeviceKind.PWM:
            if count != 1 or "color_order" in device:
                raise LayoutError(f"{path} must have one pixel and no color_order for PWM")
            if type(scale) not in (int, float) or not isfinite(scale) or scale <= 0:
                raise LayoutError(f"{path}.scale must be a positive finite number")
        elif "scale" in device:
            raise LayoutError(f"{path}.scale is only available on PWM devices")
        order = (
            parse_color_order(device["color_order"], count, f"{path}.color_order")
            if "color_order" in device
            else None
        )
        devices[name] = Device(name, count, order, kind, float(scale))

    zones = []
    owners: dict[PixelAddress, str] = {}
    for name, raw_zone in zone_tables.items():
        path = f"zones.{name}"
        if not name.strip():
            raise LayoutError("zone names must not be empty")
        zone = _table(raw_zone, path, {"segments", "prefer_white", "progress_bar", "animations"})
        prefer_white = zone.get("prefer_white", False)
        if type(prefer_white) is not bool:
            raise LayoutError(f"{path}.prefer_white must be a boolean")
        progress_bar = zone.get("progress_bar", False)
        if type(progress_bar) is not bool:
            raise LayoutError(f"{path}.progress_bar must be a boolean")
        animations_path = f"{path}.animations"
        animations = _table(zone.get("animations", {}), animations_path, {"paused", "error"})
        paused = _parse_animation(animations.get("paused", {}), f"{animations_path}.paused")
        error = _parse_animation(animations.get("error", {}), f"{animations_path}.error")
        segments = zone.get("segments")
        if not isinstance(segments, list) or not segments:
            raise LayoutError(f"{path}.segments must contain at least one segment")

        addresses = []
        for number, raw_segment in enumerate(segments, start=1):
            segment_path = f"{path}.segments[{number}]"
            segment = _table(raw_segment, segment_path, {"device", "pixels"})
            device_name = segment.get("device")
            if not isinstance(device_name, str) or device_name not in devices:
                raise LayoutError(f"{segment_path}.device references an unknown device")
            device = devices[device_name]
            if prefer_white and device.kind is DeviceKind.NEOPIXEL and device.color_order is None:
                raise LayoutError(f"{segment_path} needs a color_order for device {device_name!r}")
            pixel_list = segment.get("pixels")
            if not isinstance(pixel_list, list) or not pixel_list:
                raise LayoutError(f"{segment_path}.pixels must be a non-empty array")

            count = devices[device_name].pixel_count
            for pixel in pixel_list:
                for index in _pixel_range(pixel, count, f"{segment_path}.pixels"):
                    address = (device_name, index)
                    if address in owners:
                        raise LayoutError(
                            f"{segment_path} maps {device_name} pixel {index}, "
                            f"already assigned to zone {owners[address]!r}"
                        )
                    owners[address] = name
                    addresses.append(address)
        zones.append(Zone(name, tuple(addresses), prefer_white, progress_bar, paused, error))

    return Layout(tuple(devices.values()), tuple(zones))


def _parse_animation(value: object, path: str) -> Animation:
    animation = _table(value, path, {"pattern", "speed", "brightness"})
    try:
        pattern = Pattern(animation.get("pattern", Pattern.PULSE))
    except ValueError as error:
        raise LayoutError(f"{path}.pattern must be 'solid', 'pulse' or 'scanner'") from error
    speed = animation.get("speed", 1.0)
    if type(speed) not in (int, float) or not MIN_ANIMATION_SPEED <= speed <= MAX_ANIMATION_SPEED:
        raise LayoutError(
            f"{path}.speed must be a number from {MIN_ANIMATION_SPEED} to {MAX_ANIMATION_SPEED}"
        )
    brightness = animation.get("brightness", 1.0)
    if type(brightness) not in (int, float) or not 0 <= brightness <= 1:
        raise LayoutError(f"{path}.brightness must be a number from 0 to 1")
    return Animation(pattern, float(speed), float(brightness))


def _table(value: object, path: str, fields: set[str] | None = None) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise LayoutError(f"{path} must be a table")
    if fields is not None and (unknown := value.keys() - fields):
        raise LayoutError(f"{path} has unknown fields: {', '.join(sorted(unknown))}")
    return value


def _pixel_range(value: object, count: int, path: str) -> range:
    if type(value) is int:
        first = last = value
    elif isinstance(value, str) and (match := re.fullmatch(r"([0-9]+)\s*-\s*([0-9]+)", value)):
        try:
            first, last = map(int, match.groups())
        except ValueError as error:
            raise LayoutError(f"{path} range endpoints must be within 1–{count}") from error
    else:
        raise LayoutError(f"{path} entries must be integers or ranges such as '1-3'")
    if not (1 <= first <= count and 1 <= last <= count):
        raise LayoutError(f"{path} indices must be within 1–{count}")
    step = 1 if first <= last else -1
    return range(first, last + step, step)
