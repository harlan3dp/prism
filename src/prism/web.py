"""Local lighting dashboard and simulator for Prism."""

import argparse
import json
import math
import os
from collections.abc import Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from prism.effects import MAX_ANIMATION_SPEED, MIN_ANIMATION_SPEED, Pattern
from prism.layout import DeviceKind, Layout, load_layout
from prism.printer_profile import PrinterProfiles
from prism.profiles import EffectMap, Profiles, decode_effect, encode_effect, resolve_effect
from prism.simulator import DEFAULT_LAYOUT, SCENES, hex_colour, render_zones
from prism.state import State, active_conditions, primary_state
from prism.web_observer import Observer

ASSETS = {
    "/": ("dashboard.html", "text/html; charset=utf-8"),
    "/edit": ("index.html", "text/html; charset=utf-8"),
    "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}


def light_map(layout: Layout) -> dict[str, list[str | None]]:
    mapping: dict[str, list[str | None]] = {
        device.name: [None] * device.pixel_count for device in layout.devices
    }
    for zone in layout.zones:
        for device, index in zone.pixels:
            mapping[device][index - 1] = zone.name
    return mapping


def _preview_devices(layout, frames):
    routed = layout.route(frames)
    devices = []
    for device in layout.devices:
        pixels = []
        for index in range(1, device.pixel_count + 1):
            rgb = routed[device.name].get(index)
            if rgb is not None and device.kind is DeviceKind.PWM:
                rgb = (max(rgb),) * 3
            pixels.append(hex_colour(rgb) if rgb is not None else None)
        devices.append({"name": device.name, "kind": device.kind, "pixels": pixels})
    return devices


def preview(
    layout: Layout,
    scene: str,
    elapsed: float,
    percent: float,
    overrides: EffectMap | None = None,
    *,
    count: int = 1,
) -> dict:
    conditions = active_conditions(SCENES[scene])
    state = primary_state(conditions)
    effects = {zone.name: resolve_effect(state, zone, overrides) for zone in layout.zones}
    progress = percent / 100 if state is State.PRINTING else None
    frames = render_zones(layout, effects, elapsed, progress=progress)
    devices = _preview_devices(layout, frames)
    result = {
        "state": state,
        "conditions": sorted(conditions),
        "zones": [
            {
                "name": zone.name,
                "pattern": (
                    "progress"
                    if zone.progress_bar and progress is not None
                    else effects[zone.name].pattern
                ),
                "pixels": [hex_colour(rgb) for rgb in frames[zone.name]],
                "settings": encode_effect(effects[zone.name]),
            }
            for zone in layout.zones
        ],
        "devices": devices,
    }
    if count > 1:
        samples = [devices]
        previous = frames
        for index in range(1, count):
            current = render_zones(layout, effects, elapsed + index / 30, progress=progress)
            if current != previous:
                devices = _preview_devices(layout, current)
            samples.append(devices)
            previous = current
        result["frames"] = samples
    return result


def handler_for(
    layouts: Mapping[str, Layout],
    profiles: Profiles | None = None,
    observer: Observer | None = None,
) -> type[BaseHTTPRequestHandler]:
    profiles = profiles if profiles is not None else Profiles()
    start = monotonic()
    demo_name = "voron-v2.4" if "voron-v2.4" in layouts else next(iter(layouts))
    demo_cycle = (
        "idle",
        "heating",
        "homing",
        "gantry-levelling",
        "bed-meshing",
        "purging",
        "printing",
        "paused",
        "complete",
    )
    demo_map = light_map(layouts[demo_name])

    def available_layouts() -> tuple[dict[str, Layout], str | None]:
        profile_name, profile = observer.profile if observer is not None else ("", None)
        choices = dict(layouts)
        if profile_name and profile is not None:
            choices[profile_name] = profile
        return choices, profile_name or None

    def profile_key(layout_name: str, scene: str, zone_name: str) -> tuple[State, str]:
        layout = available_layouts()[0][layout_name]
        if zone_name not in {zone.name for zone in layout.zones}:
            raise ValueError("Unknown zone.")
        return primary_state(active_conditions(SCENES[scene])), zone_name

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            # Preview polling does not need a per-frame access log.
            pass

        def write_response(self, status: int, mime: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                "object-src 'none'; frame-ancestors 'none'; base-uri 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def json_response(self, data: dict, status: int = 200) -> None:
            self.write_response(status, "application/json", json.dumps(data).encode())

        def permitted(self) -> bool:
            hostname, _, port = self.headers.get("Host", "").partition(":")
            # An SSH local forward can use a different loopback port from this server.
            if hostname not in {"127.0.0.1", "localhost"} or not (
                1 <= len(port) <= 5
                and port.isascii()
                and port.isdecimal()
                and 0 < int(port) <= 65535
            ):
                self.json_response({"error": "Open Prism directly on localhost."}, 403)
                return False
            if self.headers.get("Sec-Fetch-Site") == "cross-site":
                self.json_response({"error": "Prism is a local-only preview."}, 403)
                return False
            return True

        def do_POST(self) -> None:
            if not self.permitted():
                return
            if self.path != "/api/effect":
                self.json_response({"error": "Not found."}, 404)
                return
            origin = "http://" + self.headers["Host"]
            if (
                self.headers.get("Origin") != origin
                or self.headers.get_content_type() != "application/json"
            ):
                self.json_response({"error": "Save effects from the Prism page."}, 403)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 2048:
                    raise ValueError("Invalid request size.")
                self.connection.settimeout(3)
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict) or set(data) != {
                    "layout",
                    "scene",
                    "zone",
                    "effect",
                }:
                    raise ValueError("Invalid effect request.")
                name = data["layout"]
                state, zone = profile_key(name, data["scene"], data["zone"])
                effect = decode_effect(data["effect"]) if data["effect"] is not None else None
                profiles.change(name, state, zone, effect)
            except (KeyError, TypeError, ValueError):
                self.json_response({"error": "Invalid lighting state, zone or effect."}, 400)
                return
            except OSError:
                self.json_response({"error": "Could not save the local profiles file."}, 500)
                return
            self.json_response({"saved": effect is not None})

        def do_GET(self) -> None:
            if not self.permitted():
                return
            try:
                url = urlsplit(self.path)
            except ValueError:
                self.json_response({"error": "Invalid URL."}, 400)
                return
            if url.path in ASSETS:
                name, mime = ASSETS[url.path]
                self.write_response(
                    200, mime, files("prism").joinpath("web_assets", name).read_bytes()
                )
                return
            if url.path == "/api/options":
                choices, active = available_layouts()
                self.json_response(
                    {
                        "scenes": list(SCENES),
                        "layouts": list(choices),
                        "active_layout": active,
                        "default_layout": active or demo_name,
                        "discovering_layout": observer is not None and active is None,
                        "patterns": list(Pattern),
                        "animation_speed": {
                            "min": MIN_ANIMATION_SPEED,
                            "max": MAX_ANIMATION_SPEED,
                        },
                    }
                )
                return
            if url.path == "/api/live":
                if observer is not None:
                    data = observer.current()
                    layout = available_layouts()[0].get(data["layout"])
                    self.json_response({**data, "light_map": light_map(layout) if layout else {}})
                else:
                    elapsed = (monotonic() - start) % (8 * len(demo_cycle))
                    scene = demo_cycle[int(elapsed // 8)]
                    data = preview(
                        layouts[demo_name], scene, elapsed % 8, 50, profiles.get(demo_name)
                    )
                    self.json_response(
                        {
                            **data,
                            "mode": "demo",
                            "layout": demo_name,
                            "ready": True,
                            "light_map": demo_map,
                            "scenes": list(SCENES),
                            "cycle": demo_cycle,
                        }
                    )
                return
            if url.path != "/api/preview":
                self.json_response({"error": "Not found."}, 404)
                return
            try:
                query = parse_qs(url.query, max_num_fields=6, keep_blank_values=True)
                fields = {"layout", "scene", "elapsed", "progress", "draft", "frames"}
                if set(query) - fields or any(len(value) != 1 for value in query.values()):
                    raise ValueError
                name = query.get("layout", ["Demo"])[0]
                layout = available_layouts()[0][name]
                scene = query.get("scene", ["printing"])[0]
                elapsed = float(query.get("elapsed", ["0"])[0])
                percent = float(query.get("progress", ["50"])[0])
                count = int(query.get("frames", ["1"])[0])
                if scene not in SCENES or not (
                    math.isfinite(elapsed)
                    and 0 <= elapsed <= 86400
                    and 0 <= percent <= 100
                    and 1 <= count <= 30
                ):
                    raise ValueError
                overrides = profiles.get(name)
                current_state = primary_state(active_conditions(SCENES[scene]))
                saved = {zone for state, zone in overrides if state == current_state}
                if "draft" in query:
                    draft = json.loads(query["draft"][0])
                    state, zone = profile_key(name, scene, draft["zone"])
                    overrides[state, zone] = decode_effect(draft["effect"])
            except (KeyError, TypeError, ValueError):
                self.json_response(
                    {"error": "Invalid layout, scene, time, progress or draft."}, 400
                )
                return
            frame = preview(layout, scene, elapsed, percent, overrides, count=count)
            self.json_response({**frame, "saved": sorted(saved)})

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8765, type=int)
    parser.add_argument("--layout", action="append", default=[], type=Path)
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    parser.add_argument("--effects", type=Path, default=config / "prism" / "effects.json")
    parser.add_argument("--observe", metavar="MOONRAKER_WS", help="read Moonraker LED telemetry")
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--observed-layout", help="layout name used by the read-only observer")
    profile.add_argument(
        "--auto-layout",
        type=Path,
        metavar="CUSTOM_TOML",
        help="match an observed LED inventory to --layout files or create this custom layout",
    )
    args = parser.parse_args()
    if bool(args.observe) != bool(args.observed_layout or args.auto_layout):
        parser.error("--observe requires either --observed-layout or --auto-layout")
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    layouts = {"Demo": DEFAULT_LAYOUT}
    try:
        for path in args.layout:
            if path.stem in layouts:
                parser.error(f"duplicate layout name: {path.stem}")
            layouts[path.stem] = load_layout(path)
        profiles = Profiles(args.effects)
        observer = None
        if args.observe:
            target = urlsplit(args.observe)
            if target.scheme not in {"ws", "wss"} or not target.hostname:
                parser.error("--observe must be a ws:// or wss:// Moonraker WebSocket URL")
            if args.observed_layout and args.observed_layout not in layouts:
                parser.error(f"unknown observed layout {args.observed_layout!r}")
            from importlib.util import find_spec

            if find_spec("websockets") is None:
                parser.error("install Prism with the moonraker extra to use --observe")
            if args.auto_layout:
                if args.auto_layout.suffix != ".toml" or args.auto_layout.stem in layouts:
                    parser.error("--auto-layout requires a distinct custom .toml filename")
                candidates = {name: layout for name, layout in layouts.items() if name != "Demo"}
                observer = Observer(
                    "", Layout((), ()), auto_profile=PrinterProfiles(candidates, args.auto_layout)
                )
            else:
                observer = Observer(args.observed_layout, layouts[args.observed_layout])
        server = ThreadingHTTPServer(
            ("127.0.0.1", args.port), handler_for(layouts, profiles, observer)
        )
    except (ValueError, OSError, OverflowError) as error:
        parser.error(str(error))
    with server:
        if observer is not None:
            observer.start(args.observe, os.environ.get("PRISM_MOONRAKER_API_KEY"))
        print(f"Prism preview: http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if observer is not None:
                observer.stop()


if __name__ == "__main__":
    main()
