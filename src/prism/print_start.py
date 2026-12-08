"""Gate LED writes on a fresh completion signal from PRINT_START."""

from dataclasses import dataclass

from prism.moonraker import PRINT_START_OBJECT, read_print_start_sequence
from prism.state import Job, Lifecycle, PrinterSnapshot

ACTIVE_JOBS = (Job.PRINTING, Job.PAUSED)


@dataclass(slots=True)
class PrintStartHandoff:
    baseline: int | None = None
    released: int | None = None

    def observe(self, snapshot: PrinterSnapshot) -> bool:
        sequence = snapshot.print_start_sequence
        if snapshot.lifecycle is not Lifecycle.READY or sequence is None or snapshot.job is None:
            self.baseline = self.released = None
            return False
        if snapshot.job not in ACTIVE_JOBS:
            self.baseline = sequence
            self.released = None
            return True
        if self.baseline is None or sequence < self.baseline:
            self.baseline = sequence
            self.released = None
        if sequence > self.baseline:
            self.released = sequence
        return self.released == sequence

    def status_fields(self) -> dict[str, list[str]]:
        return {"print_stats": ["state"], PRINT_START_OBJECT: ["sequence"]}

    def permits(self, status: dict) -> bool:
        sequence = read_print_start_sequence(status)
        job = status.get("print_stats", {}).get("state")
        return sequence is not None and (
            job in (Job.STANDBY, Job.COMPLETE, Job.CANCELLED, Job.ERROR)
            or (job in ACTIVE_JOBS and sequence == self.released)
        )
