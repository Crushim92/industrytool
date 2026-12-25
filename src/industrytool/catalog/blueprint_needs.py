"""The blueprint originals a plan's jobs run from, and how many of each it needs.

An original can be in only one job at a time, and stays in it until the job is
delivered at a login. So a plan running two copy jobs of one blueprint side by side
needs two originals of it. Counted from the schedule: the most jobs of each
blueprint open at once, each held until the next login of its kind after it ends.

Invented items are built from their invented copies, so their manufacturing needs
no original; the T1 blueprint copied for each invention attempt does. Relics (T3)
are used up, not copied, and are on the buy list instead.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal

from industrytool.catalog.catalog import Catalog
from industrytool.engine.plan import ProductionPlan
from industrytool.engine.schedule import Placed, SlotKind, held, peak_overlap

_RELIC_CATEGORY = 34


@dataclass(frozen=True)
class BlueprintNeed:
    type_id: int
    name: str
    uses: tuple[str, ...]  # e.g. "copy for Endurance", "build"
    research_matters: bool  # built from: its ME/TE count; copy-only: they don't
    needed: int  # most jobs from it at once
    owned: int  # originals your characters and corporations hold
    price: Decimal | None  # CCP's average traded price
    formula: bool = False  # a reaction formula: can't be researched

    @property
    def missing(self) -> int:
        return max(0, self.needed - self.owned)

    @property
    def missing_cost(self) -> Decimal:
        """What the missing originals cost at ``price`` (0 without a price)."""
        return (self.price or Decimal(0)) * self.missing


def blueprint_needs(
    plan: ProductionPlan,
    catalog: Catalog,
    owned: Mapping[int, int],
    placed: Iterable[Placed] | None,
    logins: Mapping[SlotKind, Decimal],
) -> list[BlueprintNeed]:
    """Each original ``plan`` runs jobs from: the copied first, then by name.

    ``placed``: the plan's scheduled jobs (any number of batches); None counts one
    original each.
    """
    by_prefix: dict[str, int] = {}  # job key without its job number -> blueprint
    uses: dict[int, list[str]] = defaultdict(list)
    builds: set[int] = set()
    formulas: set[int] = set()
    invented = {inv.item.type_id for inv in plan.inventions}
    for inv in plan.inventions:
        source = _copied_from(catalog, inv.item.type_id)
        if source is None or not inv.copy_seconds:
            continue
        by_prefix[f"copy:{inv.item.type_id}"] = source
        uses[source].append(f"copy for {inv.item.name}")
    for step in plan.steps:
        if not step.runs_per_job:
            continue  # all from stock: no job runs
        type_id = step.item.type_id
        if step.activity == "manufacturing" and type_id in invented:
            continue  # built from the invented copies
        producer = catalog.static.producers.get(type_id)
        if producer is None:
            continue
        bp_id = producer[0]
        by_prefix[f"{step.activity}:{type_id}"] = bp_id
        if step.activity == "reaction":
            uses[bp_id].append("react")
            formulas.add(bp_id)
        else:
            uses[bp_id].append("build")
            builds.add(bp_id)

    needed = _most_at_once(placed, by_prefix, logins) if placed is not None else {}
    needs = [
        BlueprintNeed(
            type_id=bp_id,
            name=_name(catalog, bp_id),
            uses=tuple(dict.fromkeys(names)),
            research_matters=bp_id in builds,
            formula=bp_id in formulas,
            needed=max(1, needed.get(bp_id, 1)),
            owned=owned.get(bp_id, 0),
            price=catalog.prices.average.get(bp_id),
        )
        for bp_id, names in uses.items()
    ]
    needs.sort(key=lambda n: (n.formula, n.research_matters, n.name))
    return needs


def _copied_from(catalog: Catalog, type_id: int) -> int | None:
    """The T1 blueprint copied to invent ``type_id``'s blueprint; None for a relic."""
    producer = catalog.static.producers.get(type_id)
    source = catalog.invention_source(producer[0]) if producer else None
    info = catalog.static.types.get(source) if source is not None else None
    if info is None or info.item.category_id == _RELIC_CATEGORY:
        return None
    return source


def _most_at_once(
    placed: Iterable[Placed], by_prefix: Mapping[str, int], logins: Mapping[SlotKind, Decimal]
) -> dict[int, int]:
    """Blueprint -> most of its jobs open at once, each held until its delivery login."""
    spans: dict[int, list[tuple[Decimal, Decimal]]] = defaultdict(list)
    for p in placed:
        if p.job.kind is None:
            continue
        # Keys are "batch:activity:type id:job number" (engine.schedule.steady_state).
        prefix = p.job.key.split(":", 1)[-1].rsplit(":", 1)[0]
        bp_id = by_prefix.get(prefix)
        if bp_id is not None:
            spans[bp_id].append((p.start, p.start + held(p.job.seconds, logins.get(p.job.kind))))
    return {bp_id: peak_overlap(s) for bp_id, s in spans.items()}


def _name(catalog: Catalog, type_id: int) -> str:
    info = catalog.static.types.get(type_id)
    return info.item.name if info else f"Blueprint {type_id}"
