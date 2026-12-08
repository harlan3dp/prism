"""Validated per-layout state and zone effects for Prism."""

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from prism.effects import Effect, Pattern
from prism.layout import Zone
from prism.state import State
from prism.theme import job_zone_effect, zone_effect

EffectMap = Mapping[tuple[State, str], Effect]


def resolve_effect(
    state: State, zone: Zone, effects: EffectMap | None = None, *, animate: bool = True
) -> Effect:
    override = effects.get((state, zone.name)) if effects is not None else None
    if override is None:
        return job_zone_effect(state, zone) if animate else zone_effect(state, zone.name)
    if animate:
        return override
    return Effect(Pattern.SOLID, override.colour, brightness=override.brightness)


def encode_effect(effect: Effect) -> dict:
    return {
        "colour": "#{:02X}{:02X}{:02X}".format(*effect.colour),
        "pattern": effect.pattern.value,
        "speed": effect.speed,
        "brightness": effect.brightness,
    }


def decode_effect(value: object) -> Effect:
    if not isinstance(value, dict) or set(value) != {"colour", "pattern", "speed", "brightness"}:
        raise ValueError("Provide a colour, pattern, speed and brightness.")
    colour, speed, brightness = value["colour"], value["speed"], value["brightness"]
    if not isinstance(colour, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", colour):
        raise ValueError("Colour must be a six-digit hex colour.")
    if type(speed) not in (int, float) or not 0.05 <= speed <= 2:
        raise ValueError("Speed must be between 0.05 and 2.")
    if type(brightness) not in (int, float) or not 0 <= brightness <= 1:
        raise ValueError("Brightness must be between 0 and 100 percent.")
    return Effect(
        Pattern(value["pattern"]),
        (int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16)),
        float(speed),
        float(brightness),
    )


def read_profiles(path: Path) -> dict[str, dict[tuple[State, str], Effect]]:
    with path.open(encoding="utf-8") as source:
        contents = json.load(source)
    if not isinstance(contents, dict):
        raise ValueError("Expected a Prism effects file.")
    profiles = {}
    for layout, states in contents.items():
        if not isinstance(states, dict):
            raise ValueError("Expected states indexed by layout.")
        decoded = {}
        for state, zones in states.items():
            if not isinstance(zones, dict):
                raise ValueError("Expected lighting effects indexed by zone.")
            for zone, effect in zones.items():
                decoded[State(state), zone] = decode_effect(effect)
        profiles[layout] = decoded
    return profiles


class Profiles:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.lock = Lock()
        self.data = read_profiles(path) if path is not None and path.exists() else {}

    def get(self, layout: str) -> dict[tuple[State, str], Effect]:
        with self.lock:
            return self.data.get(layout, {}).copy()

    def change(self, layout: str, state: State, zone: str, effect: Effect | None) -> None:
        with self.lock:
            changed = {key: value.copy() for key, value in self.data.items()}
            profile = changed.setdefault(layout, {})
            if effect is None:
                profile.pop((state, zone), None)
            else:
                profile[state, zone] = effect
            if self.path is not None:
                self._save(changed)
            self.data = changed

    def _save(self, profiles: dict) -> None:
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        encoded: dict = {}
        for layout, profile in profiles.items():
            for (state, zone), effect in profile.items():
                encoded.setdefault(layout, {}).setdefault(state.value, {})[zone] = encode_effect(
                    effect
                )
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self.path.parent, prefix=".effects-", delete=False
        ) as output:
            temp = Path(output.name)
            try:
                json.dump(encoded, output, indent=2, sort_keys=True)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
                temp.replace(self.path)
            finally:
                temp.unlink(missing_ok=True)
