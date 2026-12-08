"""Moonraker WebSocket transport, status observation and LED discovery."""

import asyncio
import json
import logging
from collections import deque
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
from math import isfinite
from random import uniform
from typing import Any, TypeGuard

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import InvalidStatus, InvalidURI, WebSocketException

from prism.layout import Layout
from prism.state import Job, Lifecycle, PrinterSnapshot

LOGGER = logging.getLogger(__name__)
LIFECYCLE_EVENTS = {
    "notify_klippy_ready": Lifecycle.READY,
    "notify_klippy_shutdown": Lifecycle.SHUTDOWN,
    "notify_klippy_disconnected": Lifecycle.DISCONNECTED,
}
REQUEST_TIMEOUT = 5
STARTUP_CHECK_INTERVAL = 2
LED_OBJECT_TYPES = frozenset({"led", "neopixel", "dotstar", "pca9533", "pca9632"})


class MoonrakerError(RuntimeError):
    """Moonraker rejected a request or returned an unsupported response."""


@dataclass(frozen=True, slots=True)
class KlipperLED:
    object_name: str
    pixel_count: int | None


class JsonRpc:
    """Read one socket, preserving events that arrive during a request."""

    def __init__(self, socket: ClientConnection) -> None:
        self.socket = socket
        self.request_id = 0
        self.notifications: deque[dict[str, Any]] = deque()

    async def receive(self) -> dict[str, Any]:
        try:
            message = json.loads(await self.socket.recv())
        except ValueError as error:
            raise MoonrakerError("invalid JSON response") from error
        if not isinstance(message, dict):
            raise MoonrakerError("expected a JSON-RPC message object")
        return message

    async def call(self, method: str, **params: object) -> dict[str, Any]:
        result = await self.request(method, **params)
        if not isinstance(result, dict):
            raise MoonrakerError(f"{method} did not return a result object")
        return result

    async def request(
        self, method: str, *, timeout: float = REQUEST_TIMEOUT, **params: object
    ) -> Any:
        self.request_id += 1
        request = {"jsonrpc": "2.0", "id": self.request_id, "method": method, "params": params}
        async with asyncio.timeout(timeout):
            await self.socket.send(json.dumps(request))
            while True:
                message = await self.receive()
                if message.get("id") == self.request_id:
                    if "result" not in message:
                        raise MoonrakerError(f"{method} did not return a result")
                    return message["result"]
                notification = message.get("method")
                if isinstance(notification, str) and (
                    notification == "notify_status_update" or notification in LIFECYCLE_EVENTS
                ):
                    self.notifications.append(message)

    async def next_event(self) -> dict[str, Any]:
        if self.notifications:
            return self.notifications.popleft()
        return await self.receive()


def read_lifecycle(info: dict[str, Any]) -> Lifecycle:
    try:
        return Lifecycle(info.get("klippy_state"))
    except ValueError as error:
        raise MoonrakerError("unsupported klippy_state in server.info") from error


def merge_status(cache: dict[str, dict[str, Any]], delta: dict[str, Any]) -> None:
    for name, fields in delta.items():
        if isinstance(fields, dict):
            cache.setdefault(name, {}).update(fields)


def is_temperature(value: object) -> TypeGuard[int | float]:
    return type(value) in (int, float) and -273.15 <= value <= 2000


def read_print_progress(status: dict[str, dict[str, Any]]) -> float | None:
    value = status.get("virtual_sdcard", {}).get("progress")
    return float(value) if type(value) in (float, int) and 0 <= value <= 1 else None


PRINT_START_OBJECT = "gcode_macro PRISM_PRINT_START_DONE"


def read_print_start_sequence(status: dict[str, dict[str, Any]]) -> int | None:
    value = status.get(PRINT_START_OBJECT, {}).get("sequence")
    return value if type(value) is int and value >= 0 else None


def to_snapshot(cache: dict[str, dict[str, Any]], heater_names: list[str]) -> PrinterSnapshot:
    raw_job = cache.get("print_stats", {}).get("state")
    try:
        job = Job(raw_job)
    except ValueError:
        job = None

    heating = False
    cooling = False
    for name in heater_names:
        fields = cache.get(name, {})
        current, target = fields.get("temperature"), fields.get("target")
        if is_temperature(current) and is_temperature(target):
            heating |= target > 0 and target - current >= 2
            cooling |= target == 0 and current >= 45
    return PrinterSnapshot(
        Lifecycle.READY,
        job=job,
        heating=heating,
        cooling=cooling,
        progress=read_print_progress(cache),
        print_start_sequence=read_print_start_sequence(cache),
    )


