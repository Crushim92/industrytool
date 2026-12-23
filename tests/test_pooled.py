"""Pooled costing: shared inputs planned once, as in a real build.

    SHIP  <- 1 x COMP_A, 1 x COMP_B         (owned original, ME 0, no bonuses)
    COMP_A <- 10 x COMPOSITE
    COMP_B <- 10 x COMPOSITE
    COMPOSITE (reaction, 200 per run) <- 100 x GOO

The build tree reacts once for each component (2 runs, 400 made, 20 used);
pooled, one run makes enough for both.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal as D

from industrytool.config import load_game_constants
from industrytool.engine.build import (
    BlueprintAccess,
    BuildContext,
    BuildPlan,
    Decision,
    Recipe,
    TreeBuilder,
    surplus_value,
)
from industrytool.engine.pooled import PooledCost, needs_pooling, pooled_cost
from industrytool.engine.types import (
    Activity,
    ActivitySpec,
    Facility,
    Item,
    Material,
    Product,
    Skills,
)

GAME = load_game_constants()
SHIP, COMP_A, COMP_B, COMPOSITE, GOO, MINERAL = range(1, 7)
ITEMS = {t: Item(t, n, 1, 1, D(1)) for t, n in [
    (SHIP, "Ship"), (COMP_A, "Comp A"), (COMP_B, "Comp B"),
    (COMPOSITE, "Composite"), (GOO, "Goo"), (MINERAL, "Mineral"),
]}  # fmt: skip


def _recipe(
    bp: int, activity: Activity, product: int, units: int, *mats: tuple[int, int]
) -> Recipe:
    spec = ActivitySpec(3600, tuple(Material(t, q) for t, q in mats), (Product(product, units),))
    return Recipe(bp, activity, spec, units)


RECIPES = {
    SHIP: _recipe(101, Activity.MANUFACTURING, SHIP, 1, (COMP_A, 1), (COMP_B, 1)),
    COMP_A: _recipe(102, Activity.MANUFACTURING, COMP_A, 1, (COMPOSITE, 10), (MINERAL, 5)),
    COMP_B: _recipe(103, Activity.MANUFACTURING, COMP_B, 1, (COMPOSITE, 10), (MINERAL, 5)),
    COMPOSITE: _recipe(104, Activity.REACTION, COMPOSITE, 200, (GOO, 100)),
}
NO_FEES = Facility("site", (), D(0), {})


def context(
    buy: Mapping[int, D],
    *,
    build_all: bool = False,
    force: Mapping[int, Decision] | None = None,
) -> BuildContext:
    return BuildContext(
        items=ITEMS.get,
        recipe=RECIPES.get,
        blueprint_access=lambda bp: BlueprintAccess(0, 0),
        facility=lambda activity, item: NO_FEES,
        skills=Skills({}),
        buy_price=buy,
        adjusted_price={},
        constants=GAME,
        build_all=build_all,
        force=force or {},
    )


def cost(ctx: BuildContext) -> tuple[BuildPlan, PooledCost]:
    tree = TreeBuilder(ctx).plan(SHIP, 1)
    assert tree is not None
    pooled = pooled_cost(ctx, tree, SHIP)
    assert pooled is not None
    return tree, pooled


def test_shared_reaction_is_run_once() -> None:
    prices = {GOO: D(1), MINERAL: D(1), COMPOSITE: D(1000), COMP_A: D(10**6), COMP_B: D(10**6)}
    tree, pooled = cost(context(prices))
    assert needs_pooling(tree, None)
    assert tree.cost == 2 * (100 + 5)  # two reactions, one per component
    steps = {s.item.type_id: s for s in pooled.plan.steps}
    assert steps[COMPOSITE].runs_per_job == (1,)
    assert (steps[COMPOSITE].needed, steps[COMPOSITE].built) == (20, 200)
    assert {x.item.type_id: x.quantity for x in pooled.plan.purchases} == {GOO: 100, MINERAL: 10}
    assert pooled.cost == 100 + 10
    assert pooled.leftover_value == 180 * 1000  # surplus is reported, not credited
    assert pooled.built == {COMP_A, COMP_B, COMPOSITE}


def test_pooling_turns_a_buy_into_a_build() -> None:
    # One component alone: a 200-unit reaction (100 ISK) vs buying 10 for 60 -> buy.
    # Pooled: 100 ISK vs buying 20 for 120 -> build.
    prices = {GOO: D(1), MINERAL: D(1), COMPOSITE: D(6), COMP_A: D(10**6), COMP_B: D(10**6)}
    tree, pooled = cost(context(prices))
    comp_a = tree.inputs[0].plan
    assert comp_a is not None
    composite = comp_a.inputs[0]
    assert composite.decision == Decision.BUY
    assert needs_pooling(tree, None)  # bought in two branches: together maybe worth a job
    assert COMPOSITE in pooled.built
    assert tree.cost is not None and pooled.cost == 100 + 10 < tree.cost


def test_buys_when_the_pooled_build_is_dearer() -> None:
    # One pooled reaction (100 goo at 2 = 200) vs buying the 20 needed at 5 = 100: buy.
    prices = {GOO: D(2), MINERAL: D(1), COMPOSITE: D(5), COMP_A: D(10**6), COMP_B: D(10**6)}
    _, pooled = cost(context(prices))
    assert COMPOSITE not in pooled.built
    assert pooled.cost == 20 * 5 + 10
    # A tie is bought too: 100 goo at 1 = 100 vs 20 at 5 = 100.
    _, pooled = cost(context({**prices, GOO: D(1)}))
    assert COMPOSITE not in pooled.built and pooled.cost == 110


def test_forced_choices_and_build_all_are_kept() -> None:
    prices = {GOO: D(5), MINERAL: D(1), COMPOSITE: D(1), COMP_A: D(10**6), COMP_B: D(10**6)}
    _, pooled = cost(context(prices, build_all=True))
    assert COMPOSITE in pooled.built  # dearer, but build everything
    _, pooled = cost(context(prices, force={COMPOSITE: Decision.BUILD}))
    assert COMPOSITE in pooled.built
    cheap = {**prices, GOO: D(0)}
    _, pooled = cost(context(cheap, force={COMPOSITE: Decision.BUY}))
    assert COMPOSITE not in pooled.built


def test_no_pooling_needed_without_shared_inputs() -> None:
    recipes = {**RECIPES, SHIP: _recipe(101, Activity.MANUFACTURING, SHIP, 1, (COMP_A, 1))}
    ctx = context({GOO: D(1), MINERAL: D(1), COMPOSITE: D(1000), COMP_A: D(10**6)})
    ctx = BuildContext(**{**ctx.__dict__, "recipe": recipes.get})
    tree = TreeBuilder(ctx).plan(SHIP, 1)
    assert tree is not None and not needs_pooling(tree, None)
    pooled = pooled_cost(ctx, tree, SHIP)
    assert pooled is not None and pooled.cost == tree.cost
    # The table reads the tree's surplus when pooling is skipped: it must agree.
    assert surplus_value(tree) == pooled.leftover_value == 190 * 1000


def test_tree_surplus_counts_each_branch() -> None:
    prices = {GOO: D(1), MINERAL: D(1), COMPOSITE: D(1000), COMP_A: D(10**6), COMP_B: D(10**6)}
    tree, pooled = cost(context(prices))
    assert surplus_value(tree) == 2 * 190 * 1000  # a reaction per component
    assert pooled.leftover_value == 180 * 1000  # pooled: one reaction for both


def test_a_bought_input_that_could_share_a_built_job_is_pooled() -> None:
    # SHIP needs 10 composite (built: buying is dear) and a COMP_A, which is made
    # from 10 composite too. Alone, COMP_A's own reaction makes it dearer than
    # buying (105 vs 60); sharing the ship's reaction run, it costs 5 minerals.
    recipes = {
        **RECIPES,
        SHIP: _recipe(101, Activity.MANUFACTURING, SHIP, 1, (COMPOSITE, 10), (COMP_A, 1)),
    }
    prices = {GOO: D(1), MINERAL: D(1), COMPOSITE: D(1000), COMP_A: D(60)}
    ctx = context(prices)
    ctx = BuildContext(**{**ctx.__dict__, "recipe": recipes.get})
    tree = TreeBuilder(ctx).plan(SHIP, 1)
    assert tree is not None
    assert [n.decision for n in tree.inputs] == [Decision.BUILD, Decision.BUY]
    assert needs_pooling(tree, None)
    pooled = pooled_cost(ctx, tree, SHIP)
    assert pooled is not None and COMP_A in pooled.built
    assert tree.cost == 100 + 60 and pooled.cost == 100 + 5
