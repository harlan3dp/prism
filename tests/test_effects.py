import pytest

from prism.effects import Effect, Pattern, progress_frame

BLUE = (0, 0, 255)
OFF = (0, 0, 0)


@pytest.mark.parametrize(
    ("progress", "expected"),
    [(0, (OFF, OFF)), (1, (BLUE, BLUE)), (1.5, (BLUE, BLUE)), (-0.1, (OFF, OFF))],
)
def test_progress_frame_clamps_to_the_zone(progress, expected) -> None:
    assert progress_frame(BLUE, progress, 2) == expected


@pytest.mark.parametrize("speed", [0, -1, float("nan"), float("inf")])
def test_effect_requires_a_positive_finite_speed(speed) -> None:
    with pytest.raises(ValueError, match="speed must be finite and positive"):
        Effect(Pattern.SCANNER, BLUE, speed=speed)


@pytest.mark.parametrize("brightness", [1.1, -0.1, float("nan")])
def test_effect_requires_normalized_brightness(brightness) -> None:
    with pytest.raises(ValueError, match="brightness must be between 0 and 1"):
        Effect(Pattern.SOLID, BLUE, brightness=brightness)
