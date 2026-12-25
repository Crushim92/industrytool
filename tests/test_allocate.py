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


# -- limited changes -------------------------------------------------------------------


def test_no_more_changes_than_allowed() -> None:
    from industrytool.engine.allocate import limited_changes

    items = [cand(t, 10 * t, m=1) for t in (1, 2, 3, 4)]
    current = {1: 2}
    target = {2: 1, 3: 1, 4: 1}
    result, changes = limited_changes(current, target, items, limits(m=10), max_changes=2)
    # The two best adds: items 4 and 3 (dropping item 1 would lose profit with room to spare).
    assert {(c.type_id, c.before, c.after) for c in changes} == {(4, 0, 1), (3, 0, 1)}
    assert result.steps == {1: 2, 3: 1, 4: 1}


def test_a_drop_makes_room_for_an_add() -> None:
    from industrytool.engine.allocate import limited_changes

    # One slot-week (7 days); the current item fills it. Swapping in the better item takes
    # a drop and an add together.
    items = [cand(1, 10, m=7), cand(2, 50, m=7)]
    result, changes = limited_changes({1: 1}, {2: 1}, items, limits(m=1), max_changes=3)
    assert {(c.type_id, c.after) for c in changes} == {(1, 0), (2, 1)}
    assert result.steps == {2: 1}


def test_fixing_an_overrun_comes_first() -> None:
    from industrytool.engine.allocate import limited_changes

    # The ISK limit was lowered: the current plan ties up 3,000 of 1,000 allowed.
    items = [cand(1, 100, isk=1000), cand(2, 90, isk=1000)]
    result, changes = limited_changes(
        {1: 2, 2: 1}, {1: 1}, items, limits(m=1, isk=1000), max_changes=1
    )
    assert len(changes) == 1 and changes[0].after < changes[0].before
    assert result.capital < 3000


def test_items_no_longer_candidates_can_only_be_dropped() -> None:
    from industrytool.engine.allocate import limited_changes

    items = [cand(1, 10, m=1)]
    result, changes = limited_changes({99: 5}, {1: 3}, items, limits(m=1), max_changes=5)
    assert {(c.type_id, c.after) for c in changes} == {(1, 3)}  # dropping 99 gains nothing
    assert result.steps == {1: 3}  # 99 has no numbers, so it isn't in the totals


# -- logins -------------------------------------------------------------------------


def weekly_reactions(r: int) -> Limits:
    return Limits({R: r}, WEEK, D(10**12), logins={R: WEEK})


def test_a_job_holds_its_slot_until_the_next_login() -> None:
    lim = weekly_reactions(1)
    assert lim.held(R, DAY) == WEEK  # a day's reaction keeps the slot all week
    assert lim.held(R, 8 * DAY) == 2 * WEEK
    assert lim.held(M, DAY) == DAY  # no logins for manufacturing: as is


def test_small_items_lose_to_one_that_fills_the_week() -> None:
    # Two reaction slots, logins weekly. Item 1 sells 1 step (1 day) and makes 60;
    # item 2 makes 40 a day-step and sells 7. Per slot-day item 1 looks better (60
    # vs 40), but its day holds a slot for the week: 60 a slot-week against 280.
    items = [cand(1, 60, r=1, max_steps=1), cand(2, 40, r=1, max_steps=7)]
    result = allocate(items, weekly_reactions(1))
    assert result.steps == {2: 7}
    assert result.work[R] == WEEK
    # With a second slot, both fit: each holds one for the week.
    result = allocate(items, weekly_reactions(2))
    assert result.steps == {1: 1, 2: 7}
    assert result.work[R] == 2 * WEEK


def test_steps_fill_whole_logins_only() -> None:
    # 3 slots a week; one step is 2 days. 3 slot-weeks hold 10 steps (20 days),
    # since 11 would need 22 days: a fourth week.
    result = allocate([cand(1, 10, r=2)], weekly_reactions(3))
    assert result.steps == {1: 10}
    assert result.limited_by == {1: "reaction"}


def test_a_preference_reorders_but_keeps_profit() -> None:
    # Room for one of the two; 2 is a little better, but 1 is preferred twice over.
    items = [cand(1, 90, m=7), cand(2, 100, m=7)]
    assert set(allocate(items, limits(m=1)).steps) == {2}
    chosen = allocate(items, limits(m=1), {1: D(2)})
    assert set(chosen.steps) == {1} and chosen.profit == 90


# -- least profit per item ------------------------------------------------------------


def at_least(profit: int, m: int = 0, isk: int = 10**12) -> Limits:
    return Limits({M: m}, WEEK, D(isk), min_profit=D(profit))


def test_an_item_whose_whole_market_makes_too_little_is_left_out() -> None:
    # Item 1 is the best per slot-day but its market makes only 50 a cycle.
    items = [cand(1, 10, m=1, max_steps=5), cand(2, 9, m=1)]  # item 2 fills the week: 63
    assert allocate(items, at_least(0, m=1)).steps == {1: 5, 2: 2}
    assert allocate(items, at_least(60, m=1)).steps == {2: 7}


def test_an_item_cut_short_below_the_minimum_gives_way_to_bigger_ones() -> None:
    # ISK for 10 steps. Item 1 ranks first and takes 8; item 2 gets the 2 left,
    # making 18: under 50, so it's dropped and item 3 fills the gap instead.
    items = [
        cand(1, 10, isk=100, max_steps=8),
        cand(2, 9, isk=100),
        cand(3, 8, isk=100, max_steps=2),
    ]
    assert allocate(items, at_least(0, isk=1000)).steps == {1: 8, 2: 2}
    assert allocate(items, at_least(50, isk=1000)).steps == {1: 8}
    # Item 3 alone (16) is too small too; with a lower minimum it fits in.
    assert allocate(items[::2], at_least(15, isk=1000)).steps == {1: 8, 3: 2}


