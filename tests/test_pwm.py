import asyncio
import json
from pathlib import Path

import pytest

from prism.cli import main

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/layouts/pwm-chamber.toml"
PIN = "output_pin chamber_light"


def test_pwm_previews_a_mono_zone_and_scaled_value(capsys) -> None:
    main(
        [
            "simulate",
            "--layout",
            str(EXAMPLE),
            "--scene",
            "idle",
            "--view",
            "devices",
            "--no-colour",
        ]
    )
    assert "output_pin chamber_light #3C3C3C" in capsys.readouterr().out

    main(["plan-leds", "--layout", str(EXAMPLE), "--scene", "idle"])
    assert capsys.readouterr().out == "SET_PIN PIN=chamber_light VALUE=24\n"

    main(["plan-leds", "--layout", str(EXAMPLE), "--scene", "printing"])
    assert capsys.readouterr().out == "SET_PIN PIN=chamber_light VALUE=100\n"


@pytest.mark.parametrize("configuration", ["pwm", "digital", "wrong_scale", "macro"])
def test_pwm_trial_verifies_delayed_output_and_restores_only_the_light(
    configuration, capsys, monkeypatch
) -> None:
    pytest.importorskip("websockets")
    from websockets.asyncio.server import serve

    monkeypatch.setattr("prism.automatic.BATCH_INTERVAL", 0)

    async def run() -> None:
        duty = 0.375
        pending = None
        delay_read = False
        writes = []
        output_reads = 0

        async def peer(socket) -> None:
            nonlocal duty, pending, delay_read, output_reads

            async def reply(request, result):
                response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
                await socket.send(json.dumps(response))

            async for message in socket:
                request = json.loads(message)
                match request["method"]:
                    case "server.info":
                        await reply(request, {"klippy_state": "ready"})
                    case "printer.objects.list":
                        objects = [PIN, "output_pin unrelated", "print_stats", "webhooks"]
                        if configuration == "macro":
                            objects.append("gcode_macro SET_PIN")
                        await reply(request, {"objects": objects})
                    case "printer.objects.subscribe":
                        await reply(
                            request,
                            {
                                "status": {"print_stats": {"state": "standby"}},
                                "eventtime": 0,
                            },
                        )
                        await socket.wait_closed()
                        return
                    case "printer.objects.query":
                        fields = request["params"]["objects"]
                        if PIN in fields and pending is not None:
                            output_reads += 1
                            if delay_read:
                                delay_read = False
                            else:
                                duty, pending = pending, None
                        pin_settings = {
                            "pwm": configuration != "digital",
                            "scale": 10 if configuration == "wrong_scale" else 100,
                        }
                        status = {
                            PIN: {"value": duty},
                            "print_stats": {"state": "standby"},
                            "webhooks": {"state": "ready"},
                            "configfile": {"settings": {PIN: pin_settings}},
                        }
                        assert "output_pin unrelated" not in fields
                        await reply(request, {"status": {name: status[name] for name in fields}})
                    case "printer.gcode.script":
                        assert configuration == "pwm"
                        script = request["params"]["script"]
                        writes.append(script)
                        command, pin_argument, value_argument = script.split()
                        assert command == "SET_PIN" and pin_argument == "PIN=chamber_light"
                        pending = float(value_argument.removeprefix("VALUE=")) / 100
                        delay_read = True
                        await reply(request, "ok")
                    case _:
                        pytest.fail(f"Unexpected request {request['method']}")

        async with serve(peer, "127.0.0.1", 0) as server, asyncio.timeout(5):
            port = server.sockets[0].getsockname()[1]
            args = [
                "drive-leds",
                "--layout",
                str(EXAMPLE),
                "--device",
                PIN,
                "--url",
                f"ws://127.0.0.1:{port}/websocket",
                "--apply",
                "--trial-seconds",
                "0.8",
            ]
            if configuration == "pwm":
                await asyncio.to_thread(main, args)
            else:
                with pytest.raises(SystemExit) as error:
                    await asyncio.to_thread(main, args)
                assert error.value.code == 1

        assert duty == 0.375 and pending is None
        if configuration == "pwm":
            assert writes == [
                "SET_PIN PIN=chamber_light VALUE=24",
                "SET_PIN PIN=chamber_light VALUE=37.5",
            ]
            assert output_reads == 4
            assert "Restored 1 pixel" in capsys.readouterr().out
        else:
            assert writes == []
            expected_error = "native SET_PIN" if configuration == "macro" else "must be PWM"
            assert expected_error in capsys.readouterr().err

    asyncio.run(run())
