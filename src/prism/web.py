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

from prism.effects import Pattern
from prism.layout import DeviceKind, Layout, load_layout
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


def preview(
    layout: Layout, scene: str, elapsed: float, percent: float, overrides: EffectMap | None = None
) -> dict:
    conditions = active_conditions(SCENES[scene])
    state = primary_state(conditions)
    effects = {zone.name: resolve_effect(state, zone, overrides) for zone in layout.zones}
    progress = percent / 100 if state is State.PRINTING else None
    frames = render_zones(layout, effects, elapsed, progress=progress)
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
    return {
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


def handler_for(
    layouts: Mapping[str, Layout],
    profiles: Profiles | None = None,
    observer: Observer | None = None,
) -> type[BaseHTTPRequestHandler]:
    profiles = profiles if profiles is not None else Profiles()
    start = monotonic()
    demo_name = "voron-v2.4" if "voron-v2.4" in layouts else next(iter(layouts))
    demo_cycle = ("idle", "heating", "gantry-levelling", "printing", "paused", "complete")

    def profile_key(layout_name: str, scene: str, zone_name: str) -> tuple[State, str]:
        layout = layouts[layout_name]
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
            port = self.server.server_address[1]
            if self.headers.get("Host") not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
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
                self.json_response(
                    {
                        "scenes": list(SCENES),
                        "layouts": list(layouts),
                        "patterns": list(Pattern),
                    }
                )
                return
            if url.path == "/api/live":
                if observer is not None:
                    self.json_response(observer.current())
                else:
                    elapsed = (monotonic() - start) % (8 * len(demo_cycle))
                    scene = demo_cycle[int(elapsed // 8)]
                    data = preview(
                        layouts[demo_name], scene, elapsed % 8, 50, profiles.get(demo_name)
                    )
                    self.json_response(
                        {**data, "mode": "demo", "layout": demo_name, "ready": True}
                    )
                return
            if url.path != "/api/preview":
                self.json_response({"error": "Not found."}, 404)
                return
            try:
                query = parse_qs(url.query, max_num_fields=5, keep_blank_values=True)
                if set(query) - {"layout", "scene", "elapsed", "progress", "draft"} or any(
                    len(value) != 1 for value in query.values()
                ):
                    raise ValueError
                name = query.get("layout", ["Demo"])[0]
                layout = layouts[name]
                scene = query.get("scene", ["printing"])[0]
                elapsed = float(query.get("elapsed", ["0"])[0])
                percent = float(query.get("progress", ["50"])[0])
                if scene not in SCENES or not (
                    math.isfinite(elapsed) and 0 <= elapsed <= 86400 and 0 <= percent <= 100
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
            self.json_response(
                {**preview(layout, scene, elapsed, percent, overrides), "saved": sorted(saved)}
            )

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8765, type=int)
    parser.add_argument("--layout", action="append", default=[], type=Path)
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    parser.add_argument("--effects", type=Path, default=config / "prism" / "effects.json")
    parser.add_argument("--observe", metavar="MOONRAKER_WS", help="read Moonraker LED telemetry")
    parser.add_argument("--observed-layout", help="layout name used by the read-only observer")
    args = parser.parse_args()
    if bool(args.observe) != bool(args.observed_layout):
        parser.error("--observe and --observed-layout must be used together")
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
            if args.observed_layout not in layouts:
                parser.error(f"unknown observed layout {args.observed_layout!r}")
            from importlib.util import find_spec

            if find_spec("websockets") is None:
                parser.error("install Prism with the moonraker extra to use --observe")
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
