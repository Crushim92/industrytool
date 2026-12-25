"""The weekly routine: which jobs to start on each day of a cycle, once running.

A plan built every cycle overlaps itself: this week's reactions start while
last week's components build and the week before's items finish. The
scheduler (engine.schedule.steady_state) simulates several cycles from empty;
the routine is the jobs that start in one cycle once that has settled, grouped
by day and by what they make. When a cycle isn't a whole number of login intervals
(3.5 days with weekly logins), the cycles differ: it covers as many as repeat.

Pure: plan and slots in, days out.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction

from industrytool.engine.plan import ProductionPlan
from industrytool.engine.plan_schedule import plan_jobs, science_runs
from industrytool.engine.schedule import SlotKind, SteadyState, steady_state

DAY = Decimal(86400)
MAX_BATCHES = 10  # batches simulated at most, for very long chains
# Cycles shown at most until the logins repeat; past this, one cycle is shown alone.
MAX_CYCLES = 4


@dataclass(frozen=True)
class RoutineLine:
    kind: SlotKind
    label: str  # what the jobs make (science: "Copy for X (n runs)", "Invent X")
    jobs: int
    runs_per_job: tuple[int, ...]  # manufacturing and reactions; () for science
    longest: Decimal  # seconds, the longest of these jobs
    # Which cycle's batch the jobs belong to: 0 the batch released this cycle, 1 the
    # one before. A batch longer than a cycle finishes in the cycles after its own.
    age: int = 0


@dataclass(frozen=True)
class RoutineJob:
    """One job started in the cycle, kept apart so it can be given to a character."""

    key: str  # "activity:type id:n", as plan_jobs names it (without the batch)
    kind: SlotKind
    activity: str  # "manufacturing", "reaction", "copy" or "invent"
    type_id: int  # the item made; for copy and invent, the item the invented copies make
    label: str
    runs: int | None  # None if the plan doesn't say
    start: Decimal  # seconds from the start of the cycle
    seconds: Decimal
    age: int = 0  # cycles since its batch was released (see RoutineLine)


@dataclass(frozen=True)
class RoutineDay:
    day: int  # 1 = the first day of the cycle
    lines: tuple[RoutineLine, ...]
    started: tuple[RoutineJob, ...] = ()  # the same jobs one by one, in start order

    def jobs(self, kind: SlotKind) -> int:
        return sum(line.jobs for line in self.lines if line.kind == kind)


@dataclass(frozen=True)
class Routine:
    days: tuple[RoutineDay, ...]  # only days with something to start
    cycle_days: Decimal  # days covered: one cycle, or the few that repeat together
    batch_days: Decimal  # one batch, first job to last, once settled
    settled: bool  # the simulation reached a repeating week
    repeats: bool = True  # False: cycles differ for too long to show; this is one of them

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
    kinds = {job.kind for job in batch if job.kind is not None}
    cycles = _cycles_until_repeat(cycle, [v for k, v in (logins or {}).items() if k in kinds])
    if 1 < cycles <= MAX_CYCLES:
        # From a common start of cycles and logins, after every stage has got going.
        before = max(1, math.ceil(steady.lead / (cycle * cycles))) * cycles
        steady = steady_state(batch, slots, cycle, batches=before + cycles + 1, logins=logins)
        return _week(plan, steady, cycle, science_job, cycles)
    # A batch longer than two cycles overlaps more than the default run shows: simulate
    # enough cycles that the measured one has every stage of every batch in it.
    wanted = min(MAX_BATCHES, max(4, math.ceil(steady.lead / cycle) + 2))
    if wanted > steady.batches:
        steady = steady_state(batch, slots, cycle, batches=wanted, logins=logins)
    return replace(_week(plan, steady, cycle, science_job), repeats=cycles == 1)


def _cycles_until_repeat(cycle: Decimal, logins: Iterable[Decimal]) -> int:
    """Fewest cycles that are a whole number of every login interval (0: no interval)."""
    # n cycles are a whole number of intervals when n is a multiple of the numerator of
    # interval / cycle in lowest terms.
    ratios = [Fraction(every) / Fraction(cycle) for every in logins if every]
    return math.lcm(1, *(ratio.numerator for ratio in ratios))


def _runs(
    plan: ProductionPlan, science_job: Decimal | None
) -> dict[tuple[str, int], tuple[int, ...]]:
    """Runs of each job, by (activity, type id), in plan_jobs's order."""
    runs: dict[tuple[str, int], tuple[int, ...]] = {
        (step.activity, step.item.type_id): step.runs_per_job for step in plan.steps
    }
    for inv in plan.inventions:
        copies, attempts = science_runs(inv, science_job)
        runs["copy", inv.item.type_id] = tuple(copies)
        runs["invent", inv.item.type_id] = tuple(attempts)
    return runs


def _week(
    plan: ProductionPlan,
    steady: SteadyState,
    cycle: Decimal,
    science_job: Decimal | None,
    cycles: int = 1,
) -> Routine:
    """The jobs started in the ``cycles`` cycles before the last batch's."""
    runs = _runs(plan, science_job)
    start = cycle * (steady.batches - 1 - cycles)
    end = start + cycle * cycles
    grouped: dict[tuple[int, SlotKind, str, int], list[tuple[int | None, Decimal]]] = defaultdict(
        list
    )
    started: dict[int, list[RoutineJob]] = defaultdict(list)
    for placed in steady.schedule.placed:
        job = placed.job
        if job.kind is None or not start <= placed.start < end:
            continue
        day = int((placed.start - start) // DAY) + 1
        # Keys are "batch:activity:type:n" (see plan_jobs and steady_state).
        _, activity, type_id, n = job.key.split(":")
        per_job = runs.get((activity, int(type_id)))
        job_runs = per_job[int(n)] if per_job is not None and int(n) < len(per_job) else None
        age = int(placed.start // cycle) - job.batch  # from the batch released that cycle
        grouped[(day, job.kind, job.label, age)].append((job_runs, job.seconds))
        started[day].append(
            RoutineJob(
                key=f"{activity}:{type_id}:{n}",
                kind=job.kind,
                activity=activity,
                type_id=int(type_id),
                label=job.label,
                runs=job_runs,
                start=placed.start - start,
                seconds=job.seconds,
                age=age,
            )
        )

    by_day: dict[int, list[RoutineLine]] = defaultdict(list)
    for (day, kind, label, age), jobs in grouped.items():
        each = tuple(sorted((r for r, _ in jobs if r is not None), reverse=True))
        longest = max(seconds for _, seconds in jobs)
        by_day[day].append(RoutineLine(kind, label, len(jobs), each, longest, age))
    days = tuple(
        RoutineDay(
            day,
            # Older batches first: they finish what earlier cycles started.
            tuple(sorted(lines, key=lambda line: (_ORDER[line.kind], -line.age, line.label))),
            tuple(sorted(started[day], key=lambda j: (j.start, _ORDER[j.kind], j.key))),
        )
        for day, lines in sorted(by_day.items())
    )
    return Routine(
        days=days,
        cycle_days=cycle * cycles / DAY,
        batch_days=steady.lead / DAY,
        settled=steady.keeps_up,
    )
