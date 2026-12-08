"""Exercise one NeoPixel on an idle Klipper printer and restore its colour."""

import asyncio
from dataclasses import dataclass
from typing import Any

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, InvalidURI, WebSocketException

from prism.klipper_led import RGBW, format_set_led, neopixel_target, read_rgbw
from prism.layout import LayoutError
from prism.moonraker import (
    JsonRpc,
    MoonrakerError,
    list_printer_objects,
    query_status,
    read_lifecycle,
)
from prism.state import Job, Lifecycle

TEST_SECONDS = 3
TRANSPORT_ERRORS = (OSError, TimeoutError, WebSocketException)
TEST_GREEN = (0.0, 0.15, 0.0, 0.0)
TEST_RED = (0.15, 0.0, 0.0, 0.0)


@dataclass(frozen=True, slots=True)
class Pixel:
    object_name: str
    index: int

    @property
    def target(self) -> str:
        return neopixel_target(self.object_name)

    def read(self, status: dict[str, Any]) -> tuple[RGBW, int]:
        fields = status.get(self.object_name)
        colours = fields.get("color_data") if isinstance(fields, dict) else None
        if not isinstance(colours, list) or not colours:
            raise MoonrakerError(f"{self.object_name!r} did not report colour data")
        if self.index > len(colours):
            raise MoonrakerError(f"{self.object_name!r} only has {len(colours)} pixels")
        colour = read_rgbw(colours[self.index - 1])
        if colour is None:
            raise MoonrakerError(
                f"{self.object_name!r} pixel {self.index} has invalid colour data"
            )
        return colour, len(colours)


async def led_test(url: str, pixel: Pixel, api_key: str | None = None) -> tuple[RGBW, RGBW]:
    """Return the test and restored colours, verified through Klipper status."""
    target = pixel.target
    if pixel.index < 1:
        raise LayoutError("pixel index must be at least 1")
    headers = {"X-Api-Key": api_key} if api_key else None

    try:
        async with connect(url, additional_headers=headers, proxy=None, close_timeout=2) as socket:
            rpc = JsonRpc(socket)
            objects = await _available_objects(rpc, pixel)
            fields = {
                pixel.object_name: ["color_data"],
                "print_stats": ["state"],
                "idle_timeout": ["state"],
            }
            for name, field in (("pause_resume", "is_paused"), ("virtual_sdcard", "is_active")):
                if name in objects:
                    fields[name] = [field]
            status = await query_status(rpc, fields)
            _require_idle(status, objects)

            saved, count = pixel.read(status)
            trial = TEST_RED if saved == TEST_GREEN else TEST_GREEN
            test_verified = False
            failure = None
            try:
                await _write_and_verify(rpc, pixel, target, trial, count)
                test_verified = True
                await asyncio.sleep(TEST_SECONDS)
            except (*TRANSPORT_ERRORS, MoonrakerError) as error:
                failure = error
            finally:
                try:
                    try:
                        await _restore(
                            rpc, pixel, target, saved, trial, count, write_saved=not test_verified
                        )
                    except TRANSPORT_ERRORS:
                        async with connect(
                            url,
                            additional_headers=headers,
                            proxy=None,
                            open_timeout=5,
                            close_timeout=2,
                        ) as retry:
                            recovery = JsonRpc(retry)
                            await _available_objects(recovery, pixel)
                            await _restore(
                                recovery,
                                pixel,
                                target,
                                saved,
                                trial,
                                count,
                                write_saved=not test_verified,
                            )
                except (*TRANSPORT_ERRORS, MoonrakerError) as error:
                    raise MoonrakerError(
                        f"Could not verify restoration of {pixel.object_name!r} pixel "
                        f"{pixel.index} to RGBW {saved}: {error}"
                    ) from error
            if failure is not None:
                raise MoonrakerError(
                    f"LED test did not complete ({failure}). Verified saved RGBW {saved}."
                ) from failure
            return trial, saved
    except InvalidURI as error:
        raise MoonrakerError("expected a ws:// or wss:// Moonraker WebSocket URL") from error
    except InvalidStatus as error:
        raise MoonrakerError(f"Moonraker returned HTTP {error.response.status_code}") from error
    except TRANSPORT_ERRORS as error:
        raise MoonrakerError(f"LED test interrupted ({type(error).__name__})") from error


async def _available_objects(rpc: JsonRpc, pixel: Pixel) -> set[str]:
    lifecycle = read_lifecycle(await rpc.call("server.info"))
    if lifecycle is not Lifecycle.READY:
        raise MoonrakerError(f"Klipper is {lifecycle}. Testing requires a ready printer.")
    objects = await list_printer_objects(rpc)
    if pixel.object_name not in objects:
        raise MoonrakerError(f"Klipper did not list {pixel.object_name!r}")
    if any(name.casefold() == "gcode_macro set_led" for name in objects):
        raise MoonrakerError(
            "A printer macro overrides SET_LED. Testing requires the native command."
        )
    return objects


def _require_idle(status: dict[str, Any], objects: set[str]) -> None:
    job = status.get("print_stats", {}).get("state")
    activity = status.get("idle_timeout", {}).get("state")
    if job not in (Job.STANDBY, Job.COMPLETE, Job.CANCELLED) or activity not in ("Idle", "Ready"):
        raise MoonrakerError(
            f"Printer must be idle to test an LED (job={job!r}, activity={activity!r})"
        )
    for name, field in (("pause_resume", "is_paused"), ("virtual_sdcard", "is_active")):
        if name in objects and status.get(name, {}).get(field) is not False:
            raise MoonrakerError(f"Printer reports active or unavailable {name}.{field}")


async def _current_colour(rpc: JsonRpc, pixel: Pixel, count: int) -> RGBW:
    colour, observed_count = pixel.read(
        await query_status(rpc, {pixel.object_name: ["color_data"]})
    )
    if observed_count != count:
        raise MoonrakerError(f"{pixel.object_name!r} changed pixel count during the test")
    return colour


async def _write_and_verify(
    rpc: JsonRpc, pixel: Pixel, target: str, colour: RGBW, count: int, *, exact: bool = False
) -> None:
    command = format_set_led(target, colour, index=pixel.index, exact=exact)
    if await rpc.request("printer.gcode.script", script=command) != "ok":
        raise MoonrakerError("Moonraker did not acknowledge the LED command")
    observed = await _current_colour(rpc, pixel, count)
    if observed != colour:
        raise MoonrakerError(f"Klipper reported RGBW {observed} after writing {colour}")


async def _restore(
    rpc: JsonRpc,
    pixel: Pixel,
    target: str,
    saved: RGBW,
    trial: RGBW,
    count: int,
    *,
    write_saved: bool,
) -> None:
    current = await _current_colour(rpc, pixel, count)
    if current == saved and not write_saved:
        return
    if current not in (saved, trial):
        raise MoonrakerError(
            f"{pixel.object_name!r} pixel {pixel.index} changed to RGBW {current} during testing. "
            f"The saved RGBW value was {saved}."
        )
    # A lost test reply can leave a write pending even if the saved colour is still visible.
    await _write_and_verify(rpc, pixel, target, saved, count, exact=True)
