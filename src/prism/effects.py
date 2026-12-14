"""Pure pixel rendering shared by the simulator and future lighting outputs."""

from dataclasses import dataclass
from enum import StrEnum
from math import cos, inf, isfinite, nextafter, tau

RGB = tuple[int, int, int]
Frame = tuple[RGB, ...]
MIN_ANIMATION_SPEED = 0.25
MAX_ANIMATION_SPEED = 2
SCANNER_STEP_SECONDS = 0.25
PROGRESS_LEVELS_PER_PIXEL = 20


def progress_levels(progress: float, pixel_count: int) -> int:
    """Count completed brightness steps across the bar, with 20 steps per pixel."""
    progress = min(1.0, max(0.0, progress))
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
    speed: float = 1.0
    brightness: float = 1.0

    def __post_init__(self) -> None:
        if not isfinite(self.speed) or self.speed <= 0:
            raise ValueError("Effect speed must be finite and positive")
        if not 0 <= self.brightness <= 1:
            raise ValueError("Effect brightness must be between 0 and 1")

    def is_animated(self, pixel_count: int) -> bool:
        return self.brightness > 0 and (
            self.pattern is Pattern.PULSE or (self.pattern is Pattern.SCANNER and pixel_count > 1)
        )


def render(
    effect: Effect, pixel_count: int, elapsed: float, *, smooth_scanner: bool = False
) -> Frame:
    """Sample an effect at the given elapsed time in seconds."""
    red, green, blue = effect.colour
    brightness = effect.brightness
    if effect.pattern is Pattern.PULSE:
        brightness *= 0.2 + 0.8 * (1 + cos(tau * elapsed * effect.speed)) / 2
    colour = (round(red * brightness), round(green * brightness), round(blue * brightness))
    if effect.pattern is Pattern.SCANNER:
        return scanner_frame(
            colour,
            pixel_count,
            elapsed,
            SCANNER_STEP_SECONDS / effect.speed,
            smooth=smooth_scanner,
        )
    return (colour,) * pixel_count


def scanner_frame(
    colour: RGB, pixel_count: int, elapsed: float, step_seconds: float, *, smooth: bool = False
) -> Frame:
    """Sweep back and forth, optionally blending between neighboring pixels.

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
    divisor = elapsed_den * step_num
    steps, remainder = divmod(elapsed_num * step_den, divisor)
    end = pixel_count - 1
    offset = steps % (2 * end)
    index = min(offset, 2 * end - offset)
    off = (0, 0, 0)
    if smooth and remainder:
        fraction = remainder / divisor
        target = index + (1 if offset < end else -1)
        frame = [off] * pixel_count
        frame[index] = tuple(round(channel * (1 - fraction)) for channel in colour)
        frame[target] = tuple(round(channel * fraction) for channel in colour)
        return tuple(frame)
    return (off,) * index + (colour,) + (off,) * (end - index)
