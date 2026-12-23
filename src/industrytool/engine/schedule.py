"""Place discrete jobs on a limited number of job slots, in dependency order.

A job takes one slot of its kind from start to end. It can start once every
job it depends on has finished and its batch has been released. Whenever a
slot is free, the ready job with the longest chain still ahead of it goes
first ("longest chain first"), so the slow paths of a build start early;
earlier batches always go before later ones.

``steady_state`` repeats one batch (a week's plan) every cycle and reports
how the operation settles: slot use per kind, how long each batch takes from
release to its last job, and whether the slots keep up.

Times are seconds from the first release. Pure: no I/O, no game data.
"""

from __future__ import annotations

import heapq
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from enum import StrEnum


class SlotKind(StrEnum):
    MANUFACTURING = "manufacturing"
    REACTION = "reaction"
    SCIENCE = "science"  # copying, invention and research share these slots


@dataclass(frozen=True)
class Job:
    key: str  # unique within one schedule
    kind: SlotKind
    seconds: Decimal
    after: tuple[str, ...] = ()  # keys of jobs that must finish first
    release: Decimal = Decimal(0)  # earliest start
    batch: int = 0
    label: str = ""


@dataclass(frozen=True)
class Placed:
    job: Job
    slot: int  # 0-based, within the job's kind
    start: Decimal
    end: Decimal


@dataclass(frozen=True)
class Schedule:
    placed: tuple[Placed, ...]
    unscheduled: tuple[Job, ...]  # no slot of their kind, or waiting on those


def schedule(jobs: Sequence[Job], slots: Mapping[SlotKind, int]) -> Schedule:
    """Place ``jobs`` on ``slots`` (count per kind). Deterministic."""
    by_key = {j.key: j for j in jobs}
    if len(by_key) != len(jobs):
        raise ValueError("job keys must be unique")
    for job in jobs:
        missing = [k for k in job.after if k not in by_key]
        if missing:
            raise ValueError(f"{job.key} depends on unknown jobs {missing}")
    dependents: dict[str, list[str]] = defaultdict(list)
    for job in jobs:
        for k in job.after:
            dependents[k].append(job.key)
    tails = _tails(jobs, dependents)
    waiting_on = {j.key: len(j.after) for j in jobs}
    done_at: dict[str, Decimal] = {}

    free: dict[SlotKind, list[tuple[Decimal, int]]] = {
        kind: [(Decimal(0), n) for n in range(count)] for kind, count in slots.items()
    }
    for free_slots in free.values():
        heapq.heapify(free_slots)

    # Ready jobs per kind: (batch, -tail, key) orders earlier batches, then longer chains.
    ready: dict[SlotKind, list[tuple[int, Decimal, str]]] = defaultdict(list)
    ready_at: dict[str, Decimal] = {}  # when its last dependency finished

    def make_ready(key: str, at: Decimal) -> None:
        job = by_key[key]
        ready_at[key] = max(at, job.release)
        heapq.heappush(ready[job.kind], (job.batch, -tails[key], key))

    for job in jobs:
        if not job.after:
            make_ready(job.key, Decimal(0))

    placed: list[Placed] = []
    finishing: list[tuple[Decimal, str]] = []  # (end, key) of placed jobs not yet counted
    now = Decimal(0)
    while True:
        # Count every job finished by now, which may make others ready.
        while finishing and finishing[0][0] <= now:
            end, key = heapq.heappop(finishing)
            done_at[key] = end
            for d in dependents[key]:
                waiting_on[d] -= 1
                if not waiting_on[d]:
                    make_ready(d, max(done_at[k] for k in by_key[d].after))
        # Fill free slots with ready jobs that may start by now.
        for kind, queue in ready.items():
            heap = free.get(kind)
            if not heap:
                continue
            held: list[tuple[int, Decimal, str]] = []
            while queue and heap[0][0] <= now:
                entry = heapq.heappop(queue)
                key = entry[2]
                if ready_at[key] > now:  # released later
                    held.append(entry)
                    continue
                _, slot = heapq.heappop(heap)
                job = by_key[key]
                end = now + job.seconds
                placed.append(Placed(job, slot, now, end))
                heapq.heappush(heap, (end, slot))
                heapq.heappush(finishing, (end, key))
            for entry in held:
                heapq.heappush(queue, entry)
        # Move to the next moment anything can change.
        moments = [finishing[0][0]] if finishing else []
        for kind, queue in ready.items():
            if queue and free.get(kind):
                soonest = min(ready_at[e[2]] for e in queue)
                moments.append(max(soonest, free[kind][0][0]))
        later = [m for m in moments if m > now]
        if not later:
            break
        now = min(later)

    started = {p.job.key for p in placed}
    unscheduled = tuple(j for j in jobs if j.key not in started)
    placed.sort(key=lambda p: (p.start, p.job.kind, p.slot))
    return Schedule(tuple(placed), unscheduled)


