"""Place discrete jobs on a limited number of job slots, in dependency order.

A job takes one slot of its kind from start to end. It can start once every
job it depends on has finished and its batch has been released. Whenever a
slot is free, the ready job with the longest chain still ahead of it goes
first ("longest chain first"), so the slow paths of a build start early;
earlier batches always go before later ones.

Logins: you start jobs only when you log in, say once a day for manufacturing
and once a week for reactions. With ``logins`` (seconds between logins per
kind; logins at 0 and every multiple), a job starts only at a login of its
kind, so a slot that frees up between logins stays idle until the next.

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
from decimal import ROUND_CEILING, Decimal
from enum import StrEnum


class SlotKind(StrEnum):
    MANUFACTURING = "manufacturing"
    REACTION = "reaction"
    SCIENCE = "science"  # copying, invention and research share these slots


@dataclass(frozen=True)
class Job:
    """One job; with kind None, a milestone: done the moment its jobs are, no slot.

    Milestones keep dependencies linear: a step with many jobs waits on one
    milestone per input instead of on every job of every input.
    """

    key: str  # unique within one schedule
    kind: SlotKind | None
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
    reached: frozenset[str] = frozenset()  # milestones that were reached


def next_login(t: Decimal, every: Decimal | None) -> Decimal:
    """The first login at or after ``t``, with logins at 0 and every ``every`` seconds."""
    if not every:
        return t
    # Decimal's // truncates towards zero, so round the quotient up explicitly.
    return (t / every).to_integral_value(ROUND_CEILING) * every


def held(seconds: Decimal, every: Decimal | None) -> Decimal:
    """How long a job of ``seconds`` keeps its slot: until the next login after it ends."""
    return next_login(seconds, every)


def schedule(
    jobs: Sequence[Job],
    slots: Mapping[SlotKind, int],
    logins: Mapping[SlotKind, Decimal] | None = None,
) -> Schedule:
    """Place ``jobs`` on ``slots`` (count per kind). Deterministic.

    ``logins``: seconds between logins per kind; a kind not in it can start
    jobs at any moment.
    """
    every = dict(logins or {})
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
    for kind_free in free.values():
        heapq.heapify(kind_free)

    # Ready jobs per kind: (batch, -tail, key) orders earlier batches, then longer chains.
    ready: dict[SlotKind, list[tuple[int, Decimal, str]]] = defaultdict(list)
    # Jobs whose inputs are done but whose batch isn't released yet: (release, key).
    pending: list[tuple[Decimal, str]] = []
    placed: list[Placed] = []
    finishing: list[tuple[Decimal, str]] = []  # (end, key) of placed jobs not yet counted
    now = Decimal(0)

    def make_ready(key: str) -> None:
        job = by_key[key]
        if job.release > now:
            heapq.heappush(pending, (job.release, key))
        elif job.kind is None:
            heapq.heappush(finishing, (now, key))  # a milestone: done now
        else:
            heapq.heappush(ready[job.kind], (job.batch, -tails[key], key))

    for job in jobs:
        if not job.after:
            make_ready(job.key)

    while True:
        # Count every job finished by now, which may make others ready.
        while finishing and finishing[0][0] <= now:
            end, key = heapq.heappop(finishing)
            done_at[key] = end
            for d in dependents[key]:
                waiting_on[d] -= 1
                if not waiting_on[d]:
                    make_ready(d)
        while pending and pending[0][0] <= now:
            make_ready(heapq.heappop(pending)[1])
        # Fill free slots with the best ready jobs, at a login of their kind.
        for kind, queue in ready.items():
            free_slots = free.get(kind)
            if next_login(now, every.get(kind)) != now:
                continue
            while queue and free_slots and free_slots[0][0] <= now:
                key = heapq.heappop(queue)[2]
                _, slot = heapq.heappop(free_slots)
                job = by_key[key]
                end = now + job.seconds
                placed.append(Placed(job, slot, now, end))
                heapq.heappush(free_slots, (end, slot))
                heapq.heappush(finishing, (end, key))
        # Something done or released by now and not yet counted: a milestone released
        # with its batch, or a job of no time. Count it before moving on, or the heads
        # of the queues (now) would hide what comes after them.
        if (finishing and finishing[0][0] <= now) or (pending and pending[0][0] <= now):
            continue
        # Move to the next moment anything can change: a job ends, a batch is released,
        # or a slot frees up (at a login) for a job already waiting.
        moments = [h[0][0] for h in (finishing, pending) if h]
        moments += [
            next_login(max(free[k][0][0], now), every.get(k))
            for k, q in ready.items()
            if q and free.get(k)
        ]
        later = [m for m in moments if m > now]
        if not later:
            break
        now = min(later)

    done = {p.job.key for p in placed} | set(done_at)
    unscheduled = tuple(j for j in jobs if j.key not in done)
    placed.sort(key=lambda p: (p.start, str(p.job.kind), p.slot))
    reached = frozenset(k for k in done_at if by_key[k].kind is None)
    return Schedule(tuple(placed), unscheduled, reached)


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
    # Per kind: slot seconds one batch takes, each job counted until the next login.
    work: Mapping[SlotKind, Decimal]
    # Per kind: the batch's job seconds / (slots x cycle). Above 1, the slots can't keep up.
    load: Mapping[SlotKind, Decimal]
    # Per kind: share of slot time busy (or held until a login) in the last cycle measured.
    busy: Mapping[SlotKind, Decimal]
    batch_seconds: tuple[Decimal, ...]  # release to last job's end, per batch

    @property
    def keeps_up(self) -> bool:
        """Every kind's load fits, and batches stop getting slower.

        Falling behind makes each batch slower than every one before it. A
        batch slower than only the one before can be a repeating pattern: with
        a 3.5-day cycle and weekly reaction logins, every other batch starts
        mid-week and waits for the next login.
        """
        if self.schedule.unscheduled or any(v > 1 for v in self.load.values()):
            return False
        last, before = self.batch_seconds[-1], max(self.batch_seconds[:-1])
        return last <= before * Decimal("1.02") + 3600

    @property
    def lead(self) -> Decimal:
        """The settled time one batch takes: the longest, release to finish.

        Batches can alternate between shorter and longer (see ``keeps_up``);
        when they fall behind, the last is the longest.
        """
        return max(self.batch_seconds)


def steady_state(
    batch: Sequence[Job],
    slots: Mapping[SlotKind, int],
    cycle: Decimal,
    batches: int = 4,
    logins: Mapping[SlotKind, Decimal] | None = None,
) -> SteadyState:
    """Release ``batch`` every ``cycle`` seconds, ``batches`` times, and schedule it all.

    Slot use is measured over the second-to-last cycle: by then earlier
    batches overlap it as they would in a running operation, and the last
    batch has started too. With ``logins``, a job's work counts until the
    next login after it ends, since its slot can't be reused before then.
    """
    every = dict(logins or {})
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
    result = schedule(jobs, slots, every)

    work: dict[SlotKind, Decimal] = defaultdict(Decimal)
    for job in batch:
        if job.kind is not None:  # milestones take no slot time
            work[job.kind] += held(job.seconds, every.get(job.kind))
    load = {
        kind: (seconds / (slots.get(kind, 0) * cycle) if slots.get(kind) else Decimal("Infinity"))
        for kind, seconds in work.items()
    }

    start, end = cycle * (batches - 2), cycle * (batches - 1)
    busy_seconds: dict[SlotKind, Decimal] = defaultdict(Decimal)
    for p in result.placed:
        held_until = p.start + held(p.job.seconds, every.get(p.job.kind) if p.job.kind else None)
        overlap = min(held_until, end) - max(p.start, start)
        if overlap > 0 and p.job.kind is not None:  # only slot jobs are placed anyway
            busy_seconds[p.job.kind] += overlap
    busy = {kind: busy_seconds[kind] / (count * cycle) for kind, count in slots.items() if count}

    finish: dict[int, Decimal] = {}
    for p in result.placed:
        finish[p.job.batch] = max(finish.get(p.job.batch, Decimal(0)), p.end)
    # A batch with nothing placed (no slots for it) counts as taking no time;
    # keeps_up is false for it anyway, through ``unscheduled``.
    batch_seconds = tuple(finish.get(n, cycle * n) - cycle * n for n in range(batches))
    return SteadyState(cycle, batches, result, dict(work), load, busy, batch_seconds)


def peak_overlap(intervals: Sequence[tuple[Decimal, Decimal]]) -> int:
    """Most intervals (start, end) open at the same moment. End is exclusive."""
    events = sorted([(s, 1) for s, _ in intervals] + [(e, -1) for _, e in intervals])
    peak = current = 0
    for _, step in events:  # at equal times, -1 sorts first: an end frees before a start
        current += step
        peak = max(peak, current)
    return peak