async def list_printer_objects(rpc: JsonRpc) -> set[str]:
    listed = (await rpc.call("printer.objects.list")).get("objects")
    if not isinstance(listed, list):
        raise MoonrakerError("printer.objects.list did not return an object list")
    return {name for name in listed if isinstance(name, str)}


async def query_status(rpc: JsonRpc, fields: dict[str, list[str]]) -> dict[str, dict[str, Any]]:
    result = await rpc.call("printer.objects.query", objects=fields)
    status = result.get("status")
    if not isinstance(status, dict):
        raise MoonrakerError("printer query did not return status")
    return {name: values for name, values in status.items() if isinstance(values, dict)}


async def discover_leds(url: str, api_key: str | None = None) -> tuple[KlipperLED, ...]:
    """Read Klipper's configured LED objects and the length of each colour buffer."""
    headers = {"X-Api-Key": api_key} if api_key else None
    try:
        async with connect(url, additional_headers=headers, proxy=None) as socket:
            rpc = JsonRpc(socket)
            lifecycle = read_lifecycle(await rpc.call("server.info"))
            if lifecycle is not Lifecycle.READY:
                raise MoonrakerError(
                    f"Klipper is {lifecycle}. LED discovery requires it to be ready."
                )
            names = sorted(
                name
                for name in await list_printer_objects(rpc)
                if name.partition(" ")[0] in LED_OBJECT_TYPES and name.partition(" ")[2]
            )
            if not names:
                return ()
            result = await rpc.call(
                "printer.objects.query", objects={name: ["color_data"] for name in names}
            )
            status = result.get("status")
            if not isinstance(status, dict):
                raise MoonrakerError("LED query did not return printer status")
            cache: dict[str, dict[str, Any]] = {}
            merge_status(cache, status)
            return tuple(
                KlipperLED(name, led_pixel_count(cache.get(name, {}).get("color_data")))
                for name in names
            )
    except InvalidURI as error:
        raise MoonrakerError("expected a ws:// or wss:// Moonraker WebSocket URL") from error
    except InvalidStatus as error:
        raise MoonrakerError(f"Moonraker returned HTTP {error.response.status_code}") from error
    except (OSError, TimeoutError, WebSocketException) as error:
        raise MoonrakerError(
            f"LED discovery could not reach Moonraker ({type(error).__name__})"
        ) from error


def led_pixel_count(colours: object) -> int | None:
    if (
        isinstance(colours, list)
        and colours
        and all(isinstance(colour, list) and len(colour) == 4 for colour in colours)
    ):
        return len(colours)
    return None


def layout_issues(layout: Layout, leds: tuple[KlipperLED, ...]) -> list[str]:
    """Require each layout device to match one distinct LED object of the same size."""
    by_name = {led.object_name: led for led in leds}
    by_short_name: dict[str, list[KlipperLED]] = {}
    for led in leds:
        by_short_name.setdefault(led.object_name.partition(" ")[2], []).append(led)

    issues = []
    assigned: dict[str, str] = {}
    for device in layout.devices:
        exact = by_name.get(device.name)
        candidates = [exact] if exact is not None else by_short_name.get(device.name, [])
        if not candidates:
            issues.append(f"{device.name!r}: no matching Klipper LED object")
            continue
        if len(candidates) > 1:
            names = ", ".join(led.object_name for led in candidates)
            issues.append(f"{device.name!r}: ambiguous match ({names}). Use a full object name.")
            continue

        led = candidates[0]
        if (owner := assigned.get(led.object_name)) is not None:
            issues.append(f"{device.name!r}: {led.object_name!r} is already mapped by {owner!r}")
        assigned.setdefault(led.object_name, device.name)
        if led.pixel_count is None:
            issues.append(f"{device.name!r}: {led.object_name!r} has an unknown pixel count")
        elif led.pixel_count != device.pixel_count:
            issues.append(
                f"{device.name!r}: layout declares {device.pixel_count} pixels, "
                f"but {led.object_name!r} reports {led.pixel_count}"
            )
    return issues


async def subscribe(
    rpc: JsonRpc, *, include_progress: bool = False, include_print_start: bool = False
) -> tuple[dict[str, Any], list[str]]:
    objects = await list_printer_objects(rpc)

    heaters = []
    if "heaters" in objects:
        discovery = await rpc.call(
            "printer.objects.query", objects={"heaters": ["available_heaters"]}
        )
        status: dict[str, dict[str, Any]] = {}
        if isinstance(discovery.get("status"), dict):
            merge_status(status, discovery["status"])
        available = status.get("heaters", {}).get("available_heaters")
        if isinstance(available, list):
            heaters = [name for name in available if isinstance(name, str) and name in objects]

    fields = {name: ["temperature", "target"] for name in heaters}
    if "print_stats" in objects:
        fields["print_stats"] = ["state"]
    if include_progress and "virtual_sdcard" in objects:
        fields["virtual_sdcard"] = ["progress"]
    if include_print_start and PRINT_START_OBJECT in objects:
        fields[PRINT_START_OBJECT] = ["sequence"]
    if not fields:
        return {"status": {}}, heaters
    return await rpc.call("printer.objects.subscribe", objects=fields), heaters


