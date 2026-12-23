"""Turn a production plan into jobs for the scheduler (engine.schedule).

- Every manufacturing or reaction job of a step becomes one job, with the
  step's own time for it.
- A step waits for every job of the steps that make its inputs. This is
  simpler than reality, where the first jobs of a component could start as
  soon as part of its inputs is done, so batch times come out a little long.
- Invention: one copy job for all of an item's attempts (one copy run each),
  then one job per attempt; building the item waits for all of them. Relics
  (T3) have no copy job.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from industrytool.engine.plan import ProductionPlan
from industrytool.engine.schedule import Job, SlotKind

_KINDS = {"manufacturing": SlotKind.MANUFACTURING, "reaction": SlotKind.REACTION}


def plan_jobs(plan: ProductionPlan) -> tuple[Job, ...]:
    jobs: list[Job] = []
    keys_by_item: dict[int, list[str]] = defaultdict(list)  # item -> keys of its jobs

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
        for n in range(inv.attempts):
            attempt = Job(
                f"invent:{type_id}:{n}",
                SlotKind.SCIENCE,
                Decimal(per_attempt),
                after,
                label=f"Invent {inv.item.name}",
            )
            jobs.append(attempt)
            keys_by_item[type_id].append(attempt.key)  # building the item waits for these

    for step in plan.steps:  # deepest inputs first, so inputs' keys are known already
        kind = _KINDS.get(step.activity)
        if kind is None:
            raise ValueError(f"no slot kind for {step.activity!r} ({step.item.name})")
        type_id = step.item.type_id
        after = tuple(k for t in (*step.inputs, type_id) for k in keys_by_item.get(t, ()))
        for n, seconds in enumerate(step.job_seconds):
            jobs.append(
                Job(f"{step.activity}:{type_id}:{n}", kind, seconds, after, label=step.item.name)
            )
        keys_by_item[type_id] = [
            f"{step.activity}:{type_id}:{n}" for n in range(len(step.job_seconds))
        ]
    return tuple(jobs)
