"""Turn a production plan into jobs for the scheduler (engine.schedule).

- Every manufacturing or reaction job of a step becomes one job, with the
  step's own time for it.
- A step waits for every job of the steps that make its inputs. This is
  simpler than reality, where the first jobs of a component could start as
  soon as part of its inputs is done, so batch times come out a little long.
- Invention: copy jobs for an item's attempts (one copy run each), then
  invention jobs; building the item waits for all of them. Relics (T3) have
  no copy job. Without ``science_job``, one copy job and one job per attempt;
  with it (seconds between science logins), runs are grouped into as few jobs
  as fit that time, as you would install them to run until the next login.

Waiting goes through one milestone per item ("done:<type id>", or
"invented:<type id>" for its attempts), so links grow with the number of
jobs, not with jobs x jobs.
"""

from __future__ import annotations

from decimal import Decimal

from industrytool.engine.plan import InventionStep, ProductionPlan, split_evenly
from industrytool.engine.schedule import Job, SlotKind

_KINDS = {"manufacturing": SlotKind.MANUFACTURING, "reaction": SlotKind.REACTION}


def job_count(plan: ProductionPlan, science_job: Decimal | None = None) -> int:
    """How many slot jobs ``plan_jobs`` makes, without making them."""
    builds = sum(len(step.job_seconds) for step in plan.steps)
    science = 0
    for inv in plan.inventions:
        copy, invent = science_runs(inv, science_job)
        science += len(copy) + len(invent)
    return builds + science


def per_attempt(inv: InventionStep) -> Decimal:
    """Seconds of one invention run (the step's seconds include the copying)."""
    return Decimal(inv.seconds / inv.attempts - inv.copy_seconds) if inv.attempts else Decimal(0)


def science_runs(inv: InventionStep, science_job: Decimal | None) -> tuple[list[int], list[int]]:
    """Runs per copy job and per invention job, for ``inv``'s attempts.

    A copy job makes at most the T1 blueprint's run limit of copies (``copy_limit``).
    """
    attempts = inv.attempts
    copies: list[int] = []
    if inv.copy_seconds:
        caps = [n for n in (_runs_in(inv.copy_seconds, science_job), inv.copy_limit) if n]
        copies = split_evenly(attempts, min(caps) if caps else None)
    if science_job is None:
        return copies, [1] * attempts
    return copies, split_evenly(attempts, _runs_in(per_attempt(inv), science_job))


def _runs_in(seconds_per_run: Decimal, limit: Decimal | None) -> int | None:
    """Most runs that fit in ``limit`` (at least one); None: no limit."""
    if limit is None or seconds_per_run <= 0:
        return None
    return max(1, int(limit / seconds_per_run))


def plan_jobs(plan: ProductionPlan, science_job: Decimal | None = None) -> tuple[Job, ...]:
    jobs: list[Job] = []
    milestones: dict[int, list[str]] = {}  # item -> milestones its builds wait for

    for inv in plan.inventions:
        type_id = inv.item.type_id
        invent_seconds = per_attempt(inv)
        copy_runs, invent_runs = science_runs(inv, science_job)
        copies = [
            Job(
                f"copy:{type_id}:{n}",
                SlotKind.SCIENCE,
                inv.copy_seconds * runs,
                label=f"Copy {inv.source or 'blueprint'} for {inv.item.name} ({runs} runs)",
            )
            for n, runs in enumerate(copy_runs)
        ]
        jobs += copies
        after = tuple(c.key for c in copies)
        attempts = [
            Job(
                f"invent:{type_id}:{n}",
                SlotKind.SCIENCE,
                invent_seconds * runs,
                after,
                label=f"Invent {inv.item.name}"
                + (f" from {inv.source}" if inv.source else "")
                + (f" ({runs} runs)" if runs > 1 else ""),
            )
            for n, runs in enumerate(invent_runs)
        ]
        jobs += attempts
        invented = Job(f"invented:{type_id}", None, Decimal(0), tuple(a.key for a in attempts))
        jobs.append(invented)
        milestones.setdefault(type_id, []).append(invented.key)

    done: dict[int, str] = {}  # built item -> its "done" milestone
    for step in plan.steps:  # deepest inputs first, so inputs' milestones exist already
        kind = _KINDS.get(step.activity)
        if kind is None:
            raise ValueError(f"no slot kind for {step.activity!r} ({step.item.name})")
        type_id = step.item.type_id
        after = (
            *(done[t] for t in dict.fromkeys(step.inputs) if t in done),
            *milestones.get(type_id, ()),
        )
        keys = [f"{step.activity}:{type_id}:{n}" for n in range(len(step.job_seconds))]
        for key, seconds in zip(keys, step.job_seconds, strict=True):
            jobs.append(Job(key, kind, seconds, after, label=step.item.name))
        milestone = Job(f"done:{type_id}", None, Decimal(0), tuple(keys))
        jobs.append(milestone)
        done[type_id] = milestone.key
    return tuple(jobs)
