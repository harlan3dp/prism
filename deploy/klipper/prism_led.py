"""Klipper loader for Prism. Install this file as klippy/extras/prism_led.py."""

import sys
from pathlib import Path

from . import neopixel


def load_config(config):
    # A managed snapshot supplies its own source without replacing Klipper's Python environment.
    source = Path(__file__).resolve().parents[2] / "src"
    bundled = (source / "prism/klipper_native.py").is_file()
    if bundled:
        sys.path.insert(0, str(source))
    try:
        from prism.klipper_native import load_extension
    except ImportError as error:
        raise config.error("Install Prism into Klipper's Python 3.11+ environment") from error
    finally:
        if bundled:
            sys.path.remove(str(source))
    driver_type = None
    if hasattr(neopixel, "BACKGROUND_PRIORITY_CLOCK"):
        driver_type = getattr(neopixel, "PrinterNeoPixel", None)
    return load_extension(config, driver_type)
