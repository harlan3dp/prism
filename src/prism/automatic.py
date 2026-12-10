"""Drive job lighting and bounded animations from Moonraker status."""

import asyncio
from collections.abc import AsyncIterator, Callable, Collection, Iterable, Iterator
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from dataclasses import dataclass, field, replace
from math import isfinite
from typing import Any

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from prism.effects import progress_levels
from prism.klipper_effect import PauseEffect
from prism.klipper_led import (
    OutputValue,
    format_output,
    output_frame,
    output_matches,
    output_target,
    read_rgbw,
)
from prism.layout import Device, DeviceKind, Layout, LayoutError, parse_color_order
from prism.moonraker import (
    LIFECYCLE_EVENTS,
    JsonRpc,
    MoonrakerError,
    list_printer_objects,
    query_status,
    watch_printer,
)
from prism.print_start import PrintStartHandoff
from prism.profiles import EffectMap, resolve_effect
from prism.simulator import render_zones
from prism.state import Job, Lifecycle, PrinterSnapshot, State, read_print_progress
from prism.theme import JOB_ANIMATION_INTERVAL

MAX_COMMANDS_PER_BATCH = 4
BATCH_INTERVAL = 0.5
ANIMATION_INTERVAL = JOB_ANIMATION_INTERVAL
LED_ACK_TIMEOUT = 120
NEOPIXEL_VERIFY_TIMEOUT = 1.5
PWM_VERIFY_TIMEOUT = 5
STATUS_FIELDS = {"webhooks": ["state"], "print_stats": ["state"]}
JOB_COLOURS = {
    Job.STANDBY: State.IDLE,
    Job.COMPLETE: State.IDLE,
    Job.CANCELLED: State.IDLE,
    Job.PRINTING: State.PRINTING,
    Job.PAUSED: State.PAUSED,
    Job.ERROR: State.ERROR,
}


@dataclass(frozen=True, slots=True)
class PixelChange:
    index: int
    before: OutputValue
    after: OutputValue


@dataclass(frozen=True, slots=True)
class Batch:
    device: Device
    changes: tuple[PixelChange, ...]
    commands: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TrialPixel:
    saved: OutputValue
    before: OutputValue
    after: OutputValue
    pending: bool

    def owns(self, colour: OutputValue) -> bool:
        return output_matches(colour, self.after) or (
            self.pending and output_matches(colour, self.before)
        )


TrialLog = dict[str, dict[int, TrialPixel]]


def selected_layout(layout: Layout, names: Collection[str]) -> Layout:
    """Restrict automatic updates to explicitly selected lighting devices."""
    by_name = {device.name: device for device in layout.devices}
    if not names:
        raise LayoutError("select at least one lighting device")
    for name in names:
        if name not in by_name:
            raise LayoutError(f"{name!r} is not in the layout")
        output_target(by_name[name])

    devices = tuple(device for device in layout.devices if device.name in names)
    zones = []
    for zone in layout.zones:
        pixels = tuple(pixel for pixel in zone.pixels if pixel[0] in names)
        if pixels:
            zones.append(replace(zone, pixels=pixels))
    assigned = {device for zone in zones for device, _ in zone.pixels}
    for device in devices:
        if device.name not in assigned:
            raise LayoutError(f"{device.name!r} has no pixels assigned to a zone")
    return Layout(devices, tuple(zones))


def steady_batches(
    layout: Layout,
    state: State,
    status: dict[str, dict[str, Any]],
    *,
    progress: float | None = None,
    elapsed: float | None = None,
    overrides: EffectMap | None = None,
) -> Iterator[Batch]:
    """Diff the next colour against Klipper, batching changed pixels per device."""
    effects = {
        zone.name: resolve_effect(state, zone, overrides, animate=elapsed is not None)
        for zone in layout.zones
    }
    progress = (progress or 0.0) if state is State.PRINTING else None
    routed = output_frame(layout, render_zones(layout, effects, elapsed or 0.0, progress=progress))
    for device in layout.devices:
        current_colours = _device_values(device, status)
        changes = []
        for index, colour in sorted(routed[device.name].items()):
            current = current_colours[index - 1]
            if not output_matches(current, colour):
                changes.append(PixelChange(index, current, colour))
        yield from _group_changes(device, changes)


