"""Build tree: cost an item from its blueprint, deciding build or buy at each step.

Pure: everything comes in through ``BuildContext``. Callers supply recipes,
blueprint access (owned BPO, invented copy, ...) and prices.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from industrytool.engine.constants import GameConstants
from industrytool.engine.formulas import (
    JobCost,
    estimated_item_value,
    job_cost,
    job_materials,
    job_seconds,
    me_multiplier,
    te_multiplier,
)
from industrytool.engine.types import Activity, ActivitySpec, Facility, Item, Kind, Skills

MAX_DEPTH = 12


class Decision(StrEnum):
    BUILD = "build"
    BUY = "buy"


class Flag(StrEnum):
    """Why a number is missing or should not be trusted."""

    NO_BUY_PRICE = "no buy price"
    NO_SELL_PRICE = "no sell price"
    NO_ADJUSTED_PRICE = "no adjusted price for job cost"
    NO_BLUEPRINT = "blueprint not obtainable"
    NO_FACILITY = "no facility for this activity"
    UNKNOWN_ITEM = "unknown item"
    CYCLE = "recipe cycle"
    TOO_DEEP = "build tree too deep"
    INCOMPLETE = "some inputs have no price"
    PRICE_OUTLIER = "sell price far above average traded price"


@dataclass(frozen=True)
class Recipe:
    """How one item is made: a blueprint's manufacturing or reaction activity."""

    blueprint_type_id: int
    activity: Activity
    spec: ActivitySpec
    units_per_run: int


@dataclass(frozen=True)
class BlueprintAccess:
    """How we get to run a blueprint, and at what ME/TE and cost per run."""

    me: int
    te: int
    cost_per_run: Decimal = Decimal(0)  # e.g. invention cost per BPC run
    description: str = "owned original"
    missing_prices: tuple[int, ...] = ()  # inputs to obtaining it that have no price


@dataclass(frozen=True)
class BuildContext:
    items: Callable[[int], Item | None]
    recipe: Callable[[int], Recipe | None]
    blueprint_access: Callable[[int], BlueprintAccess | None]
    facility: Callable[[Activity, Item], Facility | None]
    skills: Skills
    buy_price: Mapping[int, Decimal]
    adjusted_price: Mapping[int, Decimal]
    constants: GameConstants
    build_components: bool = True  # build an input when cheaper than buying it
    build_all: bool = False  # build every input that can be built, even when dearer
    force: Mapping[int, Decision] = field(default_factory=dict)


@dataclass(frozen=True)
class BuildPlan:
    activity: Activity
    blueprint_type_id: int
    facility: str
    runs: int
    units_produced: int
    me: int
    te: int
    seconds: Decimal  # this job only
    job: JobCost
    blueprint_cost: Decimal
    blueprint_description: str
    inputs: tuple[Node, ...]
    cost: Decimal | None  # None when some input has no cost
    flags: tuple[Flag, ...]

    @property
    def tree_seconds(self) -> Decimal:
        """This job plus every job built below it, if run one after another."""
        below = sum(
            (n.plan.tree_seconds for n in self.inputs if n.decision == Decision.BUILD and n.plan),
            Decimal(0),
        )
        return self.seconds + below


@dataclass(frozen=True)
class Node:
    item: Item
    quantity: int
    decision: Decision
    unit_buy_price: Decimal | None
    buy_cost: Decimal | None
    plan: BuildPlan | None  # present when the item can be built, even if bought
    flags: tuple[Flag, ...] = ()

    @property
    def cost(self) -> Decimal | None:
        if self.decision == Decision.BUILD:
            return self.plan.cost if self.plan else None
        return self.buy_cost


def surplus_value(plan: BuildPlan) -> Decimal:
    """What the tree's jobs make beyond what each built input needs, at buy prices.

    Jobs run in whole runs, so a built input usually comes out above the quantity
    asked for. That surplus is already in the cost; this is its value, for display.
    Items with no buy price count 0, as in the pooled leftover value.
    """
    total = Decimal(0)
    for node in plan.inputs:
        if node.decision != Decision.BUILD or node.plan is None:
            continue
        extra = node.plan.units_produced - node.quantity
        if extra > 0 and node.unit_buy_price is not None:
            total += node.unit_buy_price * extra
        total += surplus_value(node.plan)
    return total


def job_multipliers(
    recipe: Recipe, access: BlueprintAccess, facility: Facility, skills: Skills, item: Item
) -> tuple[Decimal, Decimal, Decimal]:
    """Material, time and job-cost multipliers for running ``recipe`` at ``facility``."""
    if recipe.activity == Activity.REACTION:
        me_mult = te_mult = Decimal(1)  # reactions have no ME/TE
    else:
        me_mult, te_mult = me_multiplier(access.me), te_multiplier(access.te)
    material = me_mult * facility.multiplier(recipe.activity, Kind.MATERIAL, item)
    time = (
        te_mult
        * facility.multiplier(recipe.activity, Kind.TIME, item)
        * skills.time_multiplier(recipe.activity, recipe.spec.skills)
    )
    cost = facility.multiplier(recipe.activity, Kind.COST, item)
    return material, time, cost


def _unknown(type_id: int, quantity: int) -> Node:
    item = Item(type_id, f"type {type_id}", 0, 0, Decimal(0))
    return Node(item, quantity, Decision.BUY, None, None, None, (Flag.UNKNOWN_ITEM,))


