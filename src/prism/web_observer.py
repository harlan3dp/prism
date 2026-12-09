"""Read the values reported by Moonraker; never plan or submit printer commands."""

import asyncio
import threading
from contextlib import suppress
from time import monotonic

from prism.klipper_led import read_rgbw
from prism.layout import DeviceKind, Layout
from prism.printer_profile import PrinterProfiles
from prism.simulator import hex_colour
from prism.state import Lifecycle, State, active_conditions, primary_state, to_snapshot

DEFAULT_HEATERS = ("extruder", "heater_bed")


def reported_devices(layout: Layout, status: dict) -> list[dict]:
    devices = []
    for device in layout.devices:
        fields = status.get(device.name, {})
        pixels: list[str | None] = []
        white: list[int | None] = []
        if device.kind is DeviceKind.PWM:
            value = fields.get("value")
            level = round(255 * value) if type(value) in (int, float) and 0 <= value <= 1 else None
            pixels.append(hex_colour((level,) * 3) if level is not None else None)
            white.append(None)
        else:
            data = fields.get("color_data")
            for index in range(device.pixel_count):
                colour = (
                    read_rgbw(data[index])
                    if isinstance(data, list) and len(data) == device.pixel_count
                    else None
                )
                if colour is None:
                    pixels.append(None)
                    white.append(None)
                else:
                    r, g, b, w = colour
                    pixels.append(
                        hex_colour(tuple(round(255 * min(1.0, c + w)) for c in (r, g, b)))
                    )
                    white.append(round(w * 100))
        devices.append(
            {"name": device.name, "kind": device.kind, "pixels": pixels, "white": white}
        )
    return devices


class Observer:
    def __init__(
        self, layout_name: str, layout: Layout, *, auto_profile: PrinterProfiles | None = None
    ) -> None:
        self.profile = (layout_name, layout)
        self.auto_profile = auto_profile
        self._latest: tuple[float, dict] | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def current(self) -> dict:
        with self._lock:
            if self._latest:
                received, payload = self._latest
                age = monotonic() - received
                if age < 4:
                    return {**payload, "age_seconds": int(age)}
        return self._payload("disconnected", [], {}, False)

    def _payload(self, state: str, conditions: list, status: dict, ready: bool) -> dict:
        name, layout = self.profile
        return {
            "layout": name,
            "state": state,
            "conditions": conditions,
            "mode": "moonraker",
            "ready": ready,
            "devices": reported_devices(layout, status),
        }

    def _publish(self, payload: dict | None) -> None:
        with self._lock:
            self._latest = (monotonic(), payload) if payload is not None else None

    async def run(self, url: str, api_key: str | None = None, *, interval: float = 1) -> None:
        from websockets.asyncio.client import connect
        from websockets.exceptions import WebSocketException

        from prism.moonraker import (
            JsonRpc,
            MoonrakerError,
            list_printer_objects,
            query_status,
            read_led_inventory,
            read_lifecycle,
        )

        headers = {"X-Api-Key": api_key} if api_key else None
        while not self._stop.is_set():
            try:
                async with connect(
                    url, additional_headers=headers, proxy=None, open_timeout=3, close_timeout=1
                ) as socket:
                    rpc = JsonRpc(socket)
                    available: set[str] | None = None
                    while not self._stop.is_set():
                        lifecycle = read_lifecycle(await rpc.call("server.info"))
                        if lifecycle is not Lifecycle.READY:
                            available = None
                            self._publish(
                                self._payload(lifecycle.value, [lifecycle.value], {}, False)
                            )
                        else:
                            if available is None:
                                available = await list_printer_objects(rpc)
                                if self.auto_profile is not None:
                                    leds = await read_led_inventory(rpc, available)
                                    if any(
                                        str(event.get("method", "")).startswith("notify_klippy_")
                                        for event in rpc.notifications
                                    ):
                                        available = None
                                        rpc.notifications.clear()
                                        self._publish(None)
                                        continue
                                    try:
                                        self.profile = self.auto_profile.select(
                                            {led.object_name: led.pixel_count for led in leds}
                                        )
                                    except (OSError, ValueError) as error:
                                        self.profile = ("", Layout((), ()))
                                        self._publish(
                                            {
                                                **self._payload("unknown", [], {}, False),
                                                "profile_error": str(error),
                                            }
                                        )
                                        available = None
                                        await asyncio.sleep(interval)
                                        continue
                            fields = {
                                "print_stats": ["state"],
                                "prism_led": ["state", "conditions", "fault"],
                                "virtual_sdcard": ["progress"],
                                **{name: ["temperature", "target"] for name in DEFAULT_HEATERS},
                                **{
                                    device.name: [
                                        "value" if device.kind is DeviceKind.PWM else "color_data"
                                    ]
                                    for device in self.profile[1].devices
                                },
                            }
                            status = await query_status(
                                rpc,
                                {
                                    name: names
                                    for name, names in fields.items()
                                    if name in available
                                },
                            )
                            # Polling doesn't use subscription notifications. If any arrive,
                            # a lifecycle transition invalidates this sample immediately.
                            lifecycle_changed = any(
                                str(message.get("method", "")).startswith("notify_klippy_")
                                for message in rpc.notifications
                            )
                            rpc.notifications.clear()
                            if lifecycle_changed:
                                available = None
                                self._publish(None)
                            else:
                                conditions = active_conditions(
                                    to_snapshot(status, list(DEFAULT_HEATERS))
                                )
                                state = primary_state(conditions)
                                native = status.get("prism_led", {})
                                native_conditions = native.get("conditions")
                                if (
                                    native.get("fault") is None
                                    and native.get("state") in State.__members__.values()
                                    and isinstance(native_conditions, list)
                                    and all(
                                        value in State.__members__.values()
                                        for value in native_conditions
                                    )
                                ):
                                    state = native["state"]
                                    conditions = native_conditions
                                self._publish(
                                    self._payload(state, sorted(conditions), status, True)
                                )
                        rpc.notifications.clear()
                        await asyncio.sleep(interval)
            except (OSError, TimeoutError, MoonrakerError, WebSocketException):
                self._publish(None)
                await asyncio.sleep(interval)
        self._publish(None)

    def start(self, url: str, api_key: str | None) -> None:
        self._thread = threading.Thread(
            target=lambda: asyncio.run(self.run(url, api_key)), daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            with suppress(RuntimeError):
                self._thread.join(timeout=0.2)
