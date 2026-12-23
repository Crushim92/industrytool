"""The weekly allocator (engine.allocate), one limit at a time."""

from __future__ import annotations

from decimal import Decimal as D

from industrytool.engine.allocate import (
    Candidate,
    Limits,
    allocate,
    capital_per_step,
    shrink,
)
from industrytool.engine.schedule import SlotKind

M, R, S = SlotKind.MANUFACTURING, SlotKind.REACTION, SlotKind.SCIENCE
DAY = D(86400)
WEEK = 7 * DAY


def cand(
    type_id: int, profit: int, *, m: int = 0, r: int = 0, isk: int = 0, max_steps: int = 10**6
) -> Candidate:
    """A candidate using ``m``/``r`` slot-days and ``isk`` ISK per step."""
    work = {k: D(v) * DAY for k, v in ((M, m), (R, r)) if v}
    return Candidate(type_id, 1, D(profit), work, D(isk), max_steps)


def limits(m: int = 0, r: int = 0, s: int = 0, isk: int = 10**12, share: str = "1") -> Limits:
    return Limits({M: m, R: r, S: s}, WEEK, D(isk), D(share))


def test_fills_slots_best_profit_per_slot_day_first() -> None:
    # One slot for a week (7 slot-days). B makes 30 per slot-day, A 10.
    result = allocate([cand(1, 100, m=10), cand(2, 30, m=1, max_steps=5)], limits(m=1))
    # B fills its market (5 steps, 5 days); A needs 10 days and only 2 are left.
    assert result.steps == {2: 5}
    assert result.limited_by == {2: "market"}
    assert result.profit == 150
    assert result.work[M] == 5 * DAY


def test_slots_stop_an_item() -> None:
    result = allocate([cand(1, 10, m=1)], limits(m=2))  # 14 slot-days
    assert result.steps == {1: 14} and result.limited_by == {1: "manufacturing"}


def test_capital_and_item_share() -> None:
    items = [cand(1, 50, isk=100), cand(2, 40, isk=100)]
    result = allocate(items, limits(m=1, isk=1000, share="0.6"))
    # Item 1 stops at 60% of the ISK (6 steps); item 2 gets the rest (4 steps).
    assert result.steps == {1: 6, 2: 4}
    assert result.limited_by == {1: "item share", 2: "capital"}
    assert result.capital == 1000


def test_skips_losses_missing_slot_kinds_and_empty_markets() -> None:
    items = [cand(1, -5, m=1), cand(2, 50, r=1), cand(3, 50, m=1, max_steps=0), cand(4, 1, m=1)]
    result = allocate(items, limits(m=1))  # no reaction slots
    assert result.steps == {4: 7}


def test_scarce_slots_weigh_more() -> None:
    # Reactions are the bottleneck (1 slot, and both items want lots); manufacturing is
    # plentiful. A makes more per step but uses the scarce reaction slots twice as much.
    a = cand(1, 100, m=1, r=2, max_steps=50)
    b = cand(2, 80, m=5, r=1, max_steps=50)
    result = allocate([a, b], limits(m=100, r=1))
    assert result.steps == {2: 7}  # B first: 7 reaction-days, all of them
    assert result.limited_by == {2: "reaction"}


def test_capital_per_step() -> None:
    assert capital_per_step(D(100), D(3), D(7)) == 100  # sold within the cycle
    assert capital_per_step(D(100), D(10), D(7)) == 200  # two batches out at once
    assert capital_per_step(D(100), D(0), D(7)) == 100


def test_shrink() -> None:
    items = [cand(1, 10, m=1, max_steps=9), cand(2, 10, m=1)]
    full = allocate(items, limits(m=2))  # equal scores: lower type id first
    assert full.steps == {1: 9, 2: 5}
    half = shrink(full, items, D("0.5"))
    assert half.steps == {t: n // 2 for t, n in full.steps.items() if n // 2}
    assert half.profit == sum(10 * n for n in half.steps.values())
