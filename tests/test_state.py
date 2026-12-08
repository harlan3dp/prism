import pytest

from prism.simulator import SCENES
from prism.state import (
    Activity,
    Job,
    Lifecycle,
    PrinterSnapshot,
    State,
    active_conditions,
    primary_state,
)


@pytest.mark.parametrize("state", list(State))
def test_each_scene_resolves_to_its_named_state(state: State) -> None:
    assert primary_state(active_conditions(SCENES[state.value])) is state


def test_printing_keeps_heating_as_a_concurrent_condition() -> None:
    conditions = active_conditions(PrinterSnapshot(Lifecycle.READY, Job.PRINTING, heating=True))
    assert conditions == {State.PRINTING, State.HEATING}
    assert primary_state(conditions) is State.PRINTING


def test_print_error_overrides_other_ready_conditions() -> None:
    snapshot = PrinterSnapshot(Lifecycle.READY, Job.ERROR, Activity.HOMING, heating=True)
    conditions = active_conditions(snapshot)
    assert conditions == {State.ERROR, State.HOMING, State.HEATING}
    assert primary_state(conditions) is State.ERROR


@pytest.mark.parametrize("lifecycle", [Lifecycle.DISCONNECTED, Lifecycle.SHUTDOWN])
def test_unavailable_printer_suppresses_stale_job(lifecycle: Lifecycle) -> None:
    snapshot = PrinterSnapshot(lifecycle, Job.PRINTING, heating=True)
    assert active_conditions(snapshot) == {State(lifecycle.value)}
