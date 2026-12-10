import asyncio
import json
from contextlib import suppress
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("websockets")

from websockets.asyncio.server import serve

from prism.automatic import (
    AutomaticOutput,
    Batch,
    PixelChange,
    _klipper_ready,
    _verify_output,
    drive_leds,
    selected_layout,
)
from prism.effects import Pattern
from prism.klipper_effect import PauseEffect
from prism.layout import Animation, Device, Layout, Zone
from prism.moonraker import JsonRpc, MoonrakerError

DAYLIGHT = "neopixel daylight"
DISPLAY = "neopixel displayStatus"


@pytest.mark.parametrize("event", ["notify_klippy_shutdown", "notify_klippy_disconnected"])
def test_writer_consumes_lifecycle_events_and_stale_status(event):
    rpc = JsonRpc(AsyncMock())
    rpc.notifications.extend(
        [{"method": "notify_klippy_ready"}, {"method": event}, {"method": "notify_status_update"}]
    )
    ready = {"webhooks": {"state": "ready"}}

    assert not _klipper_ready(rpc, ready)
    assert not rpc.notifications
    assert not _klipper_ready(rpc, {"webhooks": {"state": "shutdown"}})
    assert _klipper_ready(rpc, ready)


@pytest.mark.parametrize(
    ("lifecycle", "error"),
    [("ready", "Timed out verifying"), ("shutdown", "Klipper became unavailable")],
)
def test_neopixel_verification_stops_on_timeout_or_shutdown(lifecycle, error, monkeypatch):
    async def recv():
        return json.dumps(
            {
                "id": rpc.request_id,
                "result": {
                    "status": {
                        DAYLIGHT: {"color_data": [[0, 0, 0, 0]]},
                        "webhooks": {"state": lifecycle},
                    }
                },
            }
        )

    rpc = JsonRpc(AsyncMock())
    rpc.socket.recv.side_effect = recv
    before, after = (0, 0, 0, 0), (1, 0, 0, 0)
    batch = Batch(Device(DAYLIGHT, 1), (PixelChange(1, before, after),), ())
    monkeypatch.setattr("prism.automatic.NEOPIXEL_VERIFY_TIMEOUT", 0.05)

    with pytest.raises(MoonrakerError, match=error):
        asyncio.run(_verify_output(rpc, batch))


