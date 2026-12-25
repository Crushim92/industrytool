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

Logins: where jobs of a kind start only at logins (say weekly reactions and
invention), each item's time on that kind is rounded up to whole logins,
since its jobs hold their slots until the next one. An item that needs two
hours of invention a week still takes a science slot for the week, so small
items score low and the plan settles on fewer, bigger ones.

Pure: plain numbers in, plain numbers out.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from functools import partial

from industrytool.engine.schedule import SlotKind


@dataclass(frozen=True)
class Candidate:
    type_id: int
    units_per_step: int
    profit: Decimal  # per step
    work: Mapping[SlotKind, Decimal]  # slot-seconds per step, per kind
    capital: Decimal  # ISK tied up per step in a running operation (see capital_per_step)
    max_steps: int  # the market cap
    # Per kind, the part of ``work`` that is one job per step holding its slot alone:
    # an invented item's build from one copy. With logins, each such job keeps its
    # slot until the next one. The rest of ``work`` is packed (see Limits.use).
    job: Mapping[SlotKind, Decimal] = field(default_factory=dict)


@dataclass(frozen=True)
class Limits:
    slots: Mapping[SlotKind, int | Decimal]  # a cut can leave part of a slot
    cycle: Decimal  # seconds
    capital: Decimal  # ISK tied up at most
    max_item_share: Decimal = Decimal(1)  # of the capital, per item
    # Seconds between logins per kind; kinds left out start jobs whenever a slot frees.
    logins: Mapping[SlotKind, Decimal] = field(default_factory=dict)
    # Least profit per cycle an item must make to be built at all: smaller items are
    # a line on the to-do list for too little.
    min_profit: Decimal = Decimal(0)

    def big_enough(self, c: Candidate, steps: int) -> bool:
        """Whether ``steps`` of ``c`` make at least the minimum profit a cycle."""
        return c.profit * steps >= self.min_profit

    def capacity(self, kind: SlotKind) -> Decimal:
        return self.slots.get(kind, 0) * self.cycle

    def held(self, kind: SlotKind, seconds: Decimal) -> Decimal:
        """Slot time ``seconds`` of one item's jobs take, rounded up to whole logins."""
        every = self.logins.get(kind)
        if not every or seconds <= 0:
            return seconds
        return math.ceil(seconds / every) * every

    def most_steps(self, kind: SlotKind, per_step: Decimal, left: Decimal) -> Decimal:
        """Most steps of ``per_step`` seconds whose held time fits in ``left``."""
        every = self.logins.get(kind)
        usable = math.floor(left / every) * every if every else left
        return Decimal(usable) / per_step

    def use(self, c: Candidate, kind: SlotKind, steps: int) -> Decimal:
        """Slot time ``steps`` of ``c`` hold on ``kind``.

        Each step's own job (``c.job``) holds its slot until the next login; the
        rest is packed, its total rounded up to whole logins.
        """
        seconds = c.work.get(kind, Decimal(0))
        one = min(c.job.get(kind, Decimal(0)), seconds)
        return steps * self.held(kind, one) + self.held(kind, (seconds - one) * steps)

    def most_steps_of(self, c: Candidate, kind: SlotKind, left: Decimal) -> Decimal:
        """Most steps of ``c`` whose held time on ``kind`` fits in ``left``."""
        seconds = c.work[kind]
        one = min(c.job.get(kind, Decimal(0)), seconds)
        if one <= 0:
            return self.most_steps(kind, seconds, left)
        n = int(left / (self.held(kind, one) + seconds - one))
        while n > 0 and self.use(c, kind, n) > left:
            n -= 1
        return Decimal(n)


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


def allocate(
    candidates: Sequence[Candidate],
    limits: Limits,
    preference: Mapping[int, Decimal] | None = None,
) -> Allocation:
    """Fill the limits, best candidates first.

    ``preference`` multiplies an item's ranking score (not its profit), e.g. to favour
    items that fit a running operation; items not in it count 1.

    Items whose whole market makes less than ``limits.min_profit`` are left out. An
    item that gets less than it (slots or ISK ran out first) is dropped and the rest
    filled again without it, so what it used goes to bigger items.
    """
    pool = [c for c in candidates if limits.big_enough(c, c.max_steps)]
    while True:
        allocation = _fill(pool, limits, preference)
        by_id = {c.type_id: c for c in pool}
        small = {t for t, n in allocation.steps.items() if not limits.big_enough(by_id[t], n)}
        if not small:
            return allocation
        pool = [c for c in pool if c.type_id not in small]


