import asyncio
import json
from contextlib import suppress

import pytest

pytest.importorskip("websockets")

from websockets.asyncio.server import serve

from prism.automatic import AutomaticOutput, drive_leds
from prism.layout import Device, Layout, Zone
from prism.moonraker import PRINT_START_OBJECT
from prism.print_start import PrintStartHandoff

DAYLIGHT = "neopixel daylight"


def test_handoff_waits_for_each_job_and_reconnect(monkeypatch) -> None:
    monkeypatch.setattr("prism.automatic.BATCH_INTERVAL", 0)
    monkeypatch.setattr("prism.moonraker.uniform", lambda *_: 0.01)

    async def run() -> None:
        job = "standby"
        sequence = 8
        eventtime = 0
        colours = [[0.24, 0.19, 0.14, 0]]
        observers = asyncio.Queue()
        reports = asyncio.Queue()
        writes = []

        def current_status():
            return {
                "print_stats": {"state": job},
                PRINT_START_OBJECT: {"sequence": sequence},
                "webhooks": {"state": "ready"},
                DAYLIGHT: {"color_data": colours},
            }

        async def peer(socket):
            nonlocal colours
            async for raw in socket:
                request = json.loads(raw)
                method = request["method"]
                if method == "server.info":
                    result = {"klippy_state": "ready"}
                elif method == "printer.objects.list":
                    result = {"objects": list(current_status())}
                elif method in ("printer.objects.subscribe", "printer.objects.query"):
                    fields = request["params"]["objects"]
                    assert fields[PRINT_START_OBJECT] == ["sequence"]
                    result = {
                        "status": {name: current_status()[name] for name in fields},
                        "eventtime": eventtime,
                    }
                    if method == "printer.objects.subscribe":
                        observers.put_nowait(socket)
                else:
                    assert method == "printer.gcode.script"
                    assert job != "printing" or sequence in (9, 11)
                    command = request["params"]["script"]
                    writes.append(command)
                    options = dict(token.split("=") for token in command.split()[1:])
                    colours = [[float(options[c]) for c in ("RED", "GREEN", "BLUE")] + [0]]
                    result = "ok"
                await socket.send(
                    json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result})
                )

        async def update(socket, *, state=None, signal=None):
            nonlocal job, sequence, eventtime
            if state is not None:
                job = state
            if signal is not None:
                sequence = signal
            eventtime += 1
            await socket.send(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "method": "notify_status_update",
                        "params": [current_status(), eventtime],
                    }
                )
            )

        async with serve(peer, "127.0.0.1", 0) as server, asyncio.timeout(5):
            port = server.sockets[0].getsockname()[1]
            layout = Layout((Device(DAYLIGHT, 1),), (Zone("chamber", ((DAYLIGHT, 1),)),))
            output = AutomaticOutput(
                layout,
                f"ws://127.0.0.1:{port}/websocket",
                True,
                reports.put_nowait,
                None,
                print_start=PrintStartHandoff(),
            )
            driver = asyncio.create_task(drive_leds(output))
            waiting = "LED output waiting for PRISM_PRINT_START_DONE"
            try:
                observer = await observers.get()
                assert await reports.get() == "idle: 0 LED commands applied"
                await update(observer, state="printing")
                assert await reports.get() == waiting
                assert writes == []
                await update(observer, signal=9)
                assert await reports.get() == "printing: 1 LED commands applied"
                await update(observer, state="complete")
                assert await reports.get() == "idle: 1 LED commands applied"

                await update(observer, state="printing")
                assert await reports.get() == waiting
                await observer.close()
                # A signal first seen after reconnect is ambiguous.
                sequence = 10
                observer = await observers.get()
                await update(observer, state="paused")
                await asyncio.sleep(0.05)
                assert len(writes) == 2
                await update(observer, state="cancelled")
                assert await reports.get() == "idle: 0 LED commands applied"
                await update(observer, state="printing", signal=11)
                assert await reports.get() == "printing: 1 LED commands applied"
                assert len(writes) == 3
            finally:
                driver.cancel()
                with suppress(asyncio.CancelledError):
                    await driver

    asyncio.run(run())