@pytest.mark.parametrize(
    "scenario", ["resume", "disconnect", "timeout", "wrong_target", "preview"]
)
def test_klipper_pause_effect_handoff_and_restoration(scenario, monkeypatch) -> None:
    monkeypatch.setattr("prism.automatic.BATCH_INTERVAL", 0.02)
    monkeypatch.setattr("prism.moonraker.uniform", lambda *_: 0.05)

    async def run() -> None:
        job = "paused"
        effect_name = "led_effect prism_daylight_trial"
        enabled = False
        saved = [[0.1234, 0.2, 0.3, 0.4]] * 2
        colours = saved.copy()
        subscribers = asyncio.Queue()
        reports = asyncio.Queue()
        writes = []
        target = "neopixel:daylight"
        if scenario == "wrong_target":
            target += "\nneopixel:displayStatus"

        async def peer(socket) -> None:
            nonlocal enabled, colours
            async for raw in socket:
                request = json.loads(raw)
                match request["method"]:
                    case "server.info":
                        result = {"klippy_state": "ready"}
                    case "printer.objects.list":
                        result = {"objects": ["print_stats", DAYLIGHT, DISPLAY, effect_name]}
                    case "printer.objects.subscribe":
                        subscribers.put_nowait(socket)
                        result = {"status": {"print_stats": {"state": job}}, "eventtime": 1}
                    case "printer.objects.query":
                        fields = request["params"]["objects"]
                        status = {
                            "webhooks": {"state": "ready"},
                            "print_stats": {"state": job},
                            DAYLIGHT: {"color_data": colours},
                            effect_name: {"enabled": enabled},
                            "configfile": {
                                "settings": {
                                    effect_name: {
                                        "leds": target,
                                        "autostart": False,
                                        "frame_rate": 30,
                                    }
                                }
                            },
                        }
                        result = {"status": {name: status[name] for name in fields}}
                    case "printer.gcode.script":
                        command = request["params"]["script"]
                        writes.append(command)
                        if command.startswith("SET_LED_EFFECT "):
                            assert "EFFECT=prism_daylight_trial " in command
                            enabled = command.endswith("RESTART=1")
                            colours = [[1, 0.62, 0.12, 0] if enabled else [0, 0, 0, 0]] * 2
                        else:
                            assert not enabled and command.startswith("SET_LED LED=daylight ")
                            tokens = dict(token.split("=", 1) for token in command.split()[1:])
                            colours = [
                                [
                                    float(tokens.get(key, 0))
                                    for key in ("RED", "GREEN", "BLUE", "WHITE")
                                ]
                            ] * 2
                        result = "ok"
                    case _:
                        pytest.fail(f"Unexpected method {request['method']}")
                await socket.send(
                    json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result})
                )

        layout = Layout((Device(DAYLIGHT, 2),), (Zone("chamber", ((DAYLIGHT, 1), (DAYLIGHT, 2))),))
        effect = PauseEffect.for_layout("prism_daylight_trial", layout)
        async with serve(peer, "127.0.0.1", 0) as server, asyncio.timeout(5):
            port = server.sockets[0].getsockname()[1]
            url = f"ws://127.0.0.1:{port}/websocket"
            output = AutomaticOutput(
                layout, url, scenario != "preview", reports.put_nowait, None, pause_effect=effect
            )
            if scenario == "wrong_target":
                with pytest.raises(MoonrakerError, match="must target only"):
                    await drive_leds(output, trial_seconds=1)
                assert writes == []
                return
            driver = asyncio.create_task(
                drive_leds(output, trial_seconds=None if scenario == "preview" else 0.8)
            )
            try:
                observer = await subscribers.get()
                report = await reports.get()
                if scenario == "preview":
                    assert "would start" in report and writes == []
                    return
                assert report == "paused: started 'led_effect prism_daylight_trial'"
                if scenario in ("resume", "disconnect"):
                    job = "printing"
                    if scenario == "disconnect":
                        await observer.close()
                        assert await reports.get() == "LED output waiting for ready Klipper status"
                        await subscribers.get()
                    else:
                        await observer.send(
                            json.dumps(
                                {
                                    "jsonrpc": "2.0",
                                    "method": "notify_status_update",
                                    "params": [{"print_stats": {"state": job}}, 2],
                                }
                            )
                        )
                    assert await reports.get() == "printing: 1 LED commands applied"
                    assert colours == [[1, 1, 1, 0]] * 2
                await driver
                assert (
                    await reports.get()
                    == "Trial ended. Restored 2 pixels and preserved 0 external changes."
                )
                assert colours == saved and not enabled
                assert writes[0] == "SET_LED_EFFECT EFFECT=prism_daylight_trial RESTART=1"
                assert writes[1] == "SET_LED_EFFECT EFFECT=prism_daylight_trial STOP=1"
                assert len(writes) == (3 if scenario == "timeout" else 4)
            finally:
                driver.cancel()
                with suppress(asyncio.CancelledError):
                    await driver

    asyncio.run(run())


