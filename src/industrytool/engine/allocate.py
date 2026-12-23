"""Choose how much of each item to build per cycle, within slots, ISK and markets.

Each candidate is costed for one *step* (a fixed number of units, e.g. one
row of the item table) and is assumed to scale linearly: n steps use n times
the slots and ISK and make n times the profit. That isn't exactly true
(pooling, per-job rounding, order depth), so the result is a first guess that
the caller checks with the real planner and scheduler, then cuts back
(``shrink``) until it fits.

Greedy, as decided in PLAN.md (item 9): candidates are ranked by profit per
unit of the resources they use, each resource weighted by how scarce it is
(its use divided by what's available), and each is filled up to the first
limit it hits. Limits per item: its market (a share of daily sales over the
cycle) and a share of the ISK; overall: slots per kind and ISK.

Pure: plain numbers in, plain numbers out.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from industrytool.engine.schedule import SlotKind


@dataclass(frozen=True)
class Candidate:
    type_id: int
    units_per_step: int
    profit: Decimal  # per step
    work: Mapping[SlotKind, Decimal]  # slot-seconds per step, per kind
    capital: Decimal  # ISK tied up per step in a running operation (see capital_per_step)
    max_steps: int  # the market cap


@dataclass(frozen=True)
class Limits:
    slots: Mapping[SlotKind, int]
    cycle: Decimal  # seconds
    capital: Decimal  # ISK tied up at most
    max_item_share: Decimal = Decimal(1)  # of the capital, per item

    def capacity(self, kind: SlotKind) -> Decimal:
        return self.slots.get(kind, 0) * self.cycle


@dataclass(frozen=True)
class Allocation:
    steps: Mapping[int, int]  # type id -> steps per cycle (only items with some)
    profit: Decimal
    work: Mapping[SlotKind, Decimal]
    capital: Decimal
    # What stopped each chosen item growing: "market", "item share", "capital" or a slot kind.
    limited_by: Mapping[int, str] = field(default_factory=dict)


def capital_per_step(cash: Decimal, hold_days: Decimal, cycle_days: Decimal) -> Decimal:
    """ISK one step ties up when it's built every cycle.

    Each cycle's batch is out from purchase until its last unit sells
    (``hold_days``), so ceil(hold / cycle) batches are out at once at worst.
    """
    return cash * max(1, math.ceil(hold_days / cycle_days))


def allocate(candidates: Sequence[Candidate], limits: Limits) -> Allocation:
    weights = _scarcity(candidates, limits)
    ranked = sorted(
        (c for c in candidates if c.profit > 0 and c.max_steps > 0),
        key=lambda c: (-_score(c, weights, limits), c.type_id),
    )
    left = {k: limits.capacity(k) for k in SlotKind}
    capital_left = limits.capital
    item_cap = limits.capital * limits.max_item_share
    steps: dict[int, int] = {}
    limited_by: dict[int, str] = {}
    for c in ranked:
        bounds = {"market": Decimal(c.max_steps)}
        if c.capital > 0:
            bounds["capital"] = capital_left / c.capital
            bounds["item share"] = item_cap / c.capital
        for kind, seconds in c.work.items():
            if seconds > 0:
                bounds[str(kind)] = left[kind] / seconds
        reason, most = min(bounds.items(), key=lambda kv: kv[1])
        n = int(most)  # whole steps only
        if n < 1:
            continue
        steps[c.type_id] = n
        limited_by[c.type_id] = reason
        capital_left -= c.capital * n
        for kind, seconds in c.work.items():
            left[kind] -= seconds * n
    return _total(candidates, steps, limited_by)


def shrink(allocation: Allocation, candidates: Sequence[Candidate], share: Decimal) -> Allocation:
    """``allocation`` with every item cut to ``share`` of its steps (rounded down)."""
    steps = {t: int(n * share) for t, n in allocation.steps.items()}
    return _total(candidates, {t: n for t, n in steps.items() if n > 0}, allocation.limited_by)


def _total(
    candidates: Sequence[Candidate], steps: Mapping[int, int], limited_by: Mapping[int, str]
) -> Allocation:
    by_id = {c.type_id: c for c in candidates}
    work: dict[SlotKind, Decimal] = {}
    for t, n in steps.items():
        for kind, seconds in by_id[t].work.items():
            work[kind] = work.get(kind, Decimal(0)) + seconds * n
    return Allocation(
        steps=dict(steps),
        profit=sum((by_id[t].profit * n for t, n in steps.items()), Decimal(0)),
        work=work,
        capital=sum((by_id[t].capital * n for t, n in steps.items()), Decimal(0)),
        limited_by={t: limited_by[t] for t in steps if t in limited_by},
    )


def _scarcity(candidates: Sequence[Candidate], limits: Limits) -> dict[str, Decimal]:
    """Weight per resource: what all candidates together would want, over what there is.

    A resource nobody is short of weighs little; the bottleneck weighs most.
    """
    wanted: dict[str, Decimal] = {}
    for c in candidates:
        if c.profit <= 0 or c.max_steps <= 0:
            continue
        for kind, seconds in c.work.items():
            wanted[str(kind)] = wanted.get(str(kind), Decimal(0)) + seconds * c.max_steps
        wanted["capital"] = wanted.get("capital", Decimal(0)) + c.capital * c.max_steps
    have = {str(k): limits.capacity(k) for k in SlotKind} | {"capital": limits.capital}
    return {
        r: (amount / have[r] if have.get(r) else Decimal("Infinity"))
        for r, amount in wanted.items()
    }


def _score(c: Candidate, weights: Mapping[str, Decimal], limits: Limits) -> Decimal:
    """Profit per step over the weighted share of each resource one step uses."""
    use = Decimal(0)
    for kind, seconds in c.work.items():
        capacity = limits.capacity(kind)
        if seconds > 0:
            if not capacity:
                return Decimal("-Infinity")  # needs a slot kind there is none of
            use += weights.get(str(kind), Decimal(0)) * seconds / capacity
    if limits.capital and c.capital > 0:
        use += weights.get("capital", Decimal(0)) * c.capital / limits.capital
    return c.profit / use if use else Decimal("Infinity")