def _device_fields(device: Device) -> list[str]:
    return ["value"] if device.kind is DeviceKind.PWM else ["color_data"]


def _device_values(device: Device, status: dict[str, dict[str, Any]]) -> list[OutputValue]:
    fields = status.get(device.name, {})
    if device.kind is DeviceKind.PWM:
        value = fields.get("value")
        if type(value) not in (int, float) or not 0 <= value <= 1:
            raise MoonrakerError(f"{device.name!r} did not report a normalized PWM duty cycle")
        return [float(value)]
    reported = fields.get("color_data")
    if not isinstance(reported, list) or len(reported) != device.pixel_count:
        raise MoonrakerError(
            f"{device.name!r} did not report the layout's {device.pixel_count} pixels"
        )
    colours = []
    for index, value in enumerate(reported, start=1):
        colour = read_rgbw(value)
        if colour is None:
            raise MoonrakerError(f"{device.name!r} pixel {index} has invalid colour data")
        colours.append(colour)
    return colours


def _group_changes(
    device: Device, changes: list[PixelChange], *, exact: bool = False
) -> Iterator[Batch]:
    if (
        changes
        and len(changes) == device.pixel_count
        and all(pixel.after == changes[0].after for pixel in changes)
    ):
        yield Batch(
            device, tuple(changes), (format_output(device, changes[0].after, exact=exact),)
        )
        return
    for start in range(0, len(changes), MAX_COMMANDS_PER_BATCH):
        pixels = tuple(changes[start : start + MAX_COMMANDS_PER_BATCH])
        yield Batch(
            device,
            pixels,
            tuple(
                format_output(
                    device,
                    pixel.after,
                    index=pixel.index,
                    transmit=pixel.index == pixels[-1].index,
                    exact=exact,
                )
                for pixel in pixels
            ),
        )


def _frame_key(
    layout: Layout, state: State, progress: float | None
) -> tuple[State, tuple[int, ...]]:
    steps = (
        ()
        if state is not State.PRINTING
        else tuple(
            progress_levels(progress or 0.0, len(zone.pixels))
            for zone in layout.zones
            if zone.progress_bar
        )
    )
    return state, steps


def _still_current(
    rpc: JsonRpc,
    status: dict[str, dict[str, Any]],
    layout: Layout,
    expected: tuple[State, tuple[int, ...]],
) -> bool:
    job = status.get("print_stats", {}).get("state")
    state = JOB_COLOURS.get(job) if isinstance(job, str) else None
    return (
        _klipper_ready(rpc, status)
        and state is not None
        and _frame_key(layout, state, read_print_progress(status)) == expected
    )


def _klipper_ready(rpc: JsonRpc, status: dict[str, dict[str, Any]]) -> bool:
    # The writer queries current status rather than applying subscription deltas.
    lifecycle = None
    while rpc.notifications:
        method = rpc.notifications.popleft().get("method")
        if isinstance(method, str) and method in LIFECYCLE_EVENTS:
            lifecycle = LIFECYCLE_EVENTS[method]
    return lifecycle in (None, Lifecycle.READY) and (
        status.get("webhooks", {}).get("state") == Lifecycle.READY
    )


