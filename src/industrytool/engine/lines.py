"""Group items into production lines that share their components and reactions.

A line is a handful of items fed by mostly the same intermediates, so one
weekly routine (a few reactions, some components, then the items) runs it.
Lines are grown greedily: start from a strong item (the seed), then keep
adding the item that brings the most profit per new intermediate it needs,
as long as it needs only a few new ones and the ISK allows.

Each candidate is taken at its full weekly size (what its market takes), so
a line's numbers are a first estimate; the caller checks the chosen lines
with the real planner and scheduler.

Pure: plain numbers in, plain numbers out.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class LineCandidate:
    type_id: int
    profit: Decimal  # per cycle, at its weekly size
    capital: Decimal  # ISK tied up at that size
    intermediates: frozenset[int]  # components and reactions it needs built


@dataclass(frozen=True)
class Line:
    items: tuple[int, ...]  # the seed first, then in the order they joined
    intermediates: frozenset[int]  # everything the line builds along the way
    profit: Decimal
    capital: Decimal


@dataclass(frozen=True)
class LineRules:
    capital: Decimal  # most ISK one line may tie up
    max_items: int = 8
    max_new: int = 2  # most new intermediates an item may bring to a line
    seeds: int = 40  # lines are grown from this many of the most profitable items
    count: int = 6  # lines returned
    overlap: Decimal = Decimal("0.5")  # most of a line's items another line may share


def grow_lines(
    candidates: Sequence[LineCandidate],
    rules: LineRules,
    made: Collection[int] = frozenset(),
    taken: Collection[int] = frozenset(),
) -> list[Line]:
    """The best distinct lines, most profitable first.

    ``made``: intermediates already built by other lines, which cost a new
    item nothing. ``taken``: items already in other lines, left out.
    """
    pool = [c for c in candidates if c.profit > 0 and c.type_id not in taken]
    seeds = sorted(pool, key=lambda c: (-c.profit, c.type_id))[: rules.seeds]
    grown = [_grow(seed, pool, rules, frozenset(made)) for seed in seeds]
    lines = sorted((g for g in grown if g is not None), key=lambda g: (-g.profit, g.items))
    kept: list[Line] = []
    for line in lines:
        if all(_shared(line, k) <= rules.overlap for k in kept):
            kept.append(line)
        if len(kept) == rules.count:
            break
    return kept


def _grow(
    seed: LineCandidate, pool: Sequence[LineCandidate], rules: LineRules, made: frozenset[int]
) -> Line | None:
    if seed.capital > rules.capital:
        return None
    items = [seed]
    built = set(seed.intermediates)
    capital = seed.capital
    while len(items) < rules.max_items:
        best: tuple[Decimal, int, LineCandidate] | None = None
        chosen = {i.type_id for i in items}
        for c in pool:
            if c.type_id in chosen or capital + c.capital > rules.capital:
                continue
            new = len(c.intermediates - built - made)
            if new > rules.max_new:
                continue
            score = c.profit / (1 + new)
            if best is None or (score, -c.type_id) > (best[0], -best[1]):
                best = (score, c.type_id, c)
        if best is None:
            break
        items.append(best[2])
        built |= best[2].intermediates
        capital += best[2].capital
    return Line(
        items=tuple(i.type_id for i in items),
        intermediates=frozenset(built),
        profit=sum((i.profit for i in items), Decimal(0)),
        capital=capital,
    )


def _shared(a: Line, b: Line) -> Decimal:
    """Share of ``a``'s items that are also in ``b``."""
    return Decimal(len(set(a.items) & set(b.items))) / len(a.items)