def test_automatic_writes_steady_state_deltas_and_resumes_on_fresh_status(monkeypatch) -> None:
    monkeypatch.setattr("prism.automatic.BATCH_INTERVAL", 0.02)

    async def run() -> None:
        job = "complete"
        colour_data = [[0.24, 0.19, 0.14, 0]] * 5 + [[0, 0.25, 0, 0]]
        batches = []
        dispatch_times = []
        events = asyncio.Queue()
        reports = asyncio.Queue()

        async def peer(socket) -> None:
            async def reply(request, result):
                await socket.send(
                    json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result})
                )

            request = json.loads(await socket.recv())
            if request["method"] == "server.info":
                await reply(request, {"klippy_state": "ready"})

                async def register():
                    request = json.loads(await socket.recv())
                    assert request["method"] == "printer.objects.list"
                    await reply(request, {"objects": ["print_stats"]})
                    request = json.loads(await socket.recv())
                    assert request["method"] == "printer.objects.subscribe"
                    await reply(
                        request, {"status": {"print_stats": {"state": job}}, "eventtime": 0}
                    )

                await register()
                while True:
                    method, params = await events.get()
                    if method == "closed":
                        return
                    await socket.send(
                        json.dumps({"jsonrpc": "2.0", "method": method, "params": params})
                    )
                    if method == "notify_klippy_ready":
                        await register()

            assert request["method"] == "printer.objects.list"
            await reply(request, {"objects": [DAYLIGHT, DISPLAY, "print_stats", "webhooks"]})
            async for raw in socket:
                request = json.loads(raw)
                params = request["params"]
                if request["method"] == "printer.objects.query":
                    status = {"print_stats": {"state": job}, "webhooks": {"state": "ready"}}
                    if DAYLIGHT in params["objects"]:
                        status[DAYLIGHT] = {"color_data": colour_data}
                    assert DISPLAY not in params["objects"]
                    await reply(request, {"status": status})
                    continue

                assert request["method"] == "printer.gcode.script"
                lines = params["script"].splitlines()
                batches.append(lines)
                dispatch_times.append(asyncio.get_running_loop().time())
                for line in lines:
                    command, *arguments = line.split()
                    options = dict(argument.split("=", 1) for argument in arguments)
                    assert command == "SET_LED"
                    assert options["LED"] == "daylight"
                    pixel = int(options["INDEX"])
                    assert 1 <= pixel <= 5
                    colour_data[pixel - 1] = [
                        float(options[channel]) for channel in ("RED", "GREEN", "BLUE")
                    ] + [0]
                await reply(request, "ok")

        async def report(expected):
            assert await reports.get() == expected

        layout = Layout(
            (Device(DAYLIGHT, 6), Device(DISPLAY, 1)),
            (
                Zone("chamber", tuple((DAYLIGHT, index) for index in range(1, 6))),
                Zone("status", ((DISPLAY, 1),)),
            ),
        )
        async with serve(peer, "127.0.0.1", 0) as server, asyncio.timeout(5):
            port = server.sockets[0].getsockname()[1]
            output = AutomaticOutput(
                selected_layout(layout, [DAYLIGHT]),
                f"ws://127.0.0.1:{port}/websocket",
                apply=True,
                report=reports.put_nowait,
                api_key=None,
            )
            driver = asyncio.create_task(drive_leds(output))
            try:
                await report("idle: 0 LED commands applied")
                for eventtime, job in enumerate(("printing", "paused", "error"), start=1):
                    events.put_nowait(
                        ("notify_status_update", [{"print_stats": {"state": job}}, eventtime])
                    )
                    await report(f"{job}: 5 LED commands applied")
                events.put_nowait(("notify_klippy_disconnected", []))
                await report("LED output waiting for ready Klipper status")
                assert len(batches) == 6

                colour_data[:5] = [[0, 0, 0, 0]] * 5
                events.put_nowait(("notify_klippy_ready", []))
                await report("error: 5 LED commands applied")
                assert [len(batch) for batch in batches] == [4, 1] * 4
                assert all(batch[-1].endswith("TRANSMIT=1 SYNC=0") for batch in batches)
                assert all(
                    later - earlier >= 0.018
                    for earlier, later in zip(dispatch_times, dispatch_times[1:])
                )
                assert colour_data[:5] == [[1, 0.12, 0.15, 0]] * 5
                assert colour_data[5] == [0, 0.25, 0, 0]
            finally:
                driver.cancel()
                with suppress(asyncio.CancelledError):
                    await driver
                events.put_nowait(("closed", []))

    asyncio.run(run())