@dataclass(slots=True)
class AutomaticOutput:
    layout: Layout
    url: str
    apply: bool
    report: Callable[[str], None]
    api_key: str | None
    overrides: EffectMap | None = None
    pause_effect: PauseEffect | None = None
    print_start: PrintStartHandoff | None = None
    next_batch: float = field(default=0.0, init=False)
    outputs_validated: bool = field(default=False, init=False)

    @asynccontextmanager
    async def writer(self) -> AsyncIterator[JsonRpc]:
        headers = {"X-Api-Key": self.api_key} if self.api_key else None
        try:
            async with connect(self.url, additional_headers=headers, proxy=None) as socket:
                rpc = JsonRpc(socket)
                await _validate_devices(rpc, self.layout.devices)
                yield rpc
        except (OSError, TimeoutError, WebSocketException) as error:
            raise MoonrakerError(
                f"LED update connection interrupted ({type(error).__name__}). Output stopped."
            ) from error

    async def update(
        self,
        state: State,
        trial: TrialLog | None = None,
        *,
        progress: float | None = None,
        elapsed: float | None = None,
        report_frame: bool = True,
        writer: JsonRpc | None = None,
    ) -> bool:
        """Return false when fresher telemetry supersedes the proposed update."""
        if writer is not None:
            return await self._update_frame(writer, state, trial, progress, elapsed, report_frame)
        async with self.writer() as rpc:
            return await self._update_frame(rpc, state, trial, progress, elapsed, report_frame)

    async def _update_frame(
        self,
        rpc: JsonRpc,
        state: State,
        trial: TrialLog | None,
        progress: float | None,
        elapsed: float | None,
        report_frame: bool,
    ) -> bool:
        expected = _frame_key(self.layout, state, progress)
        status_fields = dict(STATUS_FIELDS)
        if self.print_start is not None:
            status_fields.update(self.print_start.status_fields())
        if expected[1]:
            status_fields["virtual_sdcard"] = ["progress"]
        fields = {device.name: _device_fields(device) for device in self.layout.devices}
        effect = self.pause_effect
        if effect is not None:
            status_fields[effect.object_name] = ["enabled"]
        status = await query_status(rpc, {**status_fields, **fields})
        if not self._frame_is_current(rpc, status, expected):
            self.outputs_validated = False
            return False
        if not self.outputs_validated:
            await _validate_output_settings(rpc, self.layout)
            if effect is not None:
                await effect.validate(rpc)
            if not _klipper_ready(rpc, status):
                return False
            self.outputs_validated = True
        if effect is not None:
            if effect.enabled(status) and effect.saved is None:
                raise MoonrakerError(f"{effect.object_name!r} is already controlled elsewhere")
            if state is State.PAUSED:
                if not self.apply:
                    self.report(f"paused: would start {effect.object_name!r} (read-only)")
                    return True
                if effect.saved is not None and effect.enabled(status):
                    return True
                await self._wait_to_send()
                fresh = await query_status(rpc, {**status_fields, **fields})
                if not self._frame_is_current(rpc, fresh, expected):
                    return False
                if effect.enabled(fresh):
                    raise MoonrakerError(
                        f"{effect.object_name!r} became active before Prism started it"
                    )
                if effect.saved is None:
                    before = _device_values(effect.device, fresh)
                    logged = (trial or {}).get(effect.device.name, {})
                    effect.saved = {
                        index: prior.saved
                        if (prior := logged.get(index)) and prior.owns(colour)
                        else colour
                        for index, colour in enumerate(before, start=1)
                    }
                await self._effect_command(rpc, start=True)
                self.report(f"paused: started {effect.object_name!r}")
                return True
            if effect.saved is not None:
                await self._stop_effect(rpc, trial)
                status = await query_status(rpc, {**status_fields, **fields})
                if not self._frame_is_current(rpc, status, expected):
                    return False
        batches = tuple(
            steady_batches(
                self.layout,
                state,
                status,
                progress=progress,
                elapsed=elapsed,
                overrides=self.overrides,
            )
        )
        commands = sum(len(batch.commands) for batch in batches)
        if not self.apply:
            if commands or report_frame:
                self.report(f"{state}: {commands} planned LED commands (read-only)")
            for batch in batches:
                for line in batch.commands:
                    self.report(line)
            return True

        for batch in batches:
            await self._wait_to_send()
            fresh_fields = dict(status_fields)
            if trial is not None:
                fresh_fields[batch.device.name] = _device_fields(batch.device)
            fresh = await query_status(rpc, fresh_fields)
            if not self._frame_is_current(rpc, fresh, expected):
                self.outputs_validated = False
                return False
            if effect is not None and effect.enabled(fresh):
                raise MoonrakerError(
                    f"{effect.object_name!r} became active before a direct LED write"
                )
            if trial is not None:
                colours = _device_values(batch.device, fresh)
                if any(
                    not output_matches(colours[pixel.index - 1], pixel.before)
                    for pixel in batch.changes
                ):
                    self.report(f"{state}: LED colours changed while preparing the update")
                    return False
                _record_pending(trial, batch)
            await self._send(rpc, batch, trial)
        if report_frame:
            self.report(f"{state}: {commands} LED commands applied")
        return True

    def _frame_is_current(
        self, rpc: JsonRpc, status: dict, expected: tuple[State, tuple[int, ...]]
    ) -> bool:
        return _still_current(rpc, status, self.layout, expected) and (
            self.print_start is None or self.print_start.permits(status)
        )

    async def _cleanup_status(self, rpc: JsonRpc, fields: dict[str, list[str]]) -> dict:
        if self.print_start is not None:
            fields = {**fields, **self.print_start.status_fields()}
        status = await query_status(rpc, fields)
        if self.print_start is not None and not self.print_start.permits(status):
            raise MoonrakerError("Waiting for PRINT_START handoff. Cleanup was not submitted.")
        return status

    async def _wait_to_send(self) -> None:
        await asyncio.sleep(max(0.0, self.next_batch - asyncio.get_running_loop().time()))

    async def _send(
        self, rpc: JsonRpc, batch: Batch, trial: TrialLog | None = None, *, shield: bool = False
    ) -> None:
        self.next_batch = asyncio.get_running_loop().time() + BATCH_INTERVAL

        async def submit() -> None:
            try:
                reply = await rpc.request(
                    "printer.gcode.script",
                    timeout=LED_ACK_TIMEOUT,
                    script="\n".join(batch.commands),
                )
            except TimeoutError as error:
                raise MoonrakerError(
                    f"Klipper did not acknowledge the LED update within {LED_ACK_TIMEOUT:g}s. "
                    "The command may still be queued."
                ) from error
            if reply != "ok":
                raise MoonrakerError("Moonraker did not acknowledge the LED update")
            if batch.device.kind is DeviceKind.PWM:
                await _verify_output(rpc, batch)
            if trial is not None:
                recorded = trial[batch.device.name]
                for pixel in batch.changes:
                    recorded[pixel.index] = replace(recorded[pixel.index], pending=False)

        if trial is None and not shield:
            await submit()
            return
        pending = asyncio.create_task(submit())
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError:
            self.report("Waiting for the in-flight LED update before restoration.")
            try:
                await pending
            except (OSError, WebSocketException, MoonrakerError) as error:
                self.report(f"LED update could not be confirmed: {error}")
            raise

    async def _effect_command(self, rpc: JsonRpc, *, start: bool) -> None:
        effect = self.pause_effect
        assert effect is not None
        setting = "RESTART=1" if start else "STOP=1"
        command = f"SET_LED_EFFECT EFFECT={effect.name} {setting}"
        # Shield effect commands even in continuous mode so STOP cannot race an in-flight start.
        await self._send(rpc, Batch(effect.device, (), (command,)), shield=True)
        status = await query_status(rpc, {"webhooks": ["state"], effect.object_name: ["enabled"]})
        if not _klipper_ready(rpc, status) or effect.enabled(status) is not start:
            raise MoonrakerError(f"Could not verify {command}")

    async def _stop_effect(self, rpc: JsonRpc, trial: TrialLog | None) -> None:
        effect = self.pause_effect
        assert effect is not None and effect.saved is not None
        await self._wait_to_send()
        status = await self._cleanup_status(rpc, {"webhooks": ["state"]})
        if not _klipper_ready(rpc, status):
            raise MoonrakerError(f"Klipper is unavailable while stopping {effect.object_name!r}")
        await self._effect_command(rpc, start=False)
        if trial is not None:
            status = await query_status(
                rpc, {"webhooks": ["state"], effect.device.name: ["color_data"]}
            )
            if not _klipper_ready(rpc, status):
                raise MoonrakerError("Klipper became unavailable after stopping the effect")
            stopped = _device_values(effect.device, status)
            trial[effect.device.name] = {
                index: TrialPixel(saved, stopped[index - 1], stopped[index - 1], pending=False)
                for index, saved in effect.saved.items()
            }
        effect.saved = None

    async def finish_effect(self, trial: TrialLog | None) -> None:
        effect = self.pause_effect
        if effect is not None and effect.saved is not None:
            try:
                async with self.writer() as rpc:
                    await effect.validate(rpc)
                    await self._stop_effect(rpc, trial)
            except MoonrakerError as error:
                raise MoonrakerError(
                    f"Could not confirm cleanup of {effect.object_name!r}: {error}. "
                    f"Saved colours: {effect.saved}"
                ) from error

    async def restore_trial(self, trial: TrialLog) -> None:
        if not trial:
            return
        headers = {"X-Api-Key": self.api_key} if self.api_key else None
        restored = preserved = 0
        try:
            async with connect(
                self.url, additional_headers=headers, proxy=None, open_timeout=5
            ) as socket:
                rpc = JsonRpc(socket)
                restore_layout = selected_layout(self.layout, trial)
                await _validate_devices(rpc, restore_layout.devices)
                await _validate_output_settings(rpc, restore_layout)
                for device in restore_layout.devices:
                    remaining = trial.get(device.name, {})
                    fields = {"webhooks": ["state"], device.name: _device_fields(device)}
                    while remaining:
                        await self._wait_to_send()
                        status = await self._cleanup_status(rpc, fields)
                        if not _klipper_ready(rpc, status):
                            raise MoonrakerError("Klipper became unavailable during restoration")
                        colours = _device_values(device, status)
                        changes = []
                        for index, pixel in sorted(remaining.items()):
                            current = colours[index - 1]
                            if output_matches(current, pixel.saved) and not pixel.pending:
                                del remaining[index]
                                restored += 1
                            elif pixel.pending and output_matches(current, pixel.before):
                                raise MoonrakerError(
                                    f"An update for {device.name!r} pixel {index} "
                                    "may still be queued"
                                )
                            elif pixel.owns(current):
                                changes.append(PixelChange(index, current, pixel.saved))
                            else:
                                del remaining[index]
                                preserved += 1
                        if not changes:
                            continue
                        batch = next(_group_changes(device, changes, exact=True))
                        await self._send(rpc, batch)
                        if device.kind is DeviceKind.NEOPIXEL:
                            await _verify_output(rpc, batch)
                        for pixel_change in batch.changes:
                            del remaining[pixel_change.index]
                            restored += 1
        except (OSError, TimeoutError, WebSocketException, MoonrakerError) as error:
            unverified = sum(len(pixels) for pixels in trial.values())
            detail = str(error) or type(error).__name__
            raise MoonrakerError(
                f"Could not verify restoration of {unverified} trial pixels: {detail}"
            ) from error
        pixels = "pixel" if restored == 1 else "pixels"
        changes = "change" if preserved == 1 else "changes"
        self.report(
            f"Trial ended. Restored {restored} {pixels} "
            f"and preserved {preserved} external {changes}."
        )


