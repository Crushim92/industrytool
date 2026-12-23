"""Turn a production plan into jobs for the scheduler (engine.schedule).

- Every manufacturing or reaction job of a step becomes one job, with the
  step's own time for it.
- A step waits for every job of the steps that make its inputs. This is
  simpler than reality, where the first jobs of a component could start as
  soon as part of its inputs is done, so batch times come out a little long.
- Invention: one copy job for all of an item's attempts (one copy run each),
  then one job per attempt; building the item waits for all of them. Relics
  (T3) have no copy job.

Waiting goes through one milestone per item ("done:<type id>", or
"invented:<type id>" for its attempts), so links grow with the number of
jobs, not with jobs x jobs.
"""

from __future__ import annotations

from decimal import Decimal

from industrytool.engine.plan import ProductionPlan
from industrytool.engine.schedule import Job, SlotKind

_KINDS = {"manufacturing": SlotKind.MANUFACTURING, "reaction": SlotKind.REACTION}


def job_count(plan: ProductionPlan) -> int:
    """How many slot jobs ``plan_jobs`` makes, without making them."""
    builds = sum(len(step.job_seconds) for step in plan.steps)
    science = sum(inv.attempts + (1 if inv.copy_seconds else 0) for inv in plan.inventions)
    return builds + science


def plan_jobs(plan: ProductionPlan) -> tuple[Job, ...]:
    jobs: list[Job] = []
    milestones: dict[int, list[str]] = {}  # item -> milestones its builds wait for

    for inv in plan.inventions:
        type_id = inv.item.type_id
        after: tuple[str, ...] = ()
        if inv.copy_seconds:
            copy = Job(
                f"copy:{type_id}",
                SlotKind.SCIENCE,
                inv.copy_seconds * inv.attempts,
                label=f"Copy for {inv.item.name} ({inv.attempts} runs)",
            )
            jobs.append(copy)
            after = (copy.key,)
        per_attempt = inv.seconds / inv.attempts - inv.copy_seconds if inv.attempts else 0
        attempts = [
            Job(
                f"invent:{type_id}:{n}",
                SlotKind.SCIENCE,
                Decimal(per_attempt),
                after,
                label=f"Invent {inv.item.name}",
            )
            for n in range(inv.attempts)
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
