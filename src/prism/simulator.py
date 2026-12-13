"""Scripted printer snapshots and an LED backend that writes to a terminal."""

import asyncio
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from math import ceil
from typing import TextIO

from prism.effects import RGB, SCANNER_STEP_SECONDS, Effect, Frame, Pattern, progress_frame, render
from prism.layout import Device, DeviceKind, Layout, Zone
from prism.state import (
    Activity,
    Job,
    Lifecycle,
    PrinterSnapshot,
    State,
    active_conditions,
    primary_state,
)
from prism.theme import JOB_ANIMATION_INTERVAL, JOB_ANIMATION_STATES, job_zone_effect, zone_effect

READY = Lifecycle.READY
SCENES = {
    "disconnected": PrinterSnapshot(Lifecycle.DISCONNECTED),
    "startup": PrinterSnapshot(Lifecycle.STARTUP),
    "unknown": PrinterSnapshot(READY, job=None),
    "idle": PrinterSnapshot(READY),
    "heating": PrinterSnapshot(READY, heating=True),
    "homing": PrinterSnapshot(READY, activity=Activity.HOMING),
    "gantry-levelling": PrinterSnapshot(READY, activity=Activity.GANTRY_LEVELLING),
    "bed-meshing": PrinterSnapshot(READY, activity=Activity.BED_MESHING),
    "purging": PrinterSnapshot(READY, job=Job.PRINTING, activity=Activity.PURGING),
    "z-calibration": PrinterSnapshot(READY, activity=Activity.Z_CALIBRATION),
    "printing": PrinterSnapshot(READY, job=Job.PRINTING, heating=True, progress=0.5),
    "paused": PrinterSnapshot(READY, job=Job.PAUSED),
    "filament-change": PrinterSnapshot(READY, job=Job.PAUSED, activity=Activity.FILAMENT_CHANGE),
    "complete": PrinterSnapshot(READY, job=Job.COMPLETE, cooling=True),
    "cooling": PrinterSnapshot(READY, cooling=True),
    "cancelled": PrinterSnapshot(READY, job=Job.CANCELLED),
    "error": PrinterSnapshot(READY, job=Job.ERROR, heating=True),
    "shutdown": PrinterSnapshot(Lifecycle.SHUTDOWN),
}
DEMO = (
    "startup",
    "idle",
    "heating",
    "gantry-levelling",
    "printing",
    "paused",
    "complete",
    "cooling",
    "shutdown",
)
DEFAULT_LAYOUT = Layout(
    devices=(Device("logo", 3), Device("chamber", 6)),
    zones=(
        Zone("logo", tuple(("logo", index) for index in range(1, 4))),
        Zone("chamber", tuple(("chamber", index) for index in range(1, 7))),
    ),
)
FRAME_INTERVAL = SCANNER_STEP_SECONDS


def hex_colour(colour: RGB) -> str:
    return "#{:02X}{:02X}{:02X}".format(*colour)


def render_zones(
    layout: Layout,
    effects: Mapping[str, Effect],
    elapsed: float,
    *,
    progress: float | None = None,
    smooth_scanner: bool = False,
) -> dict[str, Frame]:
    frames = {}
    for zone in layout.zones:
        effect = effects[zone.name]
        size = len(zone.pixels)
        if zone.progress_bar and progress is not None:
            frames[zone.name] = progress_frame(effect.colour, progress, size)
        else:
            frames[zone.name] = render(effect, size, elapsed, smooth_scanner=smooth_scanner)
    return frames


@dataclass(slots=True)
class TerminalLEDs:
    stream: TextIO
    colour: bool

    def show(
        self,
        elapsed: float,
        frames: Mapping[str, Sequence[RGB | None]],
        patterns: Mapping[str, str] | None = None,
    ) -> None:
        zones = []
        for name, frame in frames.items():
            pixels = " ".join(self.pixel(pixel) if pixel is not None else "--" for pixel in frame)
            label = f"{name} [{patterns[name]}]" if patterns is not None else name
            zones.append(f"{label} {pixels}")
        print(f"  {elapsed:.2f}s  " + "  |  ".join(zones), file=self.stream, flush=True)

    def pixel(self, colour: RGB) -> str:
        if self.colour:
            red, green, blue = colour
            return f"\x1b[48;2;{red};{green};{blue}m  \x1b[0m"
        return hex_colour(colour)


async def simulate(
    snapshots: Iterable[PrinterSnapshot],
    output: TerminalLEDs,
    *,
    play: bool,
    layout: Layout = DEFAULT_LAYOUT,
    show_devices: bool = False,
    animate: bool = False,
) -> None:
    """Show a few frames per scene and a full round trip for scanner effects."""
    for snapshot in snapshots:
        conditions = active_conditions(snapshot)
        state = primary_state(conditions)
        labels = ", ".join(sorted(conditions))
        print(f"{state} (conditions: {labels})", file=output.stream)
        job_preview = animate and state in JOB_ANIMATION_STATES
        effects = {
            zone.name: job_zone_effect(state, zone)
            if job_preview
            else zone_effect(state, zone.name)
            for zone in layout.zones
        }
        progress = (snapshot.progress or 0.0) if state is State.PRINTING else None
        patterns = {
            zone.name: "progress"
            if zone.progress_bar and progress is not None
            else effects[zone.name].pattern
            for zone in layout.zones
        }
        interval = JOB_ANIMATION_INTERVAL if job_preview else FRAME_INTERVAL
        duration = 3 * interval
        for zone in layout.zones:
            effect = effects[zone.name]
            if effect.pattern is Pattern.SCANNER and effect.is_animated(len(zone.pixels)):
                duration = max(
                    duration, 2 * (len(zone.pixels) - 1) * SCANNER_STEP_SECONDS / effect.speed
                )
            elif (
                job_preview
                and effect.pattern is Pattern.PULSE
                and effect.is_animated(len(zone.pixels))
            ):
                duration = max(duration, 1 / effect.speed)
        sample_count = ceil(duration / interval) + 1
        for sample in range(sample_count):
            elapsed = sample * interval
            frames = render_zones(layout, effects, elapsed, progress=progress)
            if show_devices:
                routed = layout.route(frames)
                devices = {}
                for device in layout.devices:
                    pixels = tuple(
                        routed[device.name].get(index)
                        for index in range(1, device.pixel_count + 1)
                    )
                    if device.kind is DeviceKind.PWM:
                        pixels = tuple(
                            (max(pixel),) * 3 if pixel is not None else None for pixel in pixels
                        )
                    devices[device.name] = pixels
                output.show(elapsed, devices)
            else:
                output.show(elapsed, frames, patterns)
            if play:
                await asyncio.sleep(interval)