class TreeBuilder:
    """Costs nodes, memoising by (type, quantity) within one context."""

    def __init__(self, ctx: BuildContext) -> None:
        self._ctx = ctx
        self._memo: dict[tuple[int, int, bool], Node] = {}

    def node(self, type_id: int, quantity: int, *, top: bool = False) -> Node:
        return self._node(type_id, quantity, top, (), 0)

    def plan(self, type_id: int, runs: int) -> BuildPlan | None:
        """Plan exactly ``runs`` runs of the item's recipe (the top of a tree)."""
        item = self._ctx.items(type_id)
        recipe = self._ctx.recipe(type_id)
        if item is None or recipe is None:
            return None
        return self._plan(item, recipe, runs, (type_id,), 0)

    # -- internals -----------------------------------------------------------

    def _node(
        self, type_id: int, quantity: int, top: bool, path: tuple[int, ...], depth: int
    ) -> Node:
        key = (type_id, quantity, top)
        if key in self._memo:
            return self._memo[key]
        ctx = self._ctx
        item = ctx.items(type_id)
        if item is None:
            return _unknown(type_id, quantity)

        unit_price = ctx.buy_price.get(type_id)
        buy_cost = unit_price * quantity if unit_price is not None else None
        flags: list[Flag] = []
        plan: BuildPlan | None = None
        recipe = ctx.recipe(type_id)
        forced = ctx.force.get(type_id)
        wants_build = top or ((ctx.build_components or ctx.build_all) and forced != Decision.BUY)

        if recipe is not None and (wants_build or forced == Decision.BUILD):
            if type_id in path:
                flags.append(Flag.CYCLE)
            elif depth >= MAX_DEPTH:
                flags.append(Flag.TOO_DEEP)
            else:
                runs = -(-quantity // recipe.units_per_run)
                plan = self._plan(item, recipe, runs, (*path, type_id), depth)

        decision = self._decide(top, forced, plan, buy_cost, build_all=ctx.build_all)
        if decision == Decision.BUY and buy_cost is None:
            flags.append(Flag.NO_BUY_PRICE)
        node = Node(item, quantity, decision, unit_price, buy_cost, plan, tuple(flags))
        self._memo[key] = node
        return node

    @staticmethod
    def _decide(
        top: bool,
        forced: Decision | None,
        plan: BuildPlan | None,
        buy_cost: Decimal | None,
        *,
        build_all: bool = False,
    ) -> Decision:
        buildable = plan is not None and Flag.NO_BLUEPRINT not in plan.flags
        if top:
            return Decision.BUILD
        if forced == Decision.BUILD and buildable:
            return Decision.BUILD
        if forced == Decision.BUY or not buildable or plan is None:
            return Decision.BUY
        if build_all:
            return Decision.BUILD
        if plan.cost is None:
            return Decision.BUY
        if buy_cost is None:
            return Decision.BUILD
        return Decision.BUILD if plan.cost < buy_cost else Decision.BUY

    def _plan(
        self, item: Item, recipe: Recipe, runs: int, path: tuple[int, ...], depth: int
    ) -> BuildPlan:
        ctx = self._ctx
        flags: list[Flag] = []
        access = ctx.blueprint_access(recipe.blueprint_type_id)
        if access is None:
            flags.append(Flag.NO_BLUEPRINT)
            access = BlueprintAccess(me=0, te=0, description="not obtainable")
        facility = ctx.facility(recipe.activity, item)
        if facility is None:
            flags.append(Flag.NO_FACILITY)
            facility = Facility("none", (), Decimal(0), {})

        material_mult, time_mult, cost_mult = job_multipliers(
            recipe, access, facility, ctx.skills, item
        )

        needed = job_materials(recipe.spec.materials, runs, material_mult)
        inputs = tuple(self._node(m.type_id, m.quantity, False, path, depth + 1) for m in needed)
        eiv, missing_adjusted = estimated_item_value(
            recipe.spec.materials, runs, ctx.adjusted_price
        )
        if missing_adjusted:
            flags.append(Flag.NO_ADJUSTED_PRICE)
        if access.missing_prices:
            flags.append(Flag.INCOMPLETE)
        job = job_cost(eiv, recipe.activity, facility, cost_mult, ctx.constants)
        blueprint_cost = access.cost_per_run * runs

        input_costs = [n.cost for n in inputs]
        if any(c is None for c in input_costs) or access.missing_prices:
            if Flag.INCOMPLETE not in flags:
                flags.append(Flag.INCOMPLETE)
            cost: Decimal | None = None
        else:
            cost = sum((c for c in input_costs if c is not None), Decimal(0))
            cost += job.total + blueprint_cost
        if Flag.NO_BLUEPRINT in flags or Flag.NO_FACILITY in flags:
            cost = None

        seconds = job_seconds(recipe.spec.time, runs, time_mult)
        return BuildPlan(
            activity=recipe.activity,
            blueprint_type_id=recipe.blueprint_type_id,
            facility=facility.name,
            runs=runs,
            units_produced=runs * recipe.units_per_run,
            me=0 if recipe.activity == Activity.REACTION else access.me,
            te=0 if recipe.activity == Activity.REACTION else access.te,
            seconds=seconds,
            job=job,
            blueprint_cost=blueprint_cost,
            blueprint_description=access.description,
            inputs=inputs,
            cost=cost,
            flags=tuple(flags),
        )
