from pathlib import Path

from prism.cli import main


def test_cli_previews_concurrent_conditions_and_independent_zones(capsys) -> None:
    main(["simulate", "--scene", "printing", "--scene", "paused", "--no-colour"])
    output = capsys.readouterr().out

    assert output.splitlines()[0] == "printing (conditions: heating, printing)"
    assert "logo [solid] #2ADC69" in output
    assert "chamber [solid] #FFFFFF" in output

    assert "paused (conditions: paused)" in output
    assert "0.00s  logo [pulse] #FF9D1E" in output
    assert "0.50s  logo [pulse] #331F06" in output


def test_levelling_preview_shows_scanner_return_to_start(capsys) -> None:
    main(["simulate", "--scene", "gantry-levelling", "--no-colour"])
    lines = capsys.readouterr().out.splitlines()

    assert len(lines) == 12
    assert "0.00s  logo [scanner] #9A3CF5 #000000 #000000" in lines[1]
    assert "0.25s  logo [scanner] #000000 #9A3CF5 #000000" in lines[2]
    assert "1.25s" in lines[6]
    assert "chamber [scanner] #000000 #000000 #000000 #000000 #000000 #9A3CF5" in lines[6]
    assert "2.50s" in lines[-1]
    assert "chamber [scanner] #9A3CF5 #000000 #000000 #000000 #000000 #000000" in lines[-1]


def test_cli_routes_custom_layout_to_device_order(tmp_path, capsys) -> None:
    path = tmp_path / "layout.toml"
    path.write_text(
        """
        [devices.toolhead]
        pixel_count = 4

        [[zones.logo.segments]]
        device = "toolhead"
        pixels = [3]

        [[zones.nozzle.segments]]
        device = "toolhead"
        pixels = ["2-1"]
        """,
        encoding="utf-8",
    )

    main(
        [
            "simulate",
            "--scene",
            "printing",
            "--layout",
            str(path),
            "--view",
            "devices",
            "--no-colour",
        ]
    )

    assert "toolhead #FFFFFF #FFFFFF #2ADC69 --" in capsys.readouterr().out


def test_simulator_fills_only_completed_progress_pixels(capsys) -> None:
    layout = str(Path(__file__).resolve().parents[1] / "examples/layouts/disco-progress.toml")
    main(
        [
            "simulate",
            "--layout",
            layout,
            "--scene",
            "printing",
            "--progress",
            "40",
            "--no-colour",
        ]
    )
    frame = capsys.readouterr().out.splitlines()[1]
    pixels = frame.split("print_progress [progress] ")[1].split()
    assert pixels == ["#FFFFFF"] * 7 + ["#333333"] + ["#000000"] * 10

    main(
        [
            "plan-leds",
            "--layout",
            layout,
            "--scene",
            "printing",
            "--progress",
            "0",
        ]
    )
    assert capsys.readouterr().out.splitlines() == [
        "SET_LED LED=progress_bar RED=0.00 GREEN=0.00 BLUE=0.00 TRANSMIT=1 SYNC=0"
    ]


def test_progress_45_percent_shows_four_full_pixels_and_a_half_pixel(tmp_path, capsys) -> None:
    layout = tmp_path / "progress.toml"
    layout.write_text(
        """
        [devices."neopixel bar"]
        pixel_count = 10

        [zones.progress]
        progress_bar = true

        [[zones.progress.segments]]
        device = "neopixel bar"
        pixels = ["1-10"]
        """,
        encoding="utf-8",
    )
    main(
        [
            "simulate",
            "--layout",
            str(layout),
            "--scene",
            "printing",
            "--progress",
            "45",
            "--no-colour",
        ]
    )
    frame = capsys.readouterr().out.splitlines()[1]
    pixels = frame.split("progress [progress] ")[1].split()
    assert pixels == ["#FFFFFF"] * 4 + ["#808080"] + ["#000000"] * 5

    main(["plan-leds", "--layout", str(layout), "--scene", "printing", "--progress", "45"])
    commands = capsys.readouterr().out.splitlines()
    assert commands[4] == (
        "SET_LED LED=bar INDEX=5 RED=0.50 GREEN=0.50 BLUE=0.50 TRANSMIT=0 SYNC=0"
    )
