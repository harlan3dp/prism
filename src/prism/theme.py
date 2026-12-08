"""Built-in effects for the simulated toolhead and chamber zones."""

from prism.effects import Effect, Pattern
from prism.state import State

SOLID = Pattern.SOLID
PULSE = Pattern.PULSE

THEME = {
    State.DISCONNECTED: Effect(SOLID, (0, 0, 0)),
    State.STARTUP: Effect(PULSE, (44, 110, 255)),
    State.UNKNOWN: Effect(SOLID, (0, 0, 0)),
    State.IDLE: Effect(SOLID, (60, 48, 36)),
    State.HEATING: Effect(PULSE, (255, 102, 15)),
    State.HOMING: Effect(PULSE, (44, 110, 255)),
    State.GANTRY_LEVELLING: Effect(Pattern.SCANNER, (154, 60, 245)),
    State.BED_MESHING: Effect(PULSE, (130, 60, 245)),
    State.Z_CALIBRATION: Effect(PULSE, (205, 95, 245)),
    State.PRINTING: Effect(SOLID, (255, 255, 255)),
    State.PAUSED: Effect(PULSE, (255, 157, 30)),
    State.FILAMENT_CHANGE: Effect(PULSE, (255, 220, 40)),
    State.COOLING: Effect(SOLID, (45, 114, 213)),
    State.COMPLETE: Effect(PULSE, (48, 225, 99)),
    State.CANCELLED: Effect(SOLID, (85, 12, 12)),
    State.ERROR: Effect(PULSE, (255, 30, 38)),
    State.SHUTDOWN: Effect(SOLID, (0, 0, 0)),
}


def zone_effect(state: State, zone: str) -> Effect:
    """Apply zone overrides before the default effect for the state."""
    if state is State.PRINTING and zone == "logo":
        return Effect(SOLID, (42, 220, 105))
    elif state is State.HEATING and zone == "logo":
        return Effect(SOLID, (204, 89, 0))
    return THEME[state]
