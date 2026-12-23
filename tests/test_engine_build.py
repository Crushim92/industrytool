"""Build tree: build-or-buy decisions, flags, and profit evaluation."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal as D

from industrytool.config import load_game_constants
from industrytool.engine.build import (
    BlueprintAccess,
    BuildContext,
    Decision,
    Flag,
    Recipe,
    TreeBuilder,
)
from industrytool.engine.evaluate import MarketSettings, evaluate
from industrytool.engine.types import (
    Activity,
    ActivitySpec,
    Bonus,
    Facility,
    Item,
    Kind,
    Material,
    Product,
    Skills,
)

GAME = load_game_constants()

PRODUCT, PART, MINERAL, OTHER, GAS, REACTED = 1, 2, 3, 4, 5, 6
ITEMS = {
    PRODUCT: Item(PRODUCT, "Product", 10, 7, D("5")),
    PART: Item(PART, "Part", 11, 17, D("1")),
    MINERAL: Item(MINERAL, "Mineral", 18, 4, D("0.01")),
    OTHER: Item(OTHER, "Other", 18, 4, D("0.01")),
    GAS: Item(GAS, "Gas", 711, 4, D("1")),
    REACTED: Item(REACTED, "Reacted", 429, 4, D("1")),
}
RECIPES = {
    PRODUCT: Recipe(
        100,
        Activity.MANUFACTURING,
        ActivitySpec(3600, (Material(PART, 10), Material(OTHER, 5)), (Product(PRODUCT, 1),)),
        1,
    ),
    PART: Recipe(
        101,
        Activity.MANUFACTURING,
        ActivitySpec(600, (Material(MINERAL, 100),), (Product(PART, 1),)),
        1,
    ),
    REACTED: Recipe(
        102,
        Activity.REACTION,
        ActivitySpec(10800, (Material(GAS, 100),), (Product(REACTED, 200),)),
        200,
    ),
}
NO_INDEX = Facility("station", (), D(0), {})
OWNED = BlueprintAccess(10, 20)


def context(
    buy: Mapping[int, D],
    *,
    facility: Facility = NO_INDEX,
    force: Mapping[int, Decision] | None = None,
    recipes: Mapping[int, Recipe] = RECIPES,
    access: BlueprintAccess | None = OWNED,
    build_components: bool = True,
    build_all: bool = False,
) -> BuildContext:
    return BuildContext(
        items=ITEMS.get,
        recipe=recipes.get,
        blueprint_access=lambda bp: access,
        facility=lambda activity, item: facility,
        skills=Skills({}),
        buy_price=buy,
        adjusted_price={MINERAL: D(1), OTHER: D(1), PART: D(100), GAS: D(1)},
        constants=GAME,
        build_components=build_components,
        build_all=build_all,
        force=force or {},
    )


def test_buys_component_when_cheaper() -> None:
    # Part: 90 minerals (ME10) x 1 ISK = 90 ISK to build, 50 to buy
    builder = TreeBuilder(context({PART: D(50), MINERAL: D(1), OTHER: D(2)}))
    plan = builder.plan(PRODUCT, 1)
    assert plan is not None
    part = plan.inputs[0]
    assert part.item.type_id == PART and part.quantity == 9  # 10 x 0.9
    assert part.decision == Decision.BUY and part.cost == D(450)
    assert part.plan is not None and part.plan.cost is not None  # build option still shown
    assert plan.cost == D(450) + D(5 * 2) + plan.job.total


def test_builds_component_when_cheaper() -> None:
    builder = TreeBuilder(context({PART: D(500), MINERAL: D(1), OTHER: D(2)}))
    plan = builder.plan(PRODUCT, 1)
    assert plan is not None
    part = plan.inputs[0]
    assert part.decision == Decision.BUILD
    assert part.plan is not None
    assert part.plan.runs == 9 and part.plan.inputs[0].quantity == 810  # 9 runs x 100 x 0.9


def test_force_buy_and_force_build() -> None:
    prices = {PART: D(500), MINERAL: D(1), OTHER: D(2)}
    plan = TreeBuilder(context(prices, force={PART: Decision.BUY})).plan(PRODUCT, 1)
    assert plan is not None and plan.inputs[0].decision == Decision.BUY
    cheap = {PART: D(1), MINERAL: D(1), OTHER: D(2)}
    plan = TreeBuilder(context(cheap, force={PART: Decision.BUILD})).plan(PRODUCT, 1)
    assert plan is not None and plan.inputs[0].decision == Decision.BUILD


def test_missing_price_makes_cost_unknown_and_flags_it() -> None:
    plan = TreeBuilder(context({PART: D(50), MINERAL: D(1)})).plan(PRODUCT, 1)  # OTHER unpriced
    assert plan is not None
    assert plan.cost is None
    assert Flag.INCOMPLETE in plan.flags
    assert Flag.NO_BUY_PRICE in plan.inputs[1].flags


def test_unpriced_component_is_built_when_possible() -> None:
    plan = TreeBuilder(context({MINERAL: D(1), OTHER: D(2)})).plan(PRODUCT, 1)
    assert plan is not None and plan.inputs[0].decision == Decision.BUILD
    assert plan.cost is not None


def test_reaction_ignores_me_and_uses_rig() -> None:
    rig = Bonus(Activity.REACTION, Kind.MATERIAL, D("0.976"), "rig", frozenset({429}))
    facility = Facility("tatara", (rig,), D(0), {})
    builder = TreeBuilder(context({GAS: D(1)}, facility=facility))
    plan = builder.plan(REACTED, 3)
    assert plan is not None and plan.me == 0  # reactions have no ME
    assert plan.inputs[0].quantity == 293  # ceil(3 x 100 x 0.976 = 292.8)
    assert plan.units_produced == 600


def test_rig_applies_only_to_its_groups() -> None:
    rig = Bonus(Activity.MANUFACTURING, Kind.MATERIAL, D("0.5"), "rig", frozenset({11}))
    facility = Facility("ec", (rig,), D(0), {})
    plan = TreeBuilder(context({MINERAL: D(1), OTHER: D(1)}, facility=facility)).plan(PRODUCT, 1)
    assert plan is not None
    assert plan.inputs[0].quantity == 9  # Product (group 10) gets no rig bonus
    part_plan = plan.inputs[0].plan
    assert part_plan is not None and part_plan.inputs[0].quantity == 405  # 9 x 100 x 0.9 x 0.5


def test_unobtainable_blueprint_is_flagged_not_free() -> None:
    plan = TreeBuilder(context({PART: D(1), OTHER: D(1)}, access=None)).plan(PRODUCT, 1)
    assert plan is not None
    assert plan.cost is None and Flag.NO_BLUEPRINT in plan.flags


def test_recipe_cycle_is_detected() -> None:
    cyclic = dict(RECIPES)
    cyclic[MINERAL] = Recipe(
        103,
        Activity.MANUFACTURING,
        ActivitySpec(1, (Material(PART, 1),), (Product(MINERAL, 1),)),
        1,
    )
    plan = TreeBuilder(context({OTHER: D(1)}, recipes=cyclic)).plan(PRODUCT, 1)
    assert plan is not None  # terminates
    assert plan.cost is None


def test_blueprint_cost_per_run_is_added() -> None:
    access = BlueprintAccess(2, 4, cost_per_run=D(1000), description="invented")
    plan = TreeBuilder(context({PART: D(1), OTHER: D(1)}, access=access)).plan(PRODUCT, 3)
    assert plan is not None and plan.blueprint_cost == D(3000)


def test_evaluate_profit_and_fees() -> None:
    plan = TreeBuilder(context({PART: D(50), OTHER: D(2)})).plan(PRODUCT, 2)
    assert plan is not None and plan.cost is not None
    market = MarketSettings(accounting_level=5, broker_relations_level=5)
    ev = evaluate(plan, ITEMS[PRODUCT], D(10000), market, GAME)
    assert ev.revenue == D(20000)
    assert ev.sales_tax == D(20000) * D("0.03375")
    assert ev.broker_fee == D(20000) * D("0.015")
    assert ev.profit == D(20000) - ev.sales_tax - ev.broker_fee - plan.cost
    assert ev.roi == ev.profit / plan.cost
    assert ev.isk_per_m3 == ev.profit / 10  # 2 units x 5 m3


def test_evaluate_flags_price_outlier_and_missing_price() -> None:
    plan = TreeBuilder(context({PART: D(50), OTHER: D(2)})).plan(PRODUCT, 1)
    assert plan is not None
    ev = evaluate(plan, ITEMS[PRODUCT], D(1000), MarketSettings(), GAME, average_price=D(100))
    assert Flag.PRICE_OUTLIER in ev.flags
    ev = evaluate(plan, ITEMS[PRODUCT], None, MarketSettings(), GAME)
    assert ev.profit is None and Flag.NO_SELL_PRICE in ev.flags


def test_instant_sale_has_no_broker_fee() -> None:
    plan = TreeBuilder(context({PART: D(50), OTHER: D(2)})).plan(PRODUCT, 1)
    assert plan is not None
    ev = evaluate(plan, ITEMS[PRODUCT], D(1000), MarketSettings(sell_with_order=False), GAME)
    assert ev.broker_fee == 0


def test_input_modes() -> None:
    cheap_part = {PART: D(50), MINERAL: D(1), OTHER: D(2)}  # buying the part is cheaper
    built = TreeBuilder(context(cheap_part, build_all=True)).plan(PRODUCT, 1)
    assert built is not None and built.inputs[0].decision == Decision.BUILD
    bought = TreeBuilder(context({**cheap_part, PART: D(500)}, build_components=False))
    plan = bought.plan(PRODUCT, 1)
    assert plan is not None and plan.inputs[0].decision == Decision.BUY  # even though dearer
    forced = TreeBuilder(context(cheap_part, build_all=True, force={PART: Decision.BUY}))
    plan = forced.plan(PRODUCT, 1)
    assert plan is not None and plan.inputs[0].decision == Decision.BUY  # Always buy wins
    blocked = TreeBuilder(context(cheap_part, build_all=True, access=None)).plan(PART, 1)
    assert blocked is not None and Flag.NO_BLUEPRINT in blocked.flags  # no blueprint: no build
