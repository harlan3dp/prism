import json
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

from prism.layout import load_layout
from prism.simulator import DEFAULT_LAYOUT
from prism.web import handler_for, preview


def test_progress_and_animation_use_prism_renderer():
    root = Path(__file__).resolve().parents[1]
    layout = load_layout(root / "examples/layouts/disco-progress.toml")
    printing = preview(layout, "printing", 0, 40)
    assert printing["state"] == "printing"
    bar = next(zone for zone in printing["zones"] if zone["pattern"] == "progress")
    assert bar["pixels"][0] != "#000000"
    assert bar["pixels"][-1] == "#000000"
    assert preview(layout, "error", 0, 0)["zones"] != preview(layout, "error", 2, 0)["zones"]


def test_loopback_http_preview_and_validation():
    with ThreadingHTTPServer(("127.0.0.1", 0), handler_for({"Demo": DEFAULT_LAYOUT})) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        client = HTTPConnection("127.0.0.1", server.server_port, timeout=2)

        def request(path, status=200, headers=None):
            client.request("GET", path, headers=headers or {})
            response = client.getresponse()
            content = response.read()
            assert response.status == status
            return content

        try:
            assert b"LED dashboard" in request("/")
            assert b"Lighting lab" in request("/edit")
            assert b"function draw" in request("/app.js")
            assert "gantry-levelling" in json.loads(request("/api/options"))["scenes"]
            levelling = json.loads(request("/api/preview?scene=gantry-levelling"))
            assert levelling["state"] == "gantry-levelling"
            assert levelling["zones"][0]["pattern"] == "scanner"
            assert levelling["zones"][0]["pixels"][0] == "#9A3CF5"
            burst = json.loads(request("/api/preview?scene=gantry-levelling&frames=30"))
            assert len(burst["frames"]) == 30
            assert burst["frames"][0] == levelling["devices"]
            assert burst["frames"][7] == burst["frames"][0]
            assert burst["frames"][8] != burst["frames"][7]
            request("/api/preview?frames=31", 400)
            assert json.loads(request("/api/preview?scene=paused"))["state"] == "paused"
            for invalid in ("layout=bad", "progress=nan", "elapsed=inf", "scene=idle&scene=error"):
                request("/api/preview?" + invalid, 400)
            request("/", 403, {"Host": "not-local.example"})
            request("/", headers={"Host": "127.0.0.1:9876"})
            request("/", 403, {"Sec-Fetch-Site": "cross-site"})
            request("/pyproject.toml", 404)
        finally:
            client.close()
            server.shutdown()
            thread.join(timeout=2)


def test_web_saves_and_reloads_only_valid_local_effects(tmp_path):
    from urllib.parse import urlencode

    from prism.profiles import Profiles

    path = tmp_path / "effects.json"
    with ThreadingHTTPServer(
        ("127.0.0.1", 0), handler_for({"Demo": DEFAULT_LAYOUT}, Profiles(path))
    ) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        client = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        origin = f"http://127.0.0.1:{server.server_port}"
        effect = {"colour": "#16beee", "pattern": "solid", "speed": 1, "brightness": 0.5}
        payload = {"layout": "Demo", "scene": "idle", "zone": "logo", "effect": effect}

        def call(path, method="GET", payload=None, src=origin):
            client.request(
                method,
                path,
                json.dumps(payload) if payload is not None else None,
                {"Origin": src, "Content-Type": "application/json"},
            )
            response = client.getresponse()
            return response.status, json.loads(response.read())

        try:
            live = call("/api/live")[1]
            assert live["mode"] == "demo"
            assert call("/api/options")[1]["default_layout"] == live["layout"]
            assert "gantry-levelling" in live["scenes"]
            assert live["light_map"]["logo"] == ["logo"] * 3
            query = urlencode(
                {"scene": "idle", "draft": json.dumps({"zone": "logo", "effect": effect})}
            )
            before = call("/api/preview?" + query)[1]
            assert before["devices"][0]["pixels"][0] == "#0B5F77"
            assert not path.exists()
            assert call("/api/effect", "POST", payload, "https://example.com")[0] == 403
            assert call("/api/effect", "POST", {**payload, "zone": "nonexistent"})[0] == 400
            assert not path.exists()
            assert call("/api/effect", "POST", payload)[1]["saved"]
            assert Profiles(path).get("Demo")[("idle", "logo")].brightness == 0.5
            assert call("/api/preview?scene=idle")[1]["saved"] == ["logo"]
            assert call("/api/effect", "POST", {**payload, "effect": None}) == (
                200,
                {"saved": False},
            )
            assert not Profiles(path).get("Demo")
        finally:
            client.close()
            server.shutdown()
            thread.join(timeout=2)


def test_saved_effects_feed_the_existing_command_planner():
    import pytest

    pytest.importorskip("websockets")
    from prism.automatic import steady_batches
    from prism.layout import Device, Layout, Zone
    from prism.profiles import decode_effect
    from prism.state import State

    name = "neopixel light"
    layout = Layout((Device(name, 1),), (Zone("logo", ((name, 1),)),))
    overrides = {
        (State.IDLE, "logo"): decode_effect(
            {"colour": "#FF0000", "pattern": "solid", "speed": 1, "brightness": 0.5}
        )
    }
    status = {name: {"color_data": [[0, 0, 0, 0]]}}
    batches = tuple(steady_batches(layout, State.IDLE, status, overrides=overrides))
    assert batches[0].changes[0].after == (0.5, 0, 0, 0)