async def _verify_output(rpc: JsonRpc, batch: Batch) -> None:
    device = batch.device
    fields = {device.name: _device_fields(device), "webhooks": ["state"]}
    timeout = PWM_VERIFY_TIMEOUT if device.kind is DeviceKind.PWM else NEOPIXEL_VERIFY_TIMEOUT
    try:
        async with asyncio.timeout(timeout):
            while True:
                status = await query_status(rpc, fields)
                if not _klipper_ready(rpc, status):
                    raise MoonrakerError("Klipper became unavailable during output verification")
                values = _device_values(device, status)
                if all(
                    output_matches(values[pixel.index - 1], pixel.after) for pixel in batch.changes
                ):
                    return
                await asyncio.sleep(0.1)
    except TimeoutError as error:
        raise MoonrakerError(f"Timed out verifying the output of {device.name!r}") from error


async def _validate_devices(rpc: JsonRpc, devices: Iterable[Device]) -> None:
    objects = await list_printer_objects(rpc)
    macros = {name.casefold() for name in objects}
    for device in devices:
        if device.name not in objects:
            raise MoonrakerError(f"Klipper did not list {device.name!r}")
        command = "SET_PIN" if device.kind is DeviceKind.PWM else "SET_LED"
        if f"gcode_macro {command.lower()}" in macros:
            raise MoonrakerError(f"Automatic lighting requires Klipper's native {command}")


