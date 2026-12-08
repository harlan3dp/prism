import asyncio
import json
from contextlib import aclosing
from pathlib import Path

import pytest

pytest.importorskip("websockets")

from websockets.asyncio.server import serve

from prism.cli import main
from prism.layout import Device, Layout
from prism.moonraker import KlipperLED, layout_issues, watch_printer
from prism.state import Job, Lifecycle, PrinterSnapshot, State, active_conditions


def test_watch_merges_deltas_and_rebuilds_state_on_reconnect(monkeypatch) -> None:
    monkeypatch.setattr("prism.moonraker.uniform", lambda *_: 0)
    connections = 0

    async def peer(socket) -> None:
        nonlocal connections
        connections += 1
        assert socket.request.path == "/websocket"
        assert socket.request.headers["X-Api-Key"] == "test-api-key"

        async def request(method):
            message = json.loads(await socket.recv())
            assert message["jsonrpc"] == "2.0"
            assert message["method"] == method
            return message

        async def reply(message, **result):
            await socket.send(
                json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result})
            )

        async def notify(method, *params):
            await socket.send(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}))

        info = await request("server.info")
        if connections == 1:
            await reply(info, klippy_state="startup")
            await notify("notify_klippy_ready")
            listed = await request("printer.objects.list")
            await reply(listed, objects=["print_stats", "heaters", "heater_bed"])
            queried = await request("printer.objects.query")
            assert queried["params"]["objects"] == {"heaters": ["available_heaters"]}
            await reply(
                queried,
                status={"heaters": {"available_heaters": ["heater_bed", "not_loaded"]}},
            )
            subscribed = await request("printer.objects.subscribe")
            assert subscribed["params"]["objects"] == {
                "print_stats": ["state"],
                "heater_bed": ["temperature", "target"],
            }
            await notify("notify_status_update", {"print_stats": {"state": "paused"}}, 99)
            await reply(
                subscribed,
                status={
                    "print_stats": {"state": "printing"},
                    "heater_bed": {"temperature": 40, "target": 60},
                },
                eventtime=100,
            )
            await notify("notify_status_update", {"heater_bed": {"temperature": 60}}, 101)
            await notify("notify_status_update", {"heater_bed": {"target": 0}}, 102)
            await notify("notify_klippy_shutdown")
            await socket.close()
        else:
            await reply(info, klippy_state="ready")
            listed = await request("printer.objects.list")
            await reply(listed, objects=[])
            await socket.wait_closed()

    async def run() -> None:
        async with serve(peer, "127.0.0.1", 0) as server, asyncio.timeout(5):
            port = server.sockets[0].getsockname()[1]
            url = f"ws://127.0.0.1:{port}/websocket"
            async with aclosing(watch_printer(url, "test-api-key")) as updates:
                assert await anext(updates) == PrinterSnapshot(Lifecycle.STARTUP, job=None)
                assert await anext(updates) == PrinterSnapshot(
                    Lifecycle.READY, Job.PRINTING, heating=True
                )
                assert await anext(updates) == PrinterSnapshot(Lifecycle.READY, Job.PRINTING)
                assert await anext(updates) == PrinterSnapshot(
                    Lifecycle.READY, Job.PRINTING, cooling=True
                )
                assert await anext(updates) == PrinterSnapshot(Lifecycle.SHUTDOWN, job=None)
                assert await anext(updates) == PrinterSnapshot(Lifecycle.DISCONNECTED, job=None)
                assert active_conditions(await anext(updates)) == {State.UNKNOWN}
                assert connections == 2

    asyncio.run(run())


def test_inspect_leds_checks_stealthburner_layout_over_read_only_rpc(capsys) -> None:
    layout = Path(__file__).resolve().parents[1] / "examples/layouts/stealthburner.toml"
    expected = {
        "server.info": {"klippy_state": "ready"},
        "printer.objects.list": {
            "objects": [
                "neopixel sb_leds",
                "dotstar bed",
                "led without_status",
                "output_pin light",
            ]
        },
        "printer.objects.query": {
            "status": {
                "neopixel sb_leds": {"color_data": [[0, 0, 0, 0]] * 3},
                "dotstar bed": {"color_data": [[0, 0, 0, 0]]},
            }
        },
    }

    async def peer(socket) -> None:
        for method, result in expected.items():
            request = json.loads(await socket.recv())
            assert request["method"] == method
            if method == "printer.objects.query":
                assert request["params"]["objects"] == {
                    name: ["color_data"]
                    for name in ("neopixel sb_leds", "dotstar bed", "led without_status")
                }
            response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
            await socket.send(json.dumps(response))
        await socket.wait_closed()

    async def run() -> None:
        async with serve(peer, "127.0.0.1", 0) as server, asyncio.timeout(5):
            port = server.sockets[0].getsockname()[1]
            url = f"ws://127.0.0.1:{port}/websocket"
            await asyncio.to_thread(main, ["inspect-leds", "--url", url, "--layout", str(layout)])

    asyncio.run(run())
    assert capsys.readouterr().out.splitlines() == [
        "dotstar bed: 1 pixel",
        "led without_status: unknown pixel count",
        "neopixel sb_leds: 3 pixels",
        "Layout matches the discovered LED objects.",
    ]


def test_layout_check_reports_ambiguous_missing_wrong_size_and_alias_conflicts() -> None:
    devices = tuple(
        Device(name, count)
        for name, count in [
            ("sb_leds", 3),
            ("neopixel sb_leds", 2),
            ("strip", 4),
            ("dotstar strip", 4),
            ("missing", 1),
            ("unknown", 1),
        ]
    )
    issues = layout_issues(
        Layout(devices, zones=()),
        (
            KlipperLED("neopixel sb_leds", 3),
            KlipperLED("neopixel strip", 4),
            KlipperLED("dotstar strip", 4),
            KlipperLED("led unknown", None),
        ),
    )
    assert issues == [
        "'neopixel sb_leds': 'neopixel sb_leds' is already mapped by 'sb_leds'",
        "'neopixel sb_leds': layout declares 2 pixels, but 'neopixel sb_leds' reports 3",
        "'strip': ambiguous match (neopixel strip, dotstar strip). Use a full object name.",
        "'missing': no matching Klipper LED object",
        "'unknown': 'led unknown' has an unknown pixel count",
    ]
