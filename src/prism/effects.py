"""Pure pixel rendering shared by the simulator and future lighting outputs."""

from dataclasses import dataclass
from enum import StrEnum
from math import cos, inf, isfinite, nextafter, tau

RGB = tuple[int, int, int]
Frame = tuple[RGB, ...]
SCANNER_STEP_SECONDS = 0.25
PROGRESS_LEVELS_PER_PIXEL = 20


def progress_levels(progress: float, pixel_count: int) -> int:
    """Count completed brightness steps across the bar, with 20 steps per pixel."""
    return int(nextafter(progress * pixel_count * PROGRESS_LEVELS_PER_PIXEL, inf))


def progress_frame(colour: RGB, progress: float, pixel_count: int) -> Frame:
    full, partial = divmod(progress_levels(progress, pixel_count), PROGRESS_LEVELS_PER_PIXEL)
    pixels = (colour,) * full
    if partial:
        brightness = partial / PROGRESS_LEVELS_PER_PIXEL
        red, green, blue = colour
        pixels += ((round(red * brightness), round(green * brightness), round(blue * brightness)),)
    return pixels + ((0, 0, 0),) * (pixel_count - len(pixels))


class Pattern(StrEnum):
    SOLID = "solid"
    PULSE = "pulse"
    SCANNER = "scanner"


@dataclass(frozen=True, slots=True)
class Effect:
    pattern: Pattern
    colour: RGB


def render(effect: Effect, pixel_count: int, elapsed: float) -> Frame:
    """Sample an effect at the given elapsed time in seconds."""
    if effect.pattern is Pattern.SCANNER:
        return scanner_frame(effect.colour, pixel_count, elapsed, SCANNER_STEP_SECONDS)

    colour = effect.colour
    if effect.pattern is Pattern.PULSE:
        brightness = 0.2 + 0.8 * (1 + cos(tau * elapsed)) / 2
        colour = (
            round(colour[0] * brightness),
            round(colour[1] * brightness),
            round(colour[2] * brightness),
        )
    return (colour,) * pixel_count


def scanner_frame(colour: RGB, pixel_count: int, elapsed: float, step_seconds: float) -> Frame:
    """Render one lit pixel sweeping back and forth, starting at index zero.

    Reject negative pixel counts, negative or non-finite elapsed times, and
    non-positive or non-finite step lengths with ValueError. Zero pixels
    produces an empty frame. One pixel stays lit. The scanner moves one pixel
    per step and visits each end only once per cycle.
    """
    if pixel_count < 0:
        raise ValueError("pixel_count must be non-negative")
    if not isfinite(elapsed) or elapsed < 0:
        raise ValueError("elapsed must be finite and non-negative")
    if not isfinite(step_seconds) or step_seconds <= 0:
        raise ValueError("step_seconds must be finite and positive")
    if pixel_count == 0:
        return ()
    if pixel_count == 1:
        return (colour,)

    # Count complete steps without overflowing a floating-point division.
    elapsed_num, elapsed_den = elapsed.as_integer_ratio()
    step_num, step_den = step_seconds.as_integer_ratio()
    steps = (elapsed_num * step_den) // (elapsed_den * step_num)
    end = pixel_count - 1
    offset = steps % (2 * end)
    index = min(offset, 2 * end - offset)
    off = (0, 0, 0)
    return (off,) * index + (colour,) + (off,) * (end - index)
