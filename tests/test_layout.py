import tomllib
from pathlib import Path

import pytest

from prism.klipper_led import output_target
from prism.layout import LayoutError, load_layout, parse_layout

EXAMPLE_LAYOUTS = Path(__file__).resolve().parents[1] / "examples" / "layouts"


@pytest.mark.parametrize(
    "path", sorted(EXAMPLE_LAYOUTS.rglob("*.toml")), ids=lambda path: path.name
)
def test_example_layouts_use_klipper_output_targets(path: Path) -> None:
    layout = load_layout(path)
    for device in layout.devices:
        assert output_target(device)


def test_route_preserves_segment_order_and_unassigned_pixels() -> None:
    data = tomllib.loads("""
        [devices.first]
        pixel_count = 5

        [devices.second]
        pixel_count = 2

        [[zones.chamber.segments]]
        device = "first"
        pixels = [5, "3-2"]

        [[zones.chamber.segments]]
        device = "second"
        pixels = ["2-1"]

        [[zones.logo.segments]]
        device = "first"
        pixels = [1]
        """)
    layout = parse_layout(data)
    colours = tuple((index, 0, 0) for index in range(1, 6))
    white = (255, 255, 255)

    assert layout.route({"chamber": colours, "logo": (white,)}) == {
        "first": {1: white, 2: colours[2], 3: colours[1], 5: colours[0]},
        "second": {1: colours[4], 2: colours[3]},
    }


@pytest.mark.parametrize(
    ("segment", "message"),
    [
        ({"device": "other", "pixels": [2]}, "unknown device"),
        ({"device": "strip", "pixels": [0]}, "indices must be within"),
        ({"device": "strip", "pixels": ["4-2"]}, "indices must be within"),
        ({"device": "strip", "pixels": [True]}, "entries must be integers"),
        ({"device": "strip", "pixels": ["1:3"]}, "entries must be integers"),
        ({"device": "strip", "pixels": []}, "non-empty array"),
        ({"device": "strip", "pixels": ["2-3", 3]}, "already assigned to zone 'chamber'"),
        ({"device": "strip", "pixels": [1]}, "already assigned to zone 'logo'"),
    ],
)
def test_layout_rejects_invalid_assignments(segment, message: str) -> None:
    data = {
        "devices": {"strip": {"pixel_count": 3}},
        "zones": {
            "logo": {"segments": [{"device": "strip", "pixels": [1]}]},
            "chamber": {"segments": [segment]},
        },
    }
    with pytest.raises(LayoutError, match=message):
        parse_layout(data)


@pytest.mark.parametrize(
    ("animations", "field"),
    [
        ([], ""),
        ({"printing": {}}, ""),
        ({"paused": "pulse"}, "paused"),
        ({"paused": {"pattern": "blink"}}, "paused.pattern"),
        ({"paused": {"speed": True}}, "paused.speed"),
        ({"paused": {"speed": 0}}, "paused.speed"),
        ({"paused": {"speed": 0.1}}, "paused.speed"),
        ({"paused": {"speed": 2.1}}, "paused.speed"),
        ({"error": {"brightness": float("nan")}}, "error.brightness"),
        ({"error": {"brightness": 1.1}}, "error.brightness"),
        ({"error": {"speed": float("inf")}}, "error.speed"),
    ],
)
def test_layout_rejects_invalid_animations(animations, field: str) -> None:
    data = {
        "devices": {"strip": {"pixel_count": 1}},
        "zones": {
            "logo": {
                "segments": [{"device": "strip", "pixels": [1]}],
                "animations": animations,
            }
        },
    }
    with pytest.raises(
        LayoutError, match=rf"zones\.logo\.animations{'.' + field if field else ''}"
    ):
        parse_layout(data)