@pytest.mark.parametrize("interruption", ["job_change", "shutdown"])
def test_automatic_drops_remaining_batches_when_state_changes(interruption, monkeypatch) -> None:
    from prism.state import State

    monkeypatch.setattr("prism.automatic.BATCH_INTERVAL", 0)
    writes = []

    async def peer(socket) -> None:
        async for raw in socket:
            request = json.loads(raw)
            method = request["method"]
            if method == "printer.objects.list":
                result = {"objects": [DAYLIGHT, "print_stats", "webhooks"]}
            elif method == "printer.objects.query":
                current_job = "paused" if writes and interruption == "job_change" else "printing"
                if writes and interruption == "shutdown":
                    await socket.send(
                        json.dumps({"jsonrpc": "2.0", "method": "notify_klippy_shutdown"})
                    )
                result = {
                    "status": {
                        "webhooks": {"state": "ready"},
                        "print_stats": {"state": current_job},
                        DAYLIGHT: {"color_data": [[0, 0, 0, 0]] * 6},
                    }
                }
            else:
                assert method == "printer.gcode.script"
                writes.append(request["params"]["script"])
                result = "ok"
            await socket.send(
                json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result})
            )

    async def run() -> None:
        layout = Layout(
            (Device(DAYLIGHT, 6),),
            (Zone("chamber", tuple((DAYLIGHT, index) for index in range(1, 6))),),
        )
        async with serve(peer, "127.0.0.1", 0) as server, asyncio.timeout(5):
            port = server.sockets[0].getsockname()[1]
            output = AutomaticOutput(
                layout, f"ws://127.0.0.1:{port}/websocket", True, lambda message: None, None
            )
            assert await output.update(State.PRINTING) is False

    asyncio.run(run())
    assert len(writes) == 1
    assert len(writes[0].splitlines()) == 4