async def printer_updates(
    socket: ClientConnection, *, include_progress: bool = False, include_print_start: bool = False
) -> AsyncIterator[PrinterSnapshot]:
    """Discover supported fields and yield changes for one socket session."""
    rpc = JsonRpc(socket)
    lifecycle = read_lifecycle(await rpc.call("server.info"))
    cache: dict[str, dict[str, Any]] = {}
    heaters: list[str] = []
    eventtime = None
    previous = None
    refresh = True

    while True:
        if refresh:
            cache.clear()
            heaters = []
            eventtime = None
            if lifecycle is Lifecycle.READY:
                result, heaters = await subscribe(
                    rpc, include_progress=include_progress, include_print_start=include_print_start
                )
                if not isinstance(result.get("status"), dict):
                    raise MoonrakerError("subscription did not return an initial status")
                merge_status(cache, result["status"])
                timestamp = result.get("eventtime")
                if isinstance(timestamp, int | float):
                    eventtime = timestamp
            refresh = False

        # Apply events observed during discovery before publishing the snapshot.
        if not rpc.notifications:
            snapshot = (
                to_snapshot(cache, heaters)
                if lifecycle is Lifecycle.READY
                else PrinterSnapshot(lifecycle, job=None)
            )
            if snapshot != previous:
                previous = snapshot
                yield snapshot

        try:
            if lifecycle is Lifecycle.STARTUP:
                async with asyncio.timeout(STARTUP_CHECK_INTERVAL):
                    event = await rpc.next_event()
            else:
                event = await rpc.next_event()
        except TimeoutError:
            lifecycle = read_lifecycle(await rpc.call("server.info"))
            refresh = True
            continue

        method = event.get("method")
        if not isinstance(method, str):
            continue
        if method in LIFECYCLE_EVENTS:
            lifecycle = LIFECYCLE_EVENTS[method]
            refresh = True
            if lifecycle is not Lifecycle.READY:
                unavailable = PrinterSnapshot(lifecycle, job=None)
                if unavailable != previous:
                    previous = unavailable
                    yield unavailable
        elif method == "notify_status_update" and lifecycle is Lifecycle.READY:
            params = event.get("params")
            if not isinstance(params, list) or len(params) != 2:
                continue
            delta, timestamp = params
            if not isinstance(delta, dict) or not isinstance(timestamp, int | float):
                continue
            if isinstance(timestamp, float) and not isfinite(timestamp):
                continue
            if eventtime is not None and timestamp < eventtime:
                continue
            merge_status(cache, delta)
            eventtime = timestamp


async def watch_printer(
    url: str,
    api_key: str | None = None,
    *,
    include_progress: bool = False,
    include_print_start: bool = False,
) -> AsyncIterator[PrinterSnapshot]:
    """Reconnect after transport or protocol errors with bounded backoff."""
    headers = {"X-Api-Key": api_key} if api_key else None
    delay = 1.0
    previous = None
    while True:
        try:
            async with (
                connect(url, additional_headers=headers, proxy=None) as socket,
                aclosing(
                    printer_updates(
                        socket,
                        include_progress=include_progress,
                        include_print_start=include_print_start,
                    )
                ) as updates,
            ):
                async for snapshot in updates:
                    delay = 1.0
                    if snapshot != previous:
                        previous = snapshot
                        yield snapshot
        except InvalidURI as error:
            raise MoonrakerError("expected a ws:// or wss:// Moonraker WebSocket URL") from error
        except InvalidStatus as error:
            if error.response.status_code in {401, 403}:
                raise MoonrakerError("access denied by Moonraker; check authorization") from error
            LOGGER.warning("Moonraker returned HTTP %s. Retrying.", error.response.status_code)
        except (OSError, TimeoutError, WebSocketException, MoonrakerError) as error:
            LOGGER.warning(
                "Moonraker connection interrupted (%s). Retrying.", type(error).__name__
            )

        disconnected = PrinterSnapshot(Lifecycle.DISCONNECTED, job=None)
        if disconnected != previous:
            previous = disconnected
            yield disconnected
        await asyncio.sleep(uniform(delay / 2, delay))
        delay = min(30.0, delay * 2)
