import asyncio
import json
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from prism.layout import Device, Layout, load_layout
from prism.printer_profile import PrinterProfiles
from prism.web import handler_for
from prism.web_observer import Observer

pytest.importorskip("websockets")

from websockets.asyncio.server import serve


@pytest.mark.parametrize("native", [False, True])
def test_observer_reads_actual_rgbw_and_clears_after_disconnect(native):
    layout = Layout((Device("neopixel test", 2),), ())
    observer = Observer("Bench", layout)
    calls = set()
    next_colour = [0, 0, 0, 0.5]
    native_state = "homing"
    may_reply = True
    fields = {"print_stats": ["state"], "neopixel test": ["color_data"]}
    if native:
        fields["prism_led"] = ["state", "conditions", "fault"]

    async def peer(socket):
        async for raw in socket:
            req = json.loads(raw)
            method = req["method"]
            calls.add(method)
            assert socket.request.headers["X-Api-Key"] == "fake-test-key"
            if not may_reply:
                await socket.close()
                return
            if method == "server.info":
                result = {"klippy_state": "ready"}
            elif method == "printer.objects.list":
                result = {"objects": list(fields)}
            else:
                assert method == "printer.objects.query"
                assert req["params"]["objects"] == fields
                result = {
                    "status": {
                        "print_stats": {"state": "printing" if native else "paused"},
                        "neopixel test": {"color_data": [next_colour, [0, 0.5, 0, 0]]},
                    }
                }
                if native:
                    result["status"]["prism_led"] = {
                        "state": native_state,
                        "conditions": sorted({native_state, "printing"}),
                        "fault": None,
                    }
            await socket.send(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}))

    async def wait_for(predicate):
        async with asyncio.timeout(2):
            while not predicate(observer.current()):
                await asyncio.sleep(0.01)
        return observer.current()

    async def test():
        nonlocal may_reply, next_colour, native_state
        async with serve(peer, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            task = asyncio.create_task(
                observer.run(f"ws://127.0.0.1:{port}/websocket", "fake-test-key", interval=0.02)
            )
            try:
                first = await wait_for(lambda d: d["ready"])
                assert first["age_seconds"] == 0
                assert first["state"] == ("homing" if native else "paused")
                assert first["devices"][0]["white"] == [50, 0]
                assert first["devices"][0]["pixels"] == ["#808080", "#008000"]
                next_colour = [1, 0, 0, 0]
                await wait_for(lambda d: d["devices"][0]["pixels"][0] == "#FF0000")
                if native:
                    native_state = "gantry-levelling"
                    next_colour = [0.6, 0.24, 0.96, 0]
                    levelling = await wait_for(lambda d: d["state"] == "gantry-levelling")
                    assert levelling["conditions"] == ["gantry-levelling", "printing"]
                    assert levelling["devices"][0]["pixels"][0] == "#993DF5"
                    native_state = "printing"
                    await wait_for(lambda d: d["state"] == "printing")
                may_reply = False
                offline = await wait_for(lambda d: not d["ready"])
                assert "age_seconds" not in offline
                assert offline["devices"][0]["pixels"] == [None, None]
                assert calls == {"server.info", "printer.objects.list", "printer.objects.query"}
            finally:
                observer.stop()
                await asyncio.wait_for(task, timeout=2)

    asyncio.run(test())


@pytest.mark.parametrize("profile", ["voron-v0", "voron-v2.4", "custom"])
def test_detected_profile_reaches_dashboard_and_editor(tmp_path, profile):
    root = Path(__file__).resolve().parents[1] / "layouts"
    candidates = {name: load_layout(root / f"{name}.toml") for name in ("voron-v0", "voron-v2.4")}
    custom = tmp_path / "config" / "custom.toml"
    observed = (
        candidates[profile].devices
        if profile != "custom"
        else (Device("neopixel enclosure", 12), Device("neopixel displayStatus", 1))
    )
    values = {
        device.name: {"color_data": [[0, 0, 0.5, 0]] * device.pixel_count} for device in observed
    }
    chooser = PrinterProfiles(candidates, custom)
    observer = Observer("", Layout((), ()), auto_profile=chooser)
    methods = set()

    async def peer(socket):
        async for raw in socket:
            request = json.loads(raw)
            method = request["method"]
            methods.add(method)
            match method:
                case "server.info":
                    result = {"klippy_state": "ready"}
                case "printer.objects.list":
                    result = {"objects": list(values) + ["print_stats"]}
                case "printer.objects.query":
                    status = {**values, "print_stats": {"state": "printing"}}
                    result = {
                        "status": {name: status[name] for name in request["params"]["objects"]}
                    }
                case _:
                    raise AssertionError(method)
            await socket.send(json.dumps({"id": request["id"], "result": result}))

    def read(path):
        client = HTTPConnection("127.0.0.1", http.server_port, timeout=2)
        try:
            client.request("GET", path)
            response = client.getresponse()
            assert response.status == 200
            return json.loads(response.read())
        finally:
            client.close()

    async def run():
        assert read("/api/options")["discovering_layout"]
        async with serve(peer, "127.0.0.1", 0) as server, asyncio.timeout(4):
            port = server.sockets[0].getsockname()[1]
            task = asyncio.create_task(
                observer.run(f"ws://127.0.0.1:{port}/websocket", interval=0.02)
            )
            try:
                while not observer.current()["ready"]:
                    await asyncio.sleep(0.01)
                live = read("/api/live")
                assert live["layout"] == profile
                assert set(live["light_map"]) == set(values)
                assert live["devices"][0]["pixels"][0] == "#000080"
                options = read("/api/options")
                assert options["active_layout"] == options["default_layout"] == profile
                for phase in ("homing", "purging", "bed-meshing"):
                    preview = read(f"/api/preview?layout={profile}&scene={phase}")
                    assert preview["state"] == phase
                    assert preview["devices"]
            finally:
                observer.stop()
                await task

    with ThreadingHTTPServer(("127.0.0.1", 0), handler_for(candidates, observer=observer)) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            asyncio.run(run())
        finally:
            http.shutdown()
            thread.join(timeout=2)
    assert methods == {"server.info", "printer.objects.list", "printer.objects.query"}
    assert custom.exists() == (profile == "custom")
    if profile == "custom":
        initial = custom.read_text()
        assert (
            chooser.select({device.name: device.pixel_count for device in observed})[0] == profile
        )
        with pytest.raises(ValueError, match="differs from the detected LEDs"):
            chooser.select({"neopixel enclosure": 13})
        assert custom.read_text() == initial