def _tails(jobs: Sequence[Job], dependents: Mapping[str, list[str]]) -> dict[str, Decimal]:
    """Each job's seconds plus the longest chain of jobs that wait on it."""
    seconds = {j.key: j.seconds for j in jobs}
    tails: dict[str, Decimal] = {}
    for key in reversed(_topological(jobs, dependents)):
        after = [tails[d] for d in dependents.get(key, ())]
        tails[key] = seconds[key] + max(after, default=Decimal(0))
    return tails


def _topological(jobs: Sequence[Job], dependents: Mapping[str, list[str]]) -> list[str]:
    waiting = {j.key: len(j.after) for j in jobs}
    order = [k for k, n in waiting.items() if not n]
    for key in order:  # the list grows while it is walked
        for d in dependents.get(key, ()):
            waiting[d] -= 1
            if not waiting[d]:
                order.append(d)
    if len(order) != len(jobs):
        raise ValueError("job dependencies form a cycle")
    return order


# -- steady state ---------------------------------------------------------------------


@dataclass(frozen=True)
class SteadyState:
    cycle: Decimal  # seconds between batches
    batches: int
    schedule: Schedule
    # Per kind: the batch's job seconds / (slots x cycle). Above 1, the slots can't keep up.
    load: Mapping[SlotKind, Decimal]
    # Per kind: share of slot time busy during the last full cycle measured.
    busy: Mapping[SlotKind, Decimal]
    batch_seconds: tuple[Decimal, ...]  # release to last job's end, per batch

    @property
    def keeps_up(self) -> bool:
        """Every kind's load fits, and batches stop getting slower."""
        if self.schedule.unscheduled or any(v > 1 for v in self.load.values()):
            return False
        last, before = self.batch_seconds[-1], self.batch_seconds[-2]
        return last <= before * Decimal("1.02") + 3600

    @property
    def lead(self) -> Decimal:
        """Release to finish of the last batch: the settled time one batch takes."""
        return self.batch_seconds[-1]


def steady_state(
    batch: Sequence[Job], slots: Mapping[SlotKind, int], cycle: Decimal, batches: int = 4
) -> SteadyState:
    """Release ``batch`` every ``cycle`` seconds, ``batches`` times, and schedule it all.

    Slot use is measured over the second-to-last cycle: by then earlier
    batches overlap it as they would in a running operation, and the last
    batch has started too.
    """
    if batches < 2:
        raise ValueError("need at least two batches to see a steady state")
    jobs = [
        replace(
            job,
            key=f"{n}:{job.key}",
            after=tuple(f"{n}:{k}" for k in job.after),
            release=cycle * n + job.release,
            batch=n,
        )
        for n in range(batches)
        for job in batch
    ]
    result = schedule(jobs, slots)

    work: dict[SlotKind, Decimal] = defaultdict(Decimal)
    for job in batch:
        work[job.kind] += job.seconds
    load = {
        kind: (seconds / (slots.get(kind, 0) * cycle) if slots.get(kind) else Decimal("Infinity"))
        for kind, seconds in work.items()
    }

    start, end = cycle * (batches - 2), cycle * (batches - 1)
    busy_seconds: dict[SlotKind, Decimal] = defaultdict(Decimal)
    for p in result.placed:
        overlap = min(p.end, end) - max(p.start, start)
        if overlap > 0:
            busy_seconds[p.job.kind] += overlap
    busy = {kind: busy_seconds[kind] / (count * cycle) for kind, count in slots.items() if count}

    finish: dict[int, Decimal] = {}
    for p in result.placed:
        finish[p.job.batch] = max(finish.get(p.job.batch, Decimal(0)), p.end)
    # A batch with nothing placed (no slots for it) counts as taking no time;
    # keeps_up is false for it anyway, through ``unscheduled``.
    batch_seconds = tuple(finish.get(n, cycle * n) - cycle * n for n in range(batches))
    return SteadyState(cycle, batches, result, load, busy, batch_seconds)


def peak_overlap(intervals: Sequence[tuple[Decimal, Decimal]]) -> int:
    """Most intervals (start, end) open at the same moment. End is exclusive."""
    events = sorted([(s, 1) for s, _ in intervals] + [(e, -1) for _, e in intervals])
    peak = current = 0
    for _, step in events:  # at equal times, -1 sorts first: an end frees before a start
        current += step
        peak = max(peak, current)
    return peak