@pytest.mark.parametrize(
    "finish", ["timeout", "interrupt", "delayed", "pending", "queued", "lagged_restore"]
)
def test_timed_trial_restores_original_rgbw_and_preserves_other_writes(
    finish, monkeypatch
) -> None:
    monkeypatch.setattr("prism.automatic.BATCH_INTERVAL", 0)
    monkeypatch.setattr("prism.automatic.LED_ACK_TIMEOUT", 0.75)

    async def run() -> None:
        saved = [[0.746, 0.5, 0.04, 0.131], [0.11, 0.22, 0.33, 0], [0, 0.5, 0, 0]]
        colours = list(saved)
        external = [0.2, 0.4, 0.6, 0]
        job = "standby"
        events = asyncio.Queue()
        reports = asyncio.Queue()
        first_write = asyncio.Event()
        first_acknowledgement = asyncio.Event()
        writes = []
        stale_colours = None
        restoration_reads = []

        async def peer(socket) -> None:
            nonlocal stale_colours

            async def reply(request, result):
                await socket.send(
                    json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result})
                )

            async for raw in socket:
                request = json.loads(raw)
                match request["method"]:
                    case "server.info":
                        await reply(request, {"klippy_state": "ready"})
                    case "printer.objects.list":
                        await reply(request, {"objects": [DAYLIGHT, "print_stats", "webhooks"]})
                    case "printer.objects.subscribe":
                        await reply(
                            request, {"status": {"print_stats": {"state": job}}, "eventtime": 0}
                        )
                        while (event := await events.get()) is not None:
                            await socket.send(json.dumps(event))
                        return
                    case "printer.objects.query":
                        reported = colours if stale_colours is None else stale_colours
                        stale_colours = None
                        if finish == "lagged_restore" and len(writes) == 3:
                            restoration_reads.append(reported.copy())
                        status = {
                            DAYLIGHT: {"color_data": reported},
                            "webhooks": {"state": "ready"},
                            "print_stats": {"state": job},
                        }
                        await reply(request, {"status": status})
                    case "printer.gcode.script":
                        lines = request["params"]["script"].splitlines()
                        writes.append(lines)
                        if finish == "lagged_restore" and len(writes) == 3:
                            stale_colours = colours.copy()
                        if finish == "delayed" and len(writes) > 1:
                            assert first_acknowledgement.is_set()
                        for line in lines:
                            command, *tokens = line.split()
                            options = dict(token.split("=", 1) for token in tokens)
                            assert command == "SET_LED" and options["LED"] == "daylight"
                            index = int(options["INDEX"])
                            assert index in (1, 2)
                            if finish != "queued":
                                colours[index - 1] = [
                                    float(options.get(channel, 0))
                                    for channel in ("RED", "GREEN", "BLUE", "WHITE")
                                ]
                        first_write.set()
                        if finish == "delayed" and len(writes) == 1:
                            await asyncio.sleep(0.45)
                            first_acknowledgement.set()
                        if finish not in {"pending", "queued"} or len(writes) > 1:
                            await reply(request, "ok")
                    case _:
                        pytest.fail(f"Unexpected request {request['method']}")

        layout = Layout((Device(DAYLIGHT, 3),), (Zone("chamber", ((DAYLIGHT, 1), (DAYLIGHT, 2))),))
        async with serve(peer, "127.0.0.1", 0) as server, asyncio.timeout(5):
            port = server.sockets[0].getsockname()[1]
            output = AutomaticOutput(
                layout, f"ws://127.0.0.1:{port}/websocket", True, reports.put_nowait, None
            )
            duration = 4 if finish == "interrupt" else 0.35
            driver = asyncio.create_task(drive_leds(output, trial_seconds=duration))
            try:
                await first_write.wait()
                if finish == "queued":
                    with pytest.raises(MoonrakerError, match="may still be queued"):
                        await driver
                    assert len(writes) == 1
                elif finish in {"pending", "delayed"}:
                    await driver
                    assert len(writes) == 2
                else:
                    assert await reports.get() == "idle: 2 LED commands applied"
                    job = "paused"
                    events.put_nowait(
                        {
                            "jsonrpc": "2.0",
                            "method": "notify_status_update",
                            "params": [{"print_stats": {"state": job}}, 1],
                        }
                    )
                    assert await reports.get() == "paused: 2 LED commands applied"
                    if finish == "interrupt":
                        colours[1] = external
                        driver.cancel()
                        with pytest.raises(asyncio.CancelledError):
                            await driver
                    else:
                        await driver
                    assert len(writes) == 3
            finally:
                if not driver.done():
                    driver.cancel()
                    with suppress(asyncio.CancelledError):
                        await driver
                events.put_nowait(None)

        recorded_reports = [reports.get_nowait() for _ in range(reports.qsize())]
        if finish in {"pending", "delayed", "queued"}:
            assert any(
                "in-flight LED update before restoration" in line for line in recorded_reports
            )
        if finish == "queued":
            assert colours == saved
            return
        if finish == "interrupt":
            assert colours == [saved[0], external, saved[2]]
            assert (
                "Trial ended. Restored 1 pixel and preserved 1 external change."
                in recorded_reports
            )
        else:
            assert colours == saved
            assert (
                "Trial ended. Restored 2 pixels and preserved 0 external changes."
                in recorded_reports
            )
        assert "RED=0.746" in writes[-1][0]
        assert "WHITE=0.131" in writes[-1][0]
        if finish == "lagged_restore":
            stale, restored = restoration_reads
            assert stale != saved
            assert restored == saved

    asyncio.run(run())