def test_shrinking_drops_items_cut_below_the_minimum() -> None:
    from industrytool.engine.allocate import _total

    items = [cand(1, 10, m=1), cand(2, 10, m=1)]
    allocation = _total(items, {1: 20, 2: 8}, {})
    assert shrink(allocation, items, D("0.5"), at_least(50, m=4)).steps == {1: 10}
    assert shrink(allocation, items, D("0.5")).steps == {1: 10, 2: 4}


def test_small_items_in_the_running_plan_are_dropped_first() -> None:
    from industrytool.engine.allocate import limited_changes

    items = [cand(t, 10, m=1) for t in (1, 2, 3, 4)]
    # Items 1 and 2 make 10 and 20 a cycle, under the minimum of 50; the target drops
    # them and adds item 4. One change: the smallest goes first.
    current, target = {1: 1, 2: 2, 3: 6}, {3: 6, 4: 6}
    result, changes = limited_changes(current, target, items, at_least(50, m=10), max_changes=1)
    assert [(c.type_id, c.after) for c in changes] == [(1, 0)]
    assert result.steps == {2: 2, 3: 6}
    # With room for three: both small ones go, then the add.
    _, changes = limited_changes(current, target, items, at_least(50, m=10), max_changes=3)
    assert [(c.type_id, c.after) for c in changes] == [(1, 0), (2, 0), (4, 6)]
    # An item built less for now on purpose isn't dropped for being small.
    _, changes = limited_changes(
        current, target, items, at_least(50, m=10), max_changes=3, protected={1}
    )
    assert (1, 0) not in [(c.type_id, c.after) for c in changes]


# -- jobs that each hold a slot -------------------------------------------------------


def daily_builds(m: int) -> Limits:
    return Limits({M: m}, WEEK, D(10**12), logins={M: DAY})


def test_each_copys_build_holds_its_slot_until_the_next_login() -> None:
    from dataclasses import replace

    two_hours = D(7200)
    packed = Candidate(1, 1, D(10), {M: two_hours}, D(0), 1000)
    own_jobs = replace(packed, job={M: two_hours})
    lim = daily_builds(1)  # one slot, built at a daily login: 7 slot-days a week
    # Packed back to back, 2-hour builds fill the week 84 times over; as one job each,
    # a daily login starts one a day.
    assert allocate([packed], lim).steps == {1: 84}
    assert allocate([own_jobs], lim).steps == {1: 7}
    assert lim.use(own_jobs, M, 3) == 3 * DAY
    # Part of the work packed (components), part one job per step.
    mixed = replace(own_jobs, work={M: two_hours + D(3600)})
    assert lim.use(mixed, M, 24) == 24 * DAY + DAY  # 24 hours of components: one day


def test_long_builds_beat_short_ones_when_logins_are_daily() -> None:
    from dataclasses import replace

    # Same profit per build hour; the short builds waste most of each day's slot.
    short = replace(Candidate(1, 1, D(2), {M: D(7200)}, D(0), 1000), job={M: D(7200)})
    long = replace(Candidate(2, 1, D(24), {M: DAY}, D(0), 1000), job={M: DAY})
    assert allocate([short, long], daily_builds(1)).steps == {2: 7}


# -- choosing among an item's options (decryptors) ------------------------------------


def test_a_longer_build_beats_more_profit_per_unit_when_logins_are_daily() -> None:
    from dataclasses import replace

    from industrytool.engine.allocate import best_variants

    # One item, two decryptors: 10-run copies (2-hour builds, 10 profit a copy) or
    # 19-run copies (4-hour builds, 17 a copy: less per unit).
    ten = replace(Candidate(1, 10, D(10), {M: D(7200)}, D(0), 100), job={M: D(7200)})
    nineteen = replace(Candidate(1, 19, D(17), {M: D(14400)}, D(0), 53), job={M: D(14400)})
    # Built at a daily login, each copy holds its slot a day either way: 17 beats 10.
    assert best_variants([[ten, nineteen]], daily_builds(1)) == [1]
    # Started whenever a slot frees, slot time is what it is: 10 per 2 hours wins.
    anytime = Limits({M: 1}, WEEK, D(10**12))
    assert best_variants([[ten, nineteen]], anytime) == [0]


def test_an_option_too_small_for_the_minimum_loses() -> None:
    from industrytool.engine.allocate import best_variants

    big, small = cand(1, 10, m=1, max_steps=10), cand(1, 50, m=1, max_steps=1)
    assert best_variants([[small, big]], at_least(0, m=1)) == [0]
    assert best_variants([[small, big]], at_least(60, m=1)) == [1]  # 50 a cycle < 60


def test_an_option_whose_one_step_is_over_the_item_cap_loses() -> None:
    from industrytool.engine.allocate import best_variants

    # A ship: one 10-run copy ties up 1000, over the 500 an item may use; a 1-run copy
    # ties up 100. The big copy makes more per step, but can't be built at all.
    ten = cand(1, 100, m=1, isk=1000, max_steps=2)
    one = cand(1, 9, m=1, isk=100, max_steps=20)
    assert best_variants([[ten, one]], limits(m=10, isk=1000, share="0.5")) == [1]
    assert best_variants([[ten, one]], limits(m=10, isk=10**6, share="0.5")) == [0]