def _fill(
    candidates: Sequence[Candidate],
    limits: Limits,
    preference: Mapping[int, Decimal] | None = None,
) -> Allocation:
    """One greedy pass of ``allocate``."""
    weights = _scarcity(candidates, limits)
    prefer = preference or {}
    ranked = sorted(
        (c for c in candidates if c.profit > 0 and c.max_steps > 0),
        key=lambda c: (-_score(c, weights, limits) * prefer.get(c.type_id, Decimal(1)), c.type_id),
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
                bounds[str(kind)] = limits.most_steps_of(c, kind, left[kind])
        reason, most = min(bounds.items(), key=lambda kv: kv[1])
        n = int(most)  # whole steps only
        if n < 1:
            continue
        steps[c.type_id] = n
        limited_by[c.type_id] = reason
        capital_left -= c.capital * n
        for kind in c.work:
            left[kind] -= limits.use(c, kind, n)
    return _total(candidates, steps, limited_by, limits)


def best_variants(
    groups: Sequence[Sequence[Candidate]], limits: Limits, rounds: int = 4
) -> list[int]:
    """For each group (one item's options, say one per decryptor), the index of the
    option that ranks best: most profit per weighted use of the scarce resources.

    Scarcity depends on which options are picked, so picks and weights are worked
    out in turn until they settle. An option below the least profit per cycle
    even at its whole market loses to one above it; ties keep the earlier option.
    """
    picks = [0] * len(groups)
    for _ in range(rounds):
        weights = _scarcity([g[i] for g, i in zip(groups, picks, strict=True)], limits)
        new = [max(range(len(g)), key=partial(_option_rank, g, weights, limits)) for g in groups]
        if new == picks:
            break
        picks = new
    return picks


def _option_rank(
    group: Sequence[Candidate], weights: Mapping[str, Decimal], limits: Limits, i: int
) -> tuple[bool, Decimal, int]:
    """How ``group[i]`` ranks among its group's options (see ``best_variants``)."""
    c = group[i]
    if c.profit <= 0 or c.max_steps <= 0 or not _one_step_fits(c, limits):
        return (False, Decimal("-Infinity"), -i)
    return (limits.big_enough(c, c.max_steps), _score(c, weights, limits), -i)


def _one_step_fits(c: Candidate, limits: Limits) -> bool:
    """Whether one step of ``c`` fits the ISK an item may use: a 10-run copy of a
    ship can tie up more than that, where a 1-run copy wouldn't."""
    return c.capital <= limits.capital * limits.max_item_share


def shrink(
    allocation: Allocation,
    candidates: Sequence[Candidate],
    share: Decimal,
    limits: Limits | None = None,
) -> Allocation:
    """``allocation`` with every item cut to ``share`` of its steps (rounded down).

    With ``limits``, an item cut below its minimum profit is dropped.
    """
    by_id = {c.type_id: c for c in candidates}
    steps = {t: int(n * share) for t, n in allocation.steps.items()}
    kept = {
        t: n
        for t, n in steps.items()
        if n > 0 and (limits is None or limits.big_enough(by_id[t], n))
    }
    return _total(candidates, kept, allocation.limited_by, limits)


def _total(
    candidates: Sequence[Candidate],
    steps: Mapping[int, int],
    limited_by: Mapping[int, str],
    limits: Limits | None = None,
) -> Allocation:
    """Totals of ``steps``; with ``limits``, slot time is rounded up to whole logins."""
    by_id = {c.type_id: c for c in candidates}
    work: dict[SlotKind, Decimal] = {}
    for t, n in steps.items():
        for kind, seconds in by_id[t].work.items():
            used = limits.use(by_id[t], kind, n) if limits else seconds * n
            work[kind] = work.get(kind, Decimal(0)) + used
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
        for kind in c.work:
            held = limits.use(c, kind, c.max_steps)
            wanted[str(kind)] = wanted.get(str(kind), Decimal(0)) + held
        wanted["capital"] = wanted.get("capital", Decimal(0)) + c.capital * c.max_steps
    have = {str(k): limits.capacity(k) for k in SlotKind} | {"capital": limits.capital}
    return {
        r: (amount / have[r] if have.get(r) else Decimal("Infinity"))
        for r, amount in wanted.items()
    }


def _score(c: Candidate, weights: Mapping[str, Decimal], limits: Limits) -> Decimal:
    """Profit per step over the weighted share of each resource one step uses.

    Slot time per step is taken at the item's full market size, rounded up to
    whole logins and spread over its steps.
    """
    use = Decimal(0)
    for kind, seconds in c.work.items():
        capacity = limits.capacity(kind)
        if seconds > 0:
            if not capacity:
                return Decimal("-Infinity")  # needs a slot kind there is none of
            per_step = limits.use(c, kind, c.max_steps) / c.max_steps
            use += weights.get(str(kind), Decimal(0)) * per_step / capacity
    if limits.capital and c.capital > 0:
        use += weights.get("capital", Decimal(0)) * c.capital / limits.capital
    return c.profit / use if use else Decimal("Infinity")


# -- changing a running plan slowly ---------------------------------------------------


@dataclass(frozen=True)
class Change:
    type_id: int
    before: int  # steps per cycle now
    after: int  # steps suggested


def limited_changes(
    current: Mapping[int, int],
    target: Mapping[int, int],
    candidates: Sequence[Candidate],
    limits: Limits,
    max_changes: int,
    protected: Collection[int] = (),
) -> tuple[Allocation, tuple[Change, ...]]:
    """At most ``max_changes`` items moved from ``current`` towards ``target``.

    Items making less than ``limits.min_profit`` that ``target`` drops are dropped
    first, least profit first, except those in ``protected`` (built less for now on
    purpose). Then each round applies the change (an item set to its target steps) that most
    reduces any overrun of the limits, or else most raises estimated profit
    without overrunning; if no single change helps, the best pair (so a drop
    can make room for an add). Items without a candidate can only be dropped,
    and count as using nothing.
    """
    by_id = {c.type_id: c for c in candidates}
    working = dict(current)
    pending = {
        t: target.get(t, 0) for t in {*current, *target} if target.get(t, 0) != current.get(t, 0)
    }
    pending = {t: n for t, n in pending.items() if t in by_id or n == 0}
    applied: list[Change] = []
    small = sorted(
        (by_id[t].profit * n, t)
        for t, n in current.items()
        if t in by_id
        and t not in protected
        and pending.get(t) == 0
        and not limits.big_enough(by_id[t], n)
    )
    for _, t in small[:max_changes]:
        applied.append(Change(t, current[t], pending.pop(t)))
        working[t] = 0

    def state(steps: Mapping[int, int]) -> tuple[Decimal, Decimal]:
        return _overrun(steps, by_id, limits), _profit(steps, by_id)

    while pending and len(applied) < max_changes:
        base_over, base_profit = state(working)
        best: tuple[Decimal, Decimal, tuple[int, ...]] | None = None
        moves: list[tuple[int, ...]] = [(t,) for t in sorted(pending)]
        if max_changes - len(applied) >= 2:
            moves += [(a, b) for a in sorted(pending) for b in sorted(pending) if a < b]
        for move in moves:
            trial = {**working, **{t: pending[t] for t in move}}
            over, profit = state(trial)
            if over > base_over or (over == base_over and profit <= base_profit):
                continue  # no better
            # Less overrun first, then more profit per change. Singles are tried first
            # and only a strictly better move replaces the best, so they win ties.
            key = (base_over - over, (profit - base_profit) / len(move), move)
            if best is None or key[:2] > best[:2]:
                best = key
        if best is None:
            break
        for t in best[2]:
            applied.append(Change(t, current.get(t, 0), pending.pop(t)))
            working[t] = applied[-1].after
    steps = {t: n for t, n in working.items() if n > 0 and t in by_id}
    return _total(candidates, steps, {}, limits), tuple(applied)


def _profit(steps: Mapping[int, int], by_id: Mapping[int, Candidate]) -> Decimal:
    return sum((by_id[t].profit * n for t, n in steps.items() if t in by_id), Decimal(0))


def _overrun(steps: Mapping[int, int], by_id: Mapping[int, Candidate], limits: Limits) -> Decimal:
    """How far over its limits an allocation is: the sum of each resource's overrun share."""
    use: dict[str, Decimal] = {}
    for t, n in steps.items():
        c = by_id.get(t)
        if c is None:
            continue
        for kind in c.work:
            use[str(kind)] = use.get(str(kind), Decimal(0)) + limits.use(c, kind, n)
        use["capital"] = use.get("capital", Decimal(0)) + c.capital * n
        item_cap = limits.capital * limits.max_item_share
        if c.capital * n > item_cap:
            use[f"item {t}"] = c.capital * n - item_cap
    over = Decimal(0)
    for resource, amount in use.items():
        if resource.startswith("item "):
            over += amount / limits.capital if limits.capital else amount
            continue
        have = limits.capital if resource == "capital" else limits.capacity(SlotKind(resource))
        if amount > have:
            over += (amount - have) / have if have else amount
    return over