async def _validate_output_settings(rpc: JsonRpc, layout: Layout) -> None:
    names = {device.name for device in layout.devices if device.kind is DeviceKind.PWM} | {
        name for zone in layout.zones if zone.prefer_white for name, _ in zone.pixels
    }
    if not names:
        return
    status = await query_status(rpc, {"configfile": ["settings"]})
    settings = status.get("configfile", {}).get("settings")
    for device in layout.devices:
        if device.name not in names:
            continue
        section = settings.get(device.name) if isinstance(settings, dict) else None
        if not isinstance(section, dict):
            raise MoonrakerError(f"Klipper did not report settings for {device.name!r}")
        if device.kind is DeviceKind.PWM:
            if section.get("pwm") is not True or section.get("scale", 1.0) != device.scale:
                raise MoonrakerError(
                    f"{device.name!r} must be PWM with matching scale {device.scale} in Klipper"
                )
            continue
        try:
            actual = parse_color_order(
                section.get("color_order"), device.pixel_count, f"{device.name}.color_order"
            )
        except LayoutError as error:
            raise MoonrakerError(f"Could not verify NeoPixel channel order: {error}") from error
        if actual != device.color_order:
            raise MoonrakerError(
                f"{device.name!r} color_order differs from Klipper. "
                f"Layout: {device.color_order}, Klipper: {actual}."
            )


