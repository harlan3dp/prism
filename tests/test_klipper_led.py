import pytest

from prism.cli import main
from prism.klipper_led import plan_led_commands
from prism.layout import Device, Layout, LayoutError, Zone


def test_plan_leds_batches_mixed_toolhead_and_broadcasts_uniform_bar(tmp_path, capsys) -> None:
    layout = tmp_path / "layout.toml"
    layout.write_text(
        """
        [devices."neopixel toolhead"]
        pixel_count = 3

        [devices."neopixel bar"]
        pixel_count = 18

        [[zones.logo.segments]]
        device = "neopixel toolhead"
        pixels = [1]

        [[zones.nozzle.segments]]
        device = "neopixel toolhead"
        pixels = ["2-3"]

        [[zones.chamber.segments]]
        device = "neopixel bar"
        pixels = ["1-18"]
        """,
        encoding="utf-8",
    )
    main(["plan-leds", "--layout", str(layout), "--scene", "printing"])

    assert capsys.readouterr().out.splitlines() == [
        "SET_LED LED=toolhead INDEX=1 RED=0.16 GREEN=0.86 BLUE=0.41 TRANSMIT=0 SYNC=0",
        "SET_LED LED=toolhead INDEX=2 RED=1.00 GREEN=1.00 BLUE=1.00 TRANSMIT=0 SYNC=0",
        "SET_LED LED=toolhead INDEX=3 RED=1.00 GREEN=1.00 BLUE=1.00 TRANSMIT=1 SYNC=0",
        "SET_LED LED=bar RED=1.00 GREEN=1.00 BLUE=1.00 TRANSMIT=1 SYNC=0",
    ]


def test_sparse_uniform_zone_only_updates_its_indices() -> None:
    device = Device("neopixel strip", 4)
    zone = Zone("logo", ((device.name, 4), (device.name, 2)))
    commands = plan_led_commands(Layout((device,), (zone,)), {"logo": ((0, 0, 255),) * 2})

    assert commands == (
        "SET_LED LED=strip INDEX=2 RED=0.00 GREEN=0.00 BLUE=1.00 TRANSMIT=0 SYNC=0",
        "SET_LED LED=strip INDEX=4 RED=0.00 GREEN=0.00 BLUE=1.00 TRANSMIT=1 SYNC=0",
    )


@pytest.mark.parametrize("name", ["strip", "output_pin strip", "neopixel strip with spaces"])
def test_preview_requires_a_valid_neopixel_object_name(name: str) -> None:
    layout = Layout((Device(name, 1),), (Zone("logo", ((name, 1),)),))
    with pytest.raises(LayoutError, match="full NeoPixel object name"):
        plan_led_commands(layout, {"logo": ((0, 0, 0),)})


def test_neopixel_plan_prefers_white_only_for_configured_rgbw_pixels() -> None:
    from prism.klipper_led import output_frame
    from prism.layout import parse_layout

    name = "neopixel mixed"
    layout = parse_layout(
        {
            "devices": {name: {"pixel_count": 4, "color_order": ["GRBW", "GRB", "GRBW", "RGBW"]}},
            "zones": {
                "logo": {"segments": [{"device": name, "pixels": [1]}]},
                "nozzle": {
                    "prefer_white": True,
                    "segments": [{"device": name, "pixels": ["2-4"]}],
                },
            },
        }
    )
    frames = {
        "logo": ((255, 255, 255),),
        "nozzle": ((255, 255, 255), (128, 128, 128), (60, 48, 36)),
    }
    assert output_frame(layout, frames)[name] == {
        1: (1, 1, 1, 0),
        2: (1, 1, 1, 0),
        3: (0, 0, 0, 0.5),
        4: (0.24, 0.19, 0.14, 0),
    }
    assert plan_led_commands(layout, frames)[2] == (
        "SET_LED LED=mixed INDEX=3 RED=0.00 GREEN=0.00 BLUE=0.00 WHITE=0.50 TRANSMIT=0 SYNC=0"
    )
