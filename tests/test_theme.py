from prism.effects import Effect, Pattern
from prism.state import State
from prism.theme import THEME, zone_effect


def test_theme_covers_every_state() -> None:
    assert set(THEME) == set(State)


def test_missing_theme_entry_uses_solid_off(monkeypatch) -> None:
    monkeypatch.delitem(THEME, State.IDLE)

    assert zone_effect(State.IDLE, "chamber") == Effect(Pattern.SOLID, (0, 0, 0))