def _record_pending(trial: TrialLog, batch: Batch) -> None:
    recorded = trial.setdefault(batch.device.name, {})
    for pixel in batch.changes:
        previous = recorded.get(pixel.index)
        saved = previous.saved if previous and previous.owns(pixel.before) else pixel.before
        recorded[pixel.index] = TrialPixel(saved, pixel.before, pixel.after, pending=True)


async def drive_leds(
    output: AutomaticOutput,
    *,
    once: bool = False,
    trial_seconds: float | None = None,
    animate: bool = False,
) -> None:
    if animate and once:
        raise LayoutError("--animate requires continuous or timed trial mode")
    if output.pause_effect is not None and (once or animate):
        raise LayoutError(
            "--klipper-pause-effect requires continuous or timed mode without --animate"
        )
    if trial_seconds is None:
        try:
            await _drive_leds(output, once=once, animate=animate)
        finally:
            await output.finish_effect(None)
        return
    if not output.apply or once or not isfinite(trial_seconds) or trial_seconds <= 0:
        raise LayoutError(
            "trial duration must be positive and finite. Use --apply without --once."
        )
    trial: TrialLog = {}
    try:
        async with asyncio.timeout(trial_seconds) as timer:
            await _drive_leds(output, once=False, trial=trial, animate=animate)
    except TimeoutError:
        if not timer.expired():
            raise
        if not trial and (output.pause_effect is None or output.pause_effect.saved is None):
            output.report("Trial ended without attempting any pixel updates")
    finally:
        await output.finish_effect(trial)
        await output.restore_trial(trial)


