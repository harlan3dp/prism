import json

import pytest

from prism.profiles import decode_effect, read_profiles
from prism.state import State

EFFECT = {"pattern": "pulse", "colour": "#FFFFFF", "brightness": 1}


@pytest.mark.parametrize("speed", [0.25, 2])
def test_configured_speed_accepts_both_bounds(speed):
    assert decode_effect({**EFFECT, "speed": speed}).speed == speed


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"brightness": 1.1}, r"Brightness must be between 0 and 1\."),
        ({"speed": 0.1}, r"Speed must be between 0\.25 and 2\."),
        ({"colour": "#fff"}, "six-digit hex colour"),
        ({"unexpected": True}, "Provide a colour, pattern, speed and brightness"),
    ],
)
def test_decode_effect_reports_invalid_fields(fields, message):
    with pytest.raises(ValueError, match=message):
        decode_effect({**EFFECT, "speed": 1, **fields})


@pytest.mark.parametrize(
    ("contents", "message"),
    [
        ([], "Expected a Prism effects file"),
        ({"test": []}, "Expected states indexed by layout"),
        ({"test": {"idle": []}}, "Expected lighting effects indexed by zone"),
        ({"test": {"idle": {"logo": None}}}, "Provide a colour, pattern, speed and brightness"),
        ({"test": {"idle": {"logo": {**EFFECT, "speed": 0}}}}, "Speed must be between"),
    ],
)
def test_profile_upgrade_still_rejects_invalid_data(tmp_path, contents, message):
    path = tmp_path / "effects.json"
    path.write_text(json.dumps(contents), encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        read_profiles(path)


def test_legacy_saved_speed_loads_at_the_new_minimum(tmp_path):
    path = tmp_path / "effects.json"
    contents = json.dumps({"test": {"idle": {"logo": {**EFFECT, "speed": 0.1}}}})
    path.write_text(contents, encoding="utf-8")

    assert read_profiles(path)["test"][State.IDLE, "logo"].speed == 0.25
    assert path.read_text(encoding="utf-8") == contents
