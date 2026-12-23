"""Job slot time and lead time of a costed build.

Slot time is what a build takes from each kind of job slot: every job of the
chain added up, as if run one after another. Science slots run both copying
and invention, as in the game. Invention is the expected value per run
(attempts = runs / (chance x runs per copy)), which is what a steady weekly
operation averages out to; one-off plans use the binomial margin instead
(``plan.attempts_needed``).

Lead time is the longest chain from the first job to the finished item, with
enough slots to run each level's jobs side by side: copy and invention, then
the deepest reactions, up to the final job.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from industrytool.engine.build import BuildPlan, Decision
from industrytool.engine.evaluate import Evaluation
from industrytool.engine.invention import InventionResult
from industrytool.engine.types import Activity

DAY = Decimal(86400)


@dataclass(frozen=True)
class SlotUse:
    """Seconds of job slot time per activity, and the lead time, for one build."""

    manufacturing: Decimal = Decimal(0)
    reaction: Decimal = Decimal(0)
    copying: Decimal = Decimal(0)
    invention: Decimal = Decimal(0)
    lead: Decimal = Decimal(0)

    @property
    def science(self) -> Decimal:
        """Copying and invention: both run in science slots."""
        return self.copying + self.invention

    @property
    def total(self) -> Decimal:
        return self.manufacturing + self.reaction + self.science


def slot_use(ev: Evaluation, invention: InventionResult | None = None) -> SlotUse:
    """Slot time of ``ev``'s build, and invention of its top-level copies if given.

    With a pooled plan the slot time comes from its jobs (shared inputs
    planned once, long jobs split); otherwise from the build tree. Lead time
    always follows the tree, through the inputs that are built.
    """
    by_activity: dict[str, Decimal] = {}
    if ev.pooled is not None:
        for step in ev.pooled.plan.steps:
            by_activity[step.activity] = by_activity.get(step.activity, Decimal(0)) + step.seconds
        built = ev.pooled.built
    else:
        _tree_seconds(ev.plan, by_activity)
        built = None
    lead = _lead(ev.plan, built)

    copying = inventing = Decimal(0)
    if invention is not None and invention.chance > 0:
        attempts = Decimal(ev.plan.runs) / (invention.chance * invention.runs_per_success)
        copying = attempts * invention.copy_seconds
        inventing = attempts * (invention.seconds_per_attempt - invention.copy_seconds)
        lead += invention.seconds_per_attempt  # one copy, then one attempt, before building

    return SlotUse(
        manufacturing=by_activity.get(Activity.MANUFACTURING.value, Decimal(0)),
        reaction=by_activity.get(Activity.REACTION.value, Decimal(0)),
        copying=copying,
        invention=inventing,
        lead=lead,
    )


def _tree_seconds(plan: BuildPlan, totals: dict[str, Decimal]) -> None:
    key = plan.activity.value
    totals[key] = totals.get(key, Decimal(0)) + plan.seconds
    for node in plan.inputs:
        if node.decision == Decision.BUILD and node.plan is not None:
            _tree_seconds(node.plan, totals)


def _lead(plan: BuildPlan, built: frozenset[int] | None) -> Decimal:
    """This job plus the slowest chain of built inputs under it."""
    below = Decimal(0)
    for node in plan.inputs:
        if node.plan is None:
            continue
        is_built = (
            node.item.type_id in built if built is not None else node.decision == Decision.BUILD
        )
        if is_built:
            below = max(below, _lead(node.plan, built))
    return plan.seconds + below
