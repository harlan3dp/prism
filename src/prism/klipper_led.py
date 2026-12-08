"""Build Klipper lighting commands from rendered Prism zones."""

import re
from collections.abc import Mapping
from decimal import Decimal
from math import isclose

from prism.effects import Frame
from prism.layout import Device, DeviceKind, Layout, LayoutError

NEOPIXEL_NAME = re.compile(r"neopixel ([A-Za-z0-9_.-]+)")
PWM_NAME = re.compile(r"output_pin ([A-Za-z0-9_.-]+)")
RGBW = tuple[float, float, float, float]
OutputValue = RGBW | float


def output_matches(left: OutputValue, right: OutputValue) -> bool:
    if isinstance(left, float) and isinstance(right, float):
        return isclose(left, right, rel_tol=1e-9, abs_tol=1e-12)
    return left == right


def read_rgbw(value: object) -> RGBW | None:
    if (
        isinstance(value, list)
        and len(value) == 4
        and all(type(channel) in (int, float) and 0 <= channel <= 1 for channel in value)
    ):
        red, green, blue, white = value
        return red, green, blue, white
    return None


def neopixel_target(object_name: str) -> str:
    match = NEOPIXEL_NAME.fullmatch(object_name)
    if match is None:
        raise LayoutError(
            f"{object_name!r} needs a full NeoPixel object name, such as 'neopixel sb_leds'"
        )
    return match[1]


def output_target(device: Device) -> str:
    if device.kind is DeviceKind.NEOPIXEL:
        return neopixel_target(device.name)
    match = PWM_NAME.fullmatch(device.name)
    if match is None:
        raise LayoutError(
            f"{device.name!r} needs a full PWM object name such as 'output_pin chamber'"
        )
    return match[1]


def plan_led_commands(layout: Layout, frames: Mapping[str, Frame]) -> tuple[str, ...]:
    """Build commands for one lighting frame, preserving unassigned outputs."""
    routed = output_frame(layout, frames)
    commands = []
    for device in layout.devices:
        pixels = routed[device.name]
        if not pixels:
            continue
        indices = sorted(pixels)
        first_colour = pixels[indices[0]]
        if len(indices) == device.pixel_count and all(
            colour == first_colour for colour in pixels.values()
        ):
            commands.append(format_output(device, first_colour))
            continue
        for index in indices:
            commands.append(
                format_output(device, pixels[index], index=index, transmit=index == indices[-1])
            )
    return tuple(commands)


def output_frame(layout: Layout, frames: Mapping[str, Frame]) -> dict[str, dict[int, OutputValue]]:
    """Resolve logical RGB pixels to rounded RGBW channels or a PWM duty cycle."""
    routed = layout.route(frames)
    prefer_white = {pixel for zone in layout.zones if zone.prefer_white for pixel in zone.pixels}
    output: dict[str, dict[int, OutputValue]] = {}
    for device in layout.devices:
        pixels: dict[int, OutputValue] = {}
        for index, (red, green, blue) in routed[device.name].items():
            if device.kind is DeviceKind.PWM:
                pixels[index] = round(max(red, green, blue) / 255, 2)
            elif (
                (device.name, index) in prefer_white
                and device.color_order is not None
                and "W" in device.color_order[index - 1]
                and red == green == blue
            ):
                pixels[index] = (0.0, 0.0, 0.0, round(red / 255, 2))
            else:
                pixels[index] = (
                    round(red / 255, 2),
                    round(green / 255, 2),
                    round(blue / 255, 2),
                    0.0,
                )
        output[device.name] = pixels
    return output


def format_output(
    device: Device,
    value: OutputValue,
    *,
    index: int | None = None,
    transmit: bool = True,
    exact: bool = False,
) -> str:
    target = output_target(device)
    if device.kind is DeviceKind.PWM:
        if not isinstance(value, float) or not 0 <= value <= 1:
            raise LayoutError(f"{device.name!r} requires a PWM duty cycle from zero to one")
        scaled = Decimal(str(value)) * Decimal(str(device.scale))
        return f"SET_PIN PIN={target} VALUE={format(scaled.normalize(), 'f')}"
    if not isinstance(value, tuple):
        raise LayoutError(f"{device.name!r} requires RGBW channels")
    return format_set_led(target, value, index=index, transmit=transmit, exact=exact)


def format_set_led(
    name: str,
    colour: RGBW,
    *,
    index: int | None = None,
    transmit: bool = True,
    exact: bool = False,
) -> str:
    red, green, blue, white = (str(channel) if exact else f"{channel:.2f}" for channel in colour)
    target = f"LED={name}" if index is None else f"LED={name} INDEX={index}"
    white_channel = f" WHITE={white}" if colour[3] else ""
    return (
        f"SET_LED {target} RED={red} GREEN={green} BLUE={blue}{white_channel} "
        f"TRANSMIT={int(transmit)} SYNC=0"
    )