@pytest.mark.parametrize("reported_order", ["GRBW", "GRB"])
def test_live_white_channel_requires_matching_klipper_configuration(reported_order) -> None:
    from prism.state import State

    device_name = "neopixel toolhead"
    writes = []

    async def peer(socket) -> None:
        async for message in socket:
            request = json.loads(message)
            match request["method"]:
                case "printer.objects.list":
                    result = {"objects": [device_name, "configfile", "print_stats", "webhooks"]}
                case "printer.objects.query":
                    status = {
                        "print_stats": {"state": "printing"},
                        "webhooks": {"state": "ready"},
                        "configfile": {
                            "settings": {device_name: {"color_order": [reported_order]}}
                        },
                        device_name: {"color_data": [[0, 0, 0, 0]] * 3},
                    }
                    result = {"status": {key: status[key] for key in request["params"]["objects"]}}
                case "printer.gcode.script":
                    writes.append(request["params"]["script"])
                    result = "ok"
                case _:
                    pytest.fail(f"Unexpected request {request['method']}")
            await socket.send(
                json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result})
            )

    async def run() -> None:
        layout = Layout(
            (Device(device_name, 3, ("GRBW",) * 3),),
            (
                Zone("logo", ((device_name, 1),)),
                Zone("nozzle", ((device_name, 2), (device_name, 3)), prefer_white=True),
            ),
        )
        async with serve(peer, "127.0.0.1", 0) as server, asyncio.timeout(5):
            port = server.sockets[0].getsockname()[1]
            output = AutomaticOutput(
                selected_layout(layout, [device_name]),
                f"ws://127.0.0.1:{port}/websocket",
                True,
                lambda message: None,
                None,
            )
            if reported_order == "GRBW":
                assert await output.update(State.PRINTING)
            else:
                with pytest.raises(MoonrakerError, match="color_order differs from Klipper"):
                    await output.update(State.PRINTING)

    asyncio.run(run())
    if reported_order == "GRBW":
        assert len(writes) == 1
        assert writes[0].splitlines() == [
            "SET_LED LED=toolhead INDEX=1 RED=0.16 GREEN=0.86 BLUE=0.41 TRANSMIT=0 SYNC=0",
            "SET_LED LED=toolhead INDEX=2 RED=0.00 GREEN=0.00 BLUE=0.00 "
            "WHITE=1.00 TRANSMIT=0 SYNC=0",
            "SET_LED LED=toolhead INDEX=3 RED=0.00 GREEN=0.00 BLUE=0.00 "
            "WHITE=1.00 TRANSMIT=1 SYNC=0",
        ]
    else:
        assert writes == []


def test_progress_subscription_updates_only_at_the_next_brightness_step(monkeypatch) -> None:
    monkeypatch.setattr("prism.automatic.BATCH_INTERVAL", 0)

    async def run() -> None:
        computed_progress = 0.2
        colours = [[0, 0, 0, 0] for _ in range(5)]
        events = asyncio.Queue()
        reports = asyncio.Queue()
        writes = []
        output_connections = 0

        async def peer(socket) -> None:
            nonlocal output_connections

            async def reply(request, result):
                response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
                await socket.send(json.dumps(response))

            async for raw in socket:
                request = json.loads(raw)
                match request["method"]:
                    case "server.info":
                        await reply(request, {"klippy_state": "ready"})
                    case "printer.objects.list":
                        await reply(
                            request, {"objects": [DAYLIGHT, "print_stats", "virtual_sdcard"]}
                        )
                    case "printer.objects.subscribe":
                        assert request["params"]["objects"] == {
                            "print_stats": ["state"],
                            "virtual_sdcard": ["progress"],
                        }
                        await reply(
                            request,
                            {
                                "status": {
                                    "print_stats": {"state": "printing"},
                                    "virtual_sdcard": {"progress": computed_progress},
                                },
                                "eventtime": 0,
                            },
                        )
                        while (event := await events.get()) is not None:
                            await socket.send(json.dumps(event))
                        return
                    case "printer.objects.query":
                        fields = request["params"]["objects"]
                        if DAYLIGHT in fields:
                            output_connections += 1
                        status = {
                            DAYLIGHT: {"color_data": colours},
                            "webhooks": {"state": "ready"},
                            "print_stats": {"state": "printing"},
                            "virtual_sdcard": {"progress": computed_progress},
                        }
                        await reply(request, {"status": {name: status[name] for name in fields}})
                    case "printer.gcode.script":
                        command = request["params"]["script"]
                        writes.append(command)
                        tokens = dict(token.split("=", 1) for token in command.split()[1:])
                        colours[int(tokens["INDEX"]) - 1] = [
                            float(tokens[name]) for name in ("RED", "GREEN", "BLUE")
                        ] + [0]
                        await reply(request, "ok")
                    case _:
                        pytest.fail(f"Unexpected request {request['method']}")

        layout = Layout(
            (Device(DAYLIGHT, 5),),
            (
                Zone(
                    "progress",
                    tuple((DAYLIGHT, index) for index in range(1, 6)),
                    progress_bar=True,
                ),
            ),
        )
        async with serve(peer, "127.0.0.1", 0) as server, asyncio.timeout(5):
            port = server.sockets[0].getsockname()[1]
            output = AutomaticOutput(
                selected_layout(layout, [DAYLIGHT]),
                f"ws://127.0.0.1:{port}/websocket",
                True,
                reports.put_nowait,
                None,
            )
            task = asyncio.create_task(drive_leds(output))
            try:
                assert await reports.get() == "printing: 1 LED commands applied"
                for offset, fractions in ((1, (0.201, 0.209, 0.4)), (4, (0.401, 0.409, 0.45))):
                    for eventtime, fraction in enumerate(fractions, start=offset):
                        computed_progress = fraction
                        events.put_nowait(
                            {
                                "jsonrpc": "2.0",
                                "method": "notify_status_update",
                                "params": [{"virtual_sdcard": {"progress": fraction}}, eventtime],
                            }
                        )
                    assert await reports.get() == "printing: 1 LED commands applied"
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                events.put_nowait(None)

        assert output_connections == 3
        assert len(writes) == 3
        assert "INDEX=1 " in writes[0]
        assert "INDEX=2 " in writes[1]
        assert "INDEX=3 " in writes[2]
        assert colours == [[1, 1, 1, 0]] * 2 + [[0.25, 0.25, 0.25, 0]] + [[0, 0, 0, 0]] * 2

    asyncio.run(run())


