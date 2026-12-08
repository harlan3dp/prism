"""Validation for a Klipper-rendered effect on one selected NeoPixel chain."""

import re
from dataclasses import dataclass

from prism.klipper_led import OutputValue, output_target
from prism.layout import Device, DeviceKind, Layout, LayoutError
from prism.moonraker import JsonRpc, MoonrakerError, query_status


@dataclass(slots=True)
class PauseEffect:
    name: str
    device: Device
    saved: dict[int, OutputValue] | None = None

    @classmethod
    def for_layout(cls, name: str, layout: Layout) -> "PauseEffect":
        if not re.fullmatch(r"[a-z0-9_]+", name):
            raise LayoutError(
                "Klipper effect names must use lowercase letters, digits or underscores"
            )
        if len(layout.devices) != 1 or layout.devices[0].kind is not DeviceKind.NEOPIXEL:
            raise LayoutError("A Klipper pause effect requires one selected NeoPixel chain")
        device = layout.devices[0]
        if sum(len(zone.pixels) for zone in layout.zones) != device.pixel_count:
            raise LayoutError("A Klipper pause effect requires every pixel on the selected chain")
        return cls(name, device)

    @property
    def object_name(self) -> str:
        return f"led_effect {self.name}"

    def enabled(self, status: dict) -> bool:
        value = status.get(self.object_name, {}).get("enabled")
        if type(value) is not bool:
            raise MoonrakerError(f"Klipper did not report whether {self.object_name!r} is enabled")
        return value

    async def validate(self, rpc: JsonRpc) -> None:
        status = await query_status(rpc, {"configfile": ["settings"]})
        settings = status.get("configfile", {}).get("settings")
        if not isinstance(settings, dict):
            raise MoonrakerError("Klipper did not report LED Effect configuration")
        if any(key.casefold() == "gcode_macro set_led_effect" for key in settings):
            raise MoonrakerError("Prism requires the extension's SET_LED_EFFECT command")
        effect = settings.get(self.object_name)
        target = f"neopixel:{output_target(self.device)}"
        if (
            not isinstance(effect, dict)
            or str(effect.get("leds", "")).strip() != target
            or effect.get("autostart") is not False
            or effect.get("run_on_error", False) is not False
        ):
            raise MoonrakerError(
                f"{self.object_name!r} must target only the whole {target} chain "
                "with autostart and run_on_error disabled"
            )
        for name, config in settings.items():
            if name == self.object_name or not name.startswith("led_effect "):
                continue
            for line in str(config.get("leds", "")).splitlines():
                if line.strip().split("(", 1)[0].strip() == target:
                    raise MoonrakerError(f"{name!r} also targets the Prism NeoPixel chain")
