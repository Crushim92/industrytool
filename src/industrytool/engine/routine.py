"""The weekly routine: which jobs to start on each day of a cycle, once running.

A plan built every cycle overlaps itself: this week's reactions start while
last week's components build and the week before's items finish. The
scheduler (engine.schedule.steady_state) simulates several cycles from empty;
the routine is the jobs that start in one cycle once that has settled, grouped
by day and by what they make.

Pure: plan and slots in, days out.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from industrytool.engine.plan import ProductionPlan
from industrytool.engine.plan_schedule import plan_jobs
from industrytool.engine.schedule import SlotKind, SteadyState, steady_state

DAY = Decimal(86400)
MAX_BATCHES = 10  # batches simulated at most, for very long chains


@dataclass(frozen=True)
class RoutineLine:
    kind: SlotKind
    label: str  # what the jobs make (science: "Copy for X (n runs)", "Invent X")
    jobs: int
    runs_per_job: tuple[int, ...]  # manufacturing and reactions; () for science
    longest: Decimal  # seconds, the longest of these jobs


@dataclass(frozen=True)
class RoutineDay:
    day: int  # 1 = the first day of the cycle
    lines: tuple[RoutineLine, ...]

    def jobs(self, kind: SlotKind) -> int:
        return sum(line.jobs for line in self.lines if line.kind == kind)


@dataclass(frozen=True)
class Routine:
    days: tuple[RoutineDay, ...]  # only days with something to start
    cycle_days: int
    batch_days: Decimal  # one batch, first job to last, once settled
    settled: bool  # the simulation reached a repeating week

    def jobs(self, kind: SlotKind) -> int:
        return sum(day.jobs(kind) for day in self.days)


_ORDER = {SlotKind.REACTION: 0, SlotKind.SCIENCE: 1, SlotKind.MANUFACTURING: 2}


def routine(
    plan: ProductionPlan,
    slots: Mapping[SlotKind, int],
    cycle: Decimal,
    logins: Mapping[SlotKind, Decimal] | None = None,
) -> Routine:
    """The jobs started in one settled cycle of building ``plan`` every ``cycle`` seconds."""
    science_job = (logins or {}).get(SlotKind.SCIENCE)
    batch = plan_jobs(plan, science_job)
    steady = steady_state(batch, slots, cycle, logins=logins)
    # A batch longer than two cycles overlaps more than the default run shows: simulate
    # enough cycles that the measured one has every stage of every batch in it.
    wanted = min(MAX_BATCHES, max(4, math.ceil(steady.lead / cycle) + 2))
    if wanted > steady.batches:
        steady = steady_state(batch, slots, cycle, batches=wanted, logins=logins)
    return _week(plan, steady, cycle)


def _week(plan: ProductionPlan, steady: SteadyState, cycle: Decimal) -> Routine:
    runs: dict[tuple[str, int], tuple[int, ...]] = {
        (step.activity, step.item.type_id): step.runs_per_job for step in plan.steps
    }
    start = cycle * (steady.batches - 2)
    end = start + cycle
    grouped: dict[tuple[int, SlotKind, str], list[tuple[int | None, Decimal]]] = defaultdict(list)
    for placed in steady.schedule.placed:
        job = placed.job
        if job.kind is None or not start <= placed.start < end:
            continue
        day = int((placed.start - start) // DAY) + 1
        # Keys are "batch:activity:type:n" (see plan_jobs and steady_state).
        _, activity, type_id, n = job.key.split(":")
        per_job = runs.get((activity, int(type_id)))
        job_runs = per_job[int(n)] if per_job is not None and int(n) < len(per_job) else None
        grouped[(day, job.kind, job.label)].append((job_runs, job.seconds))

    by_day: dict[int, list[RoutineLine]] = defaultdict(list)
    for (day, kind, label), jobs in grouped.items():
        each = tuple(sorted((r for r, _ in jobs if r is not None), reverse=True))
        longest = max(seconds for _, seconds in jobs)
        by_day[day].append(RoutineLine(kind, label, len(jobs), each, longest))
    days = tuple(
        RoutineDay(day, tuple(sorted(lines, key=lambda line: (_ORDER[line.kind], line.label))))
        for day, lines in sorted(by_day.items())
    )
    return Routine(
        days=days,
        cycle_days=int(cycle // DAY),
        batch_days=steady.lead / DAY,
        settled=steady.keeps_up,
    )
