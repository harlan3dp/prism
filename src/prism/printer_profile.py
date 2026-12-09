"""Select a printer layout from the LED inventory, preserving hand-edited files."""

import json
from collections.abc import Mapping
from os import link
from pathlib import Path
from tempfile import NamedTemporaryFile

from prism.layout import DeviceKind, Layout, load_layout


class PrinterProfiles:
    def __init__(self, candidates: Mapping[str, Layout], custom: Path) -> None:
        self.candidates = candidates
        self.custom = custom

    def select(self, inventory: Mapping[str, int | None]) -> tuple[str, Layout]:
        if not inventory:
            raise ValueError("Klipper reports no LED devices. Select a layout manually for PWM.")
        if any(count is None for count in inventory.values()):
            raise ValueError("Waiting for Klipper to report all LED pixel counts.")

        def matches(layout: Layout) -> bool:
            return (
                all(device.kind is DeviceKind.NEOPIXEL for device in layout.devices)
                and {device.name: device.pixel_count for device in layout.devices} == inventory
            )

        custom = load_layout(self.custom) if self.custom.exists() else None
        if custom is not None and matches(custom):
            return self.custom.stem, custom
        for name, layout in self.candidates.items():
            if matches(layout):
                return name, layout
        if custom is None:
            self._write(inventory)
            custom = load_layout(self.custom)
        if not matches(custom):
            raise ValueError(
                f"{self.custom.name} differs from the detected LEDs. "
                "Update it or choose a new custom layout file."
            )
        return self.custom.stem, custom

    def _write(self, inventory: Mapping[str, int | None]) -> None:
        sections = [
            "# Detected from Klipper. Edit the zones to match where your lights are mounted.\n"
            "# Verify the LED types and colour orders before using this layout for control.\n"
        ]
        for index, (name, count) in enumerate(sorted(inventory.items()), 1):
            device = json.dumps(name, ensure_ascii=False)
            pixels = "1" if count == 1 else f'"1-{count}"'
            sections.append(
                f"[devices.{device}]\npixel_count = {count}\n\n"
                f"[[zones.strip_{index}.segments]]\ndevice = {device}\npixels = [{pixels}]\n"
            )
        self.custom.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(encoding="utf-8", mode="w", dir=self.custom.parent) as output:
            output.write("\n".join(sections))
            output.flush()
            try:
                link(output.name, self.custom)
            except FileExistsError:
                pass  # Another instance created it. The caller validates that file.
