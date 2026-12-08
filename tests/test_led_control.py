import asyncio
import json

import pytest

pytest.importorskip("websockets")

from websockets.asyncio.server import serve

from prism.cli import main

OBJECT_NAME = "neopixel daylight"
SAVED = (0.746, 0.8, 0.7, 0.1)
TRIAL = (0.0, 0.15, 0.0, 0.0)
EXTERNAL = (0.2, 0.2, 0.2, 0.0)
TRIAL_COMMAND = "SET_LED LED=daylight INDEX=2 RED=0.00 GREEN=0.15 BLUE=0.00 TRANSMIT=1 SYNC=0"
RESTORE_COMMAND = (
    "SET_LED LED=daylight INDEX=2 RED=0.746 GREEN=0.8 BLUE=0.7 WHITE=0.1 TRANSMIT=1 SYNC=0"
)


@pytest.mark.parametrize(
    ("scenario", "expect_error", "expected_message", "expected_writes", "final_colour"),
    [
        ("success", False, "Restored and verified", [TRIAL_COMMAND, RESTORE_COMMAND], SAVED),
        ("printing", True, "Printer must be idle", [], SAVED),
        ("macro", True, "macro overrides SET_LED", [], SAVED),
        ("disconnect", True, "Verified saved RGBW", [TRIAL_COMMAND, RESTORE_COMMAND], SAVED),
        ("pending", True, "Verified saved RGBW", [TRIAL_COMMAND, RESTORE_COMMAND], SAVED),
        ("external", True, "Could not verify restoration", [TRIAL_COMMAND], EXTERNAL),
    ],
)
def test_pixel_over_moonraker(
    scenario, expect_error, expected_message, expected_writes, final_colour, monkeypatch, capsys
) -> None:
    monkeypatch.setattr("prism.led_test.TEST_SECONDS", 0)
    connections = 0
    writes = []
    current = SAVED

    async def peer(socket) -> None:
        nonlocal connections, current
        connections += 1
        async for raw in socket:
            request = json.loads(raw)
            params = request["params"]
            match request["method"]:
                case "server.info":
                    result = {"klippy_state": "ready"}
                case "printer.objects.list":
                    objects = [OBJECT_NAME, "print_stats", "idle_timeout", "virtual_sdcard"]
                    if scenario == "macro":
                        objects.append("gcode_macro SET_LED")
                    result = {"objects": objects}
                case "printer.objects.query":
                    states = {
                        OBJECT_NAME: {"color_data": [[0, 0, 0, 0], list(current)]},
                        "print_stats": {
                            "state": "printing" if scenario == "printing" else "complete"
                        },
                        "idle_timeout": {"state": "Ready"},
                        "virtual_sdcard": {"is_active": scenario == "printing"},
                    }
                    result = {"status": {name: states[name] for name in params["objects"]}}
                    if scenario == "external" and current == TRIAL:
                        current = EXTERNAL
                case "printer.gcode.script":
                    script = params["script"]
                    assert script in (TRIAL_COMMAND, RESTORE_COMMAND)
                    writes.append(script)
                    if scenario == "pending" and connections == 1:
                        await socket.close()
                        return
                    current = TRIAL if script == TRIAL_COMMAND else SAVED
                    if scenario == "disconnect" and connections == 1:
                        await socket.close()
                        return
                    result = "ok"
                case _:
                    pytest.fail(f"Unexpected request: {request['method']}")
            await socket.send(
                json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result})
            )

    async def run() -> None:
        async with serve(peer, "127.0.0.1", 0) as server, asyncio.timeout(5):
            port = server.sockets[0].getsockname()[1]
            url = f"ws://127.0.0.1:{port}/websocket"
            args = ["test-led", "--url", url, "--device", OBJECT_NAME, "--index", "2"]
            if expect_error:
                with pytest.raises(SystemExit) as exit_info:
                    await asyncio.to_thread(main, args)
                assert exit_info.value.code == 1
            else:
                await asyncio.to_thread(main, args)

    asyncio.run(run())
    output = capsys.readouterr()
    assert expected_message in (output.err if expect_error else output.out)
    assert writes == expected_writes
    assert current == final_colour
    assert connections == (2 if scenario in {"disconnect", "pending"} else 1)
