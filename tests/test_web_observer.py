import asyncio
import json

import pytest

from prism.layout import Device, Layout
from prism.web_observer import Observer

pytest.importorskip("websockets")

from websockets.asyncio.server import serve


@pytest.mark.parametrize("native", [False, True])
def test_observer_reads_actual_rgbw_and_clears_after_disconnect(native):
    layout = Layout((Device("neopixel test", 2),), ())
    observer = Observer("Bench", layout)
    calls = set()
    next_colour = [0, 0, 0, 0.5]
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
                        "print_stats": {"state": "paused"},
                        "neopixel test": {"color_data": [next_colour, [0, 0.5, 0, 0]]},
                    }
                }
                if native:
                    result["status"]["prism_led"] = {
                        "state": "homing",
                        "conditions": ["homing"],
                        "fault": None,
                    }
            await socket.send(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}))

    async def wait_for(predicate):
        async with asyncio.timeout(2):
            while not predicate(observer.current()):
                await asyncio.sleep(0.01)
        return observer.current()

    async def test():
        nonlocal may_reply, next_colour
        async with serve(peer, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            task = asyncio.create_task(
                observer.run(f"ws://127.0.0.1:{port}/websocket", "fake-test-key", interval=0.02)
            )
            try:
                first = await wait_for(lambda d: d["ready"])
                assert first["state"] == ("homing" if native else "paused")
                assert first["devices"][0]["white"] == [50, 0]
                assert first["devices"][0]["pixels"] == ["#808080", "#008000"]
                next_colour = [1, 0, 0, 0]
                await wait_for(lambda d: d["devices"][0]["pixels"][0] == "#FF0000")
                may_reply = False
                offline = await wait_for(lambda d: not d["ready"])
                assert offline["devices"][0]["pixels"] == [None, None]
                assert calls == {"server.info", "printer.objects.list", "printer.objects.query"}
            finally:
                observer.stop()
                await asyncio.wait_for(task, timeout=2)

    asyncio.run(test())
