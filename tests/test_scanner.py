"""Tests for the time-based scanner effect."""

import pytest

from prism.effects import scanner_frame

PURPLE = (160, 40, 255)
OFF = (0, 0, 0)


@pytest.mark.parametrize(
    ("elapsed", "lit_index"),
    [(0, 0), (0.124, 0), (0.125, 1), (0.25, 2), (0.375, 3), (0.5, 2), (0.625, 1), (0.75, 0)],
)
def test_scanner_moves_one_pixel_per_step_without_holding_ends(
    elapsed: float, lit_index: int
) -> None:
    expected = tuple(PURPLE if i == lit_index else OFF for i in range(4))
    assert scanner_frame(PURPLE, 4, elapsed, 0.125) == expected


def test_scanner_can_sample_times_out_of_order_and_change_speed() -> None:
    assert scanner_frame(PURPLE, 3, 12.5, 0.5) == (OFF, PURPLE, OFF)
    assert scanner_frame(PURPLE, 3, 0.5, 0.5) == (OFF, PURPLE, OFF)
    assert scanner_frame(PURPLE, 3, 0.5, 0.25) == (OFF, OFF, PURPLE)
    assert scanner_frame(PURPLE, 2, 0.25, 0.25) == (OFF, PURPLE)


def test_empty_and_single_pixel_frames() -> None:
    assert scanner_frame(PURPLE, 0, 0, 1) == ()
    assert scanner_frame(PURPLE, 1, 25, 1) == (PURPLE,)


@pytest.mark.parametrize(
    ("pixel_count", "elapsed", "step_seconds"),
    [
        (-1, 0, 1),
        (4, -0.1, 1),
        (4, float("inf"), 1),
        (4, float("nan"), 1),
        (4, 0, 0),
        (4, 0, -1),
        (4, 0, float("inf")),
        (4, 0, float("nan")),
        (0, -0.1, 1),
    ],
)
def test_invalid_geometry_or_timing_raises_value_error(
    pixel_count: int, elapsed: float, step_seconds: float
) -> None:
    with pytest.raises(ValueError):
        scanner_frame(PURPLE, pixel_count, elapsed, step_seconds)
