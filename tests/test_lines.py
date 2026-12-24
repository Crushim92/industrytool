"""Production lines: intermediates from recipes (catalog.lines) and growing lines (engine.lines)."""

from __future__ import annotations

from decimal import Decimal as D
from types import SimpleNamespace
from typing import cast

from industrytool.catalog.lines import Intermediates
from industrytool.catalog.static import StaticData
from industrytool.engine.lines import LineCandidate, LineRules, grow_lines
from industrytool.engine.types import Activity

# A T2 ship: T1 hull + a component; the component needs a composite reaction,
# which needs an intermediate reaction from moon goo and a fuel block.
SHIP, HULL, COMPONENT, COMPOSITE, INTERMEDIATE, GOO, FUEL, MINERAL = range(1, 9)
GROUPS = {
    SHIP: "Interceptor",
    HULL: "Frigate",
    COMPONENT: "Construction Components",
    COMPOSITE: "Composite",
    INTERMEDIATE: "Intermediate Materials",
    GOO: "Moon Materials",
    FUEL: "Fuel Block",
    MINERAL: "Mineral",
}
RECIPES = {  # product -> (activity, materials)
    SHIP: (Activity.MANUFACTURING, (HULL, COMPONENT, MINERAL)),
    HULL: (Activity.MANUFACTURING, (MINERAL,)),
    COMPONENT: (Activity.MANUFACTURING, (COMPOSITE,)),
    COMPOSITE: (Activity.REACTION, (INTERMEDIATE, FUEL)),
    INTERMEDIATE: (Activity.REACTION, (GOO, FUEL)),
    FUEL: (Activity.MANUFACTURING, (MINERAL,)),
}


def static() -> StaticData:
    def material(t: int) -> SimpleNamespace:
        return SimpleNamespace(type_id=t, quantity=1)

    blueprints = {
        100 + t: SimpleNamespace(
            activities={activity: SimpleNamespace(materials=[material(m) for m in mats])}
        )
        for t, (activity, mats) in RECIPES.items()
    }
    return cast(
        StaticData,
        SimpleNamespace(
            producers={t: (100 + t, activity) for t, (activity, _) in RECIPES.items()},
            blueprints=blueprints,
            types={t: SimpleNamespace(group_name=g) for t, g in GROUPS.items()},
        ),
    )


def test_a_line_builds_components_and_reactions_only() -> None:
    found = Intermediates(static())
    # Not the hull or fuel block (bought, or the usual build-or-buy), nor raw inputs.
    assert found.made_for(SHIP) == {COMPONENT, COMPOSITE, INTERMEDIATE}
    assert found.made_for(COMPOSITE) == {INTERMEDIATE}
    assert found.made_for(GOO) == frozenset()
    assert found.is_reaction(COMPOSITE) and not found.is_reaction(COMPONENT)


def test_composites_only_buys_the_intermediate_materials() -> None:
    found = Intermediates(static(), composites_only=True)
    assert found.made_for(SHIP) == {COMPONENT, COMPOSITE}
    assert found.bought_for(SHIP) == {INTERMEDIATE, FUEL}


def test_a_line_buys_its_fuel_blocks() -> None:
    """Built, they'd be a job ahead of the weekly reactions, holding them a week."""
    found = Intermediates(static())
    assert found.bought_for(SHIP) == {FUEL}
    assert found.bought_for(HULL) == frozenset()


# -- growing lines --------------------------------------------------------------------


def cand(type_id: int, profit: int, *needs: int, capital: int = 0) -> LineCandidate:
    return LineCandidate(type_id, D(profit), D(capital), frozenset(needs))


def test_items_join_the_line_that_already_makes_their_inputs() -> None:
    items = [
        cand(1, 100, 10, 11, 12),  # the seed
        cand(2, 50, 10, 11),  # needs nothing new
        cand(3, 60, 10, 20, 21, 22),  # three new intermediates: too many
        cand(4, 40, 12, 13),  # one new
    ]
    (line, *_) = grow_lines(items, LineRules(capital=D(10**9), seeds=1))
    assert line.items == (1, 2, 4)
    assert line.intermediates == {10, 11, 12, 13}
    assert line.profit == 190


def test_fewer_new_intermediates_beat_a_little_more_profit() -> None:
    # Item 2 makes 30 with nothing new (30 per new + 1); item 3 makes 50 but needs
    # two new (50 / 3 < 30), so 2 joins first; with max_items 2 that's the line.
    items = [cand(1, 100, 10), cand(2, 30, 10), cand(3, 50, 10, 20, 21)]
    (line,) = grow_lines(items, LineRules(capital=D(10**9), max_items=2, seeds=1))
    assert line.items == (1, 2)


def test_lines_respect_the_isk_and_differ_from_each_other() -> None:
    items = [
        cand(1, 100, 10, capital=60),
        cand(2, 90, 10, capital=60),  # can't join 1: 120 ISK > 100
        cand(3, 10, 10, capital=30),
    ]
    lines = grow_lines(items, LineRules(capital=D(100)))
    assert [line.items for line in lines] == [(1, 3), (2, 3)]
    # With overlap 0.4 the second line (half shared) is dropped.
    lines = grow_lines(items, LineRules(capital=D(100), overlap=D("0.4")))
    assert [line.items for line in lines] == [(1, 3)]


def test_other_lines_intermediates_and_items() -> None:
    items = [cand(1, 100, 10), cand(2, 50, 20, 21, 22)]
    rules = LineRules(capital=D(10**9), seeds=1)
    # Item 2 needs three new intermediates, unless another line makes them already.
    assert grow_lines(items, rules)[0].items == (1,)
    assert grow_lines(items, rules, made={20, 21})[0].items == (1, 2)
    # Items in other lines are left out.
    assert grow_lines(items, rules, taken={1})[0].items == (2,)