async def _drive_leds(
    output: AutomaticOutput, *, once: bool, animate: bool, trial: TrialLog | None = None
) -> None:
    """Update selected LED devices as ready-state job conditions change."""
    previous = None
    writer = None
    reported_wait = False
    include_progress = any(zone.progress_bar for zone in output.layout.zones)
    async with (
        aclosing(
            watch_printer(
                output.url,
                output.api_key,
                include_progress=include_progress,
                include_print_start=output.print_start is not None,
            )
        ) as snapshots,
        aclosing(_lighting_frames(snapshots, output.layout, animate, output.overrides)) as frames,
        AsyncExitStack() as writers,
    ):
        async for snapshot, elapsed, tick in frames:
            allowed = output.print_start is None or output.print_start.observe(snapshot)
            state = _job_state(snapshot)
            animated = (
                animate
                and state is not None
                and _has_animation(output.layout, state, output.overrides)
            )
            if not animated and writer is not None:
                await writers.aclose()
                writer = None
            if state is None:
                if previous is not None:
                    output.report("LED output waiting for ready Klipper status")
                previous = None
                output.outputs_validated = False
                if once:
                    raise MoonrakerError("No ready Klipper job status is available for LED output")
                continue
            if not allowed:
                if once:
                    raise MoonrakerError("Waiting for PRINT_START handoff")
                if not reported_wait:
                    output.report("LED output waiting for PRISM_PRINT_START_DONE")
                    reported_wait = True
                previous = None
                continue
            reported_wait = False
            key = _frame_key(output.layout, state, snapshot.progress)
            if key == previous and not tick:
                continue
            if animated and writer is None:
                writer = await writers.enter_async_context(output.writer())
            applied = await output.update(
                state,
                trial,
                progress=snapshot.progress,
                elapsed=elapsed,
                report_frame=not tick,
                writer=writer,
            )
            if not applied and writer is not None:
                await writers.aclose()
                writer = None
            previous = key if applied else None
            if once:
                if previous is None:
                    raise MoonrakerError("Printer state changed while preparing the LED update")
                return


def _job_state(snapshot: PrinterSnapshot) -> State | None:
    return JOB_COLOURS.get(snapshot.job) if snapshot.lifecycle is Lifecycle.READY else None


def _has_animation(layout: Layout, state: State, overrides: EffectMap | None = None) -> bool:
    return any(
        resolve_effect(state, zone, overrides).is_animated(len(zone.pixels))
        for zone in layout.zones
        if not (state is State.PRINTING and zone.progress_bar)
    )


async def _lighting_frames(
    snapshots: AsyncIterator[PrinterSnapshot],
    layout: Layout,
    animate: bool,
    overrides: EffectMap | None = None,
) -> AsyncIterator[tuple[PrinterSnapshot, float | None, bool]]:
    if not animate:
        async for snapshot in snapshots:
            yield snapshot, None, False
        return

    loop = asyncio.get_running_loop()
    reader = asyncio.ensure_future(anext(snapshots, None))
    current = None
    state = None
    started = loop.time()
    next_tick = None
    try:
        while True:
            timeout = None if next_tick is None else max(0.0, next_tick - loop.time())
            done, _ = await asyncio.wait({reader}, timeout=timeout)
            now = loop.time()
            if done:
                current = reader.result()
                if current is None:
                    return
                reader = asyncio.ensure_future(anext(snapshots, None))
                new_state = _job_state(current)
                if new_state != state:
                    state = new_state
                    started = now
                    next_tick = (
                        now + ANIMATION_INTERVAL
                        if state is not None and _has_animation(layout, state, overrides)
                        else None
                    )
                yield current, now - started, False
            elif current is not None:
                # Skip missed ticks. A slow write never queues a backlog of frames.
                next_tick = now + ANIMATION_INTERVAL
                yield current, now - started, True
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
