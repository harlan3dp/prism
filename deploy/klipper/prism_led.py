"""Klipper loader for Prism. Install this file as klippy/extras/prism_led.py."""

from . import neopixel


def load_config(config):
    try:
        from prism.klipper_native import load_extension
    except ImportError as error:
        raise config.error("Install Prism into Klipper's Python 3.11+ environment") from error
    driver_type = None
    if hasattr(neopixel, "BACKGROUND_PRIORITY_CLOCK"):
        driver_type = getattr(neopixel, "PrinterNeoPixel", None)
    return load_extension(config, driver_type)
