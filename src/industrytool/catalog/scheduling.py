"""A planned project run every cycle on your slots: does it fit, and what ISK it ties up.

The project is treated as one cycle's batch (normally a week's), released
every cycle. engine.schedule places its jobs over a few cycles to see the
settled state.

Capital: each batch's cash (purchases, order depth, job fees and hauling in) is out from
its release until its last item is sold: the batch's finish plus the longest
days to sell among its items. The peak is the most batches out at once times
one batch's cash: a batch out for N cycles overlaps N, as one starts every
cycle. Items without market history count no days to sell, so the peak can be
low for them; they are listed.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from industrytool.catalog.catalog import Prices
from industrytool.catalog.planning import PlannedProject
from industrytool.catalog.settings import SlotSettings
from industrytool.engine.plan_schedule import job_count, plan_jobs
from industrytool.engine.routine import Routine, routine
from industrytool.engine.schedule import SlotKind, SteadyState, peak_overlap, steady_state
from industrytool.market.history import days_to_sell

DAY = Decimal(86400)
# Most slot jobs one batch may have. A real week on ~90 slots is a few thousand at
# most; past this the page would take seconds to simulate (4 batches are placed).
MAX_JOBS = 10_000


class TooManyJobs(ValueError):
    """The plan has more jobs than MAX_JOBS, so it isn't scheduled."""

    def __init__(self, jobs: int) -> None:
        super().__init__(
            f"{jobs:,} jobs per batch is more than the {MAX_JOBS:,} that can be scheduled"
        )
        self.jobs = jobs
        self.limit = MAX_JOBS


@dataclass(frozen=True)
class PlanSchedule:
    steady: SteadyState
    slots: Mapping[SlotKind, int]
    cash_per_batch: Decimal
    sell_seconds: Decimal  # the longest days to sell among the items, in seconds
    no_history: tuple[int, ...]  # items with no days to sell (history not fetched)
    peak_batches: int  # most batches out at once (the slowest item's selling counted)
    # Batches out at once with each item's share of the cash out for its own selling
    # time, not the slowest item's: one slow seller doesn't hold every item's ISK.
    capital_batches: Decimal | None = None

    @property
    def peak_capital(self) -> Decimal:
        batches = self.capital_batches if self.capital_batches is not None else self.peak_batches
        return self.cash_per_batch * batches

    @property
    def work_days(self) -> dict[SlotKind, Decimal]:
        """Slot-days of work per kind in one batch."""
        return {k: seconds / DAY for k, seconds in self.steady.work.items()}


def sell_days(
    planned: PlannedProject, prices: Prices | None, share: Decimal
) -> dict[int, Decimal | None]:
    """Days to sell each planned item at ``share`` of its daily sales (None: no history)."""
    per_day = prices.units_per_day if prices else {}
    return {
        s.item.type_id: days_to_sell(s.units, per_day.get(s.item.type_id), share)
        for s in planned.sales
    }


def schedule_plan(
    planned: PlannedProject, slots: SlotSettings, sell_days: Mapping[int, Decimal | None]
) -> PlanSchedule:
    counts = {
        SlotKind.MANUFACTURING: slots.manufacturing,
        SlotKind.REACTION: slots.reaction,
        SlotKind.SCIENCE: slots.science,
    }
    logins = slots.logins()
    science_job = logins.get(SlotKind.SCIENCE)
    jobs = job_count(planned.plan, science_job)
    if jobs > MAX_JOBS:
        raise TooManyJobs(jobs)  # checked before any job is made
    cycle = slots.cycle_days * DAY
    steady = steady_state(plan_jobs(planned.plan, science_job), counts, cycle, logins=logins)
    known = [d for d in sell_days.values() if d is not None]
    sell_seconds = max(known, default=Decimal(0)) * DAY
    out = [
        (cycle * n, cycle * n + seconds + sell_seconds)
        for n, seconds in enumerate(steady.batch_seconds)
    ]
    return PlanSchedule(
        steady=steady,
        slots=counts,
        cash_per_batch=planned.cash_cost + planned.shipping_in,  # paid before anything sells
        sell_seconds=sell_seconds,
        no_history=tuple(t for t, d in sell_days.items() if d is None),
        peak_batches=max(peak_overlap(out), batches_out(steady.lead + sell_seconds, cycle)),
        capital_batches=_capital_batches(planned, sell_days, steady.lead, cycle),
    )


def _capital_batches(
    planned: PlannedProject, sell_days: Mapping[int, Decimal | None], lead: Decimal, cycle: Decimal
) -> Decimal | None:
    """Batches out at once, each item's share of the cash counted for the lead time
    plus its own days to sell. The share is by sales value, as the plan doesn't
    split its purchases by item. None without sales to weigh by.
    """
    value = {s.item.type_id: s.revenue or Decimal(0) for s in planned.sales}
    total = sum(value.values(), Decimal(0))
    if total <= 0:
        return None
    return sum(
        (
            v / total * batches_out(lead + (sell_days.get(t) or Decimal(0)) * DAY, cycle)
            for t, v in value.items()
        ),
        Decimal(0),
    )


def batches_out(seconds: Decimal, cycle: Decimal) -> int:
    """Batches out at once in a running operation: one starts every ``cycle``, each out ``seconds``.

    Only a few batches are simulated, so a batch out for many cycles overlaps
    more batches than the simulation shows.
    """
    return math.ceil(seconds / cycle) if seconds > 0 else 0


def plan_routine(planned: PlannedProject, slots: SlotSettings) -> Routine:
    """The jobs to start on each day of a settled cycle (see engine.routine)."""
    counts = {
        SlotKind.MANUFACTURING: slots.manufacturing,
        SlotKind.REACTION: slots.reaction,
        SlotKind.SCIENCE: slots.science,
    }
    logins = slots.logins()
    jobs = job_count(planned.plan, logins.get(SlotKind.SCIENCE))
    if jobs > MAX_JOBS:
        raise TooManyJobs(jobs)
    return routine(planned.plan, counts, slots.cycle_days * DAY, logins)