@pytest.mark.parametrize("finish", ["resume", "trial", "configured_trial", "lifecycle"])
def test_animations_follow_job_state_and_trial_duration(finish, monkeypatch) -> None:
    configured = finish == "configured_trial"
    if not configured:
        monkeypatch.setattr("prism.automatic.ANIMATION_INTERVAL", 0.07)
        monkeypatch.setattr("prism.theme.JOB_ANIMATION_SPEED", 1.0)
        monkeypatch.setattr("prism.automatic.BATCH_INTERVAL", 0.025)

    async def run() -> None:
        job = "paused"
        saved = [[0.1, 0.2, 0.3, 0.4]] * 3 if configured else [[0, 0, 0, 0]]
        colours = saved.copy()
        events = asyncio.Queue()
        reports = asyncio.Queue()
        writes = asyncio.Queue()
        dispatch_times = []
        output_connections = 0

        async def peer(socket) -> None:
            nonlocal output_connections

            async def reply(request, result):
                await socket.send(
                    json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result})
                )

            request = json.loads(await socket.recv())
            if request["method"] == "server.info":
                await reply(request, {"klippy_state": "ready"})
                request = json.loads(await socket.recv())
                assert request["method"] == "printer.objects.list"
                await reply(request, {"objects": ["print_stats"]})
                request = json.loads(await socket.recv())
                assert request["method"] == "printer.objects.subscribe"
                await reply(request, {"status": {"print_stats": {"state": job}}, "eventtime": 0})
                while (event := await events.get()) is not None:
                    await socket.send(json.dumps(event))
                return

            assert request["method"] == "printer.objects.list"
            output_connections += 1
            connection_id = output_connections
            await reply(request, {"objects": [DAYLIGHT, "print_stats", "webhooks"]})
            async for raw in socket:
                request = json.loads(raw)
                if request["method"] == "printer.objects.query":
                    fields = request["params"]["objects"]
                    status = {
                        DAYLIGHT: {"color_data": colours},
                        "print_stats": {"state": job},
                        "webhooks": {"state": "ready"},
                    }
                    await reply(request, {"status": {name: status[name] for name in fields}})
                    continue

                assert request["method"] == "printer.gcode.script"
                commands = request["params"]["script"].splitlines()
                assert 1 <= len(commands) <= 4
                for command in commands:
                    tokens = dict(token.split("=", 1) for token in command.split()[1:])
                    assert tokens["LED"] == "daylight"
                    value = [
                        float(tokens.get(channel, 0))
                        for channel in ("RED", "GREEN", "BLUE", "WHITE")
                    ]
                    if "INDEX" in tokens:
                        colours[int(tokens["INDEX"]) - 1] = value
                    else:
                        colours[:] = [value] * len(colours)
                if finish == "lifecycle" and not dispatch_times:
                    for event in ("notify_klippy_shutdown", "notify_klippy_ready"):
                        await socket.send(json.dumps({"jsonrpc": "2.0", "method": event}))
                dispatch_times.append(asyncio.get_running_loop().time())
                writes.put_nowait((connection_id, colours.copy()))
                await reply(request, "ok")

        zones = (Zone("chamber", ((DAYLIGHT, 1),)),)
        if configured:
            solid_error = Animation(Pattern.SOLID, brightness=0.5)
            zones = (
                Zone(
                    "logo",
                    ((DAYLIGHT, 1),),
                    paused_animation=Animation(Pattern.SOLID, brightness=0.5),
                    error_animation=solid_error,
                ),
                Zone(
                    "chamber",
                    ((DAYLIGHT, 3), (DAYLIGHT, 2)),
                    paused_animation=Animation(Pattern.SCANNER, speed=2),
                    error_animation=solid_error,
                ),
            )
        layout = Layout((Device(DAYLIGHT, len(colours)),), zones)
        async with serve(peer, "127.0.0.1", 0) as server, asyncio.timeout(5):
            port = server.sockets[0].getsockname()[1]
            output = AutomaticOutput(
                layout,
                f"ws://127.0.0.1:{port}/websocket",
                True,
                reports.put_nowait,
                None,
            )
            duration = {"trial": 0.4, "configured_trial": 1.9}.get(finish)
            driver = asyncio.create_task(drive_leds(output, animate=True, trial_seconds=duration))
            try:
                assert (
                    await reports.get() == f"paused: {3 if configured else 1} LED commands applied"
                )
                first_connection, first_frame = await writes.get()
                second_connection, second_frame = await writes.get()
                assert first_connection == second_connection == 1
                assert first_frame != second_frame
                if configured:
                    solid = [0.5, 0.31, 0.06, 0]
                    lit = [1, 0.62, 0.12, 0]
                    off = [0, 0, 0, 0]
                    assert first_frame == [solid, off, lit]
                    assert second_frame == [solid, lit, off]
                    job = "error"
                    events.put_nowait(
                        {
                            "jsonrpc": "2.0",
                            "method": "notify_status_update",
                            "params": [{"print_stats": {"state": job}}, 1],
                        }
                    )
                    assert await reports.get() == "error: 1 LED commands applied"
                    assert await writes.get() == (2, [[0.5, 0.06, 0.07, 0]] * 3)
                else:
                    assert second_frame[0][0] < first_frame[0][0]

                if duration is not None:
                    await driver
                    assert await reports.get() == (
                        f"Trial ended. Restored {3 if configured else 1} "
                        f"{'pixels' if configured else 'pixel'} and preserved 0 external changes."
                    )
                    assert colours == saved
                    if configured:
                        assert await writes.get() == (3, saved)
                        assert writes.empty()
                else:
                    job = "printing"
                    events.put_nowait(
                        {
                            "jsonrpc": "2.0",
                            "method": "notify_status_update",
                            "params": [{"print_stats": {"state": job}}, 1],
                        }
                    )
                    assert await reports.get() == "printing: 1 LED commands applied"
                    assert await writes.get() == (2, [[1, 1, 1, 0]])
                    await asyncio.sleep(0.22)
                    assert writes.empty()
                assert output_connections == (3 if configured else 2)
            finally:
                driver.cancel()
                with suppress(asyncio.CancelledError):
                    await driver
                events.put_nowait(None)

        minimum_gap = 0.49 if configured else 0.022
        assert all(
            later - earlier >= minimum_gap
            for earlier, later in zip(dispatch_times, dispatch_times[1:])
        )

    asyncio.run(run())
