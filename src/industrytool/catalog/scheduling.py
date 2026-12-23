"""A planned project run every cycle on your slots: does it fit, and what ISK it ties up.

The project is treated as one cycle's batch (normally a week's), released
every cycle. engine.schedule places its jobs over a few cycles to see the
settled state.

Capital: each batch's cash (purchases, order depth and job fees) is out from
its release until its last item is sold: the batch's finish plus the longest
days to sell among its items. The peak is the most batches out at once times
one batch's cash. Items without market history count no days to sell, so the
peak can be low for them; they are listed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from industrytool.catalog.planning import PlannedProject
from industrytool.catalog.settings import SlotSettings
from industrytool.engine.plan_schedule import plan_jobs
from industrytool.engine.schedule import SlotKind, SteadyState, peak_overlap, steady_state

DAY = Decimal(86400)


@dataclass(frozen=True)
class PlanSchedule:
    steady: SteadyState
    slots: Mapping[SlotKind, int]
    cash_per_batch: Decimal
    sell_seconds: Decimal  # the longest days to sell among the items, in seconds
    no_history: tuple[int, ...]  # items with no days to sell (history not fetched)
    peak_batches: int

    @property
    def peak_capital(self) -> Decimal:
        return self.cash_per_batch * self.peak_batches

    @property
    def work_days(self) -> dict[SlotKind, Decimal]:
        """Slot-days of work per kind in one batch."""
        return {k: seconds / DAY for k, seconds in self.steady.work.items()}


def schedule_plan(
    planned: PlannedProject, slots: SlotSettings, sell_days: Mapping[int, Decimal | None]
) -> PlanSchedule:
    counts = {
        SlotKind.MANUFACTURING: slots.manufacturing,
        SlotKind.REACTION: slots.reaction,
        SlotKind.SCIENCE: slots.science,
    }
    cycle = slots.cycle_days * DAY
    steady = steady_state(plan_jobs(planned.plan), counts, cycle)
    known = [d for d in sell_days.values() if d is not None]
    sell_seconds = max(known, default=Decimal(0)) * DAY
    out = [
        (cycle * n, cycle * n + seconds + sell_seconds)
        for n, seconds in enumerate(steady.batch_seconds)
    ]
    return PlanSchedule(
        steady=steady,
        slots=counts,
        cash_per_batch=planned.cash_cost,
        sell_seconds=sell_seconds,
        no_history=tuple(t for t, d in sell_days.items() if d is None),
        peak_batches=peak_overlap(out),
    )
