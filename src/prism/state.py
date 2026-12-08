"""Turn normalized printer telemetry into conditions and lighting states."""

from dataclasses import dataclass
from enum import StrEnum


class Lifecycle(StrEnum):
    DISCONNECTED = "disconnected"
    STARTUP = "startup"
    READY = "ready"
    ERROR = "error"
    SHUTDOWN = "shutdown"


class Job(StrEnum):
    STANDBY = "standby"
    PRINTING = "printing"
    PAUSED = "paused"
    COMPLETE = "complete"
    CANCELLED = "cancelled"
    ERROR = "error"


class Activity(StrEnum):
    HOMING = "homing"
    GANTRY_LEVELLING = "gantry-levelling"
    BED_MESHING = "bed-meshing"
    Z_CALIBRATION = "z-calibration"
    FILAMENT_CHANGE = "filament-change"


class State(StrEnum):
    DISCONNECTED = "disconnected"
    STARTUP = "startup"
    UNKNOWN = "unknown"
    IDLE = "idle"
    HEATING = "heating"
    HOMING = "homing"
    GANTRY_LEVELLING = "gantry-levelling"
    BED_MESHING = "bed-meshing"
    Z_CALIBRATION = "z-calibration"
    PRINTING = "printing"
    PAUSED = "paused"
    FILAMENT_CHANGE = "filament-change"
    COOLING = "cooling"
    COMPLETE = "complete"
    CANCELLED = "cancelled"
    ERROR = "error"
    SHUTDOWN = "shutdown"


@dataclass(frozen=True, slots=True)
class PrinterSnapshot:
    lifecycle: Lifecycle
    job: Job | None = Job.STANDBY
    activity: Activity | None = None
    heating: bool = False
    cooling: bool = False
    progress: float | None = None
    print_start_sequence: int | None = None


PRIORITY = (
    State.SHUTDOWN,
    State.DISCONNECTED,
    State.ERROR,
    State.STARTUP,
    State.FILAMENT_CHANGE,
    State.PAUSED,
    State.Z_CALIBRATION,
    State.BED_MESHING,
    State.GANTRY_LEVELLING,
    State.HOMING,
    State.PRINTING,
    State.CANCELLED,
    State.COMPLETE,
    State.HEATING,
    State.COOLING,
    State.UNKNOWN,
    State.IDLE,
)


def active_conditions(snapshot: PrinterSnapshot) -> frozenset[State]:
    """Keep concurrent ready-state conditions and suppress stale data while unavailable."""
    if snapshot.lifecycle is not Lifecycle.READY:
        return frozenset({State(snapshot.lifecycle.value)})

    conditions = set()
    if snapshot.job is None:
        conditions.add(State.UNKNOWN)
    elif snapshot.job is not Job.STANDBY:
        conditions.add(State(snapshot.job.value))
    if snapshot.activity is not None:
        conditions.add(State(snapshot.activity.value))
    if snapshot.heating:
        conditions.add(State.HEATING)
    if snapshot.cooling:
        conditions.add(State.COOLING)
    return frozenset(conditions or {State.IDLE})


def primary_state(conditions: frozenset[State]) -> State:
    """Pick a single default theme state from a set of concurrent conditions."""
    return next((state for state in PRIORITY if state in conditions), State.IDLE)
