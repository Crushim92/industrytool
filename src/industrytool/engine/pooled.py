"""Pooled cost of building an item: every input planned once, as in a real build.

The build tree (``build.TreeBuilder``) costs each branch on its own. When two
components need the same intermediate, each gets its own jobs, rounded up to
whole runs, so items with shared reactions (capitals, T2 hulls) look dearer
than they are. This module costs the build the way the production planner
plans it: demand for each intermediate is pooled across the tree, runs are
rounded once, materials are rounded per job, and long jobs are split.

The tree still decides build or buy to start with. In "cheapest" mode the
choice is then re-checked on pooled costs: a built input is bought instead
when its pooled cost is not below buying what is needed, and a bought input is
built when its estimated pooled cost is lower. The cheapest plan seen wins.

Everything spent is charged: surplus from the last partial run is waste and is
reported, not credited. Invention is charged as the expected cost per run
(the blueprint's ``cost_per_run``), so profits compare item to item; invented
items are still split into one job per copy, which affects material rounding.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from industrytool.engine.build import (
    BlueprintAccess,
    BuildContext,
    BuildPlan,
    Decision,
    Flag,
    Node,
    job_multipliers,
)
from industrytool.engine.formulas import estimated_item_value, job_cost, job_materials
from industrytool.engine.invention import InventionResult
from industrytool.engine.plan import (
    JobSetup,
    PlanError,
    PlanInputs,
    ProductionPlan,
    plan_production,
    runs_within,
    split_copies,
    split_evenly,
)

MAX_PASSES = 8


@dataclass(frozen=True)
class PooledCost:
    plan: ProductionPlan
    built: frozenset[int]  # inputs built (the item itself is always built)
    cost: Decimal | None  # None when something has no price
    purchase_cost: Decimal
    job_fees: Decimal
    blueprint_cost: Decimal  # expected invention cost, per run used
    leftover_value: Decimal  # surplus at buy prices: already in the cost, not credited
    bought_volume: Decimal  # m3 of everything bought
    passes: int  # plans tried before the choice settled


@dataclass(frozen=True)
class _Candidate:
    type_id: int
    built_in_tree: bool


def needs_pooling(tree: BuildPlan, max_job_seconds: Decimal | None) -> bool:
    """False when pooling cannot change the tree's cost, so the tree can be used.

    That is when no built input appears more than once (shared intermediates
    are what pooling merges), no input is built in one branch and bought in
    another, no buildable input is bought in more than one place (together they
    may be worth a job), no bought input could be built from something the
    build already makes (pooled, its share of that job may make building it
    cheaper), and no job is longer than the job-length limit.
    """
    built: Counter[int] = Counter()
    bought: set[int] = set()
    buyable_builds: Counter[int] = Counter()  # bought, though a recipe exists
    alternatives: set[int] = set()  # everything a bought, buildable input would use
    too_long = False

    def walk(plan: BuildPlan) -> None:
        nonlocal too_long
        if max_job_seconds is not None and plan.seconds > max_job_seconds:
            too_long = True
        for node in plan.inputs:
            if node.decision == Decision.BUILD and node.plan is not None:
                built[node.item.type_id] += 1
                walk(node.plan)
            else:
                bought.add(node.item.type_id)
                if node.plan is not None:
                    buyable_builds[node.item.type_id] += 1
                    collect(node.plan)

    def collect(plan: BuildPlan) -> None:
        for node in plan.inputs:
            alternatives.add(node.item.type_id)
            if node.plan is not None:
                collect(node.plan)

    walk(tree)
    made = set(built)
    return (
        too_long
        or any(n > 1 for n in built.values())
        or any(n > 1 for n in buyable_builds.values())
        or bool(bought & made)
        or bool(alternatives & made)
    )


def pooled_cost(
    ctx: BuildContext,
    tree: BuildPlan,
    type_id: int,
    *,
    invention: Callable[[int], InventionResult | None] = lambda bp: None,
    max_job_seconds: Decimal | None = None,
) -> PooledCost | None:
    """Cost ``tree``'s item pooled. None if it can't be planned (no blueprint, cycle)."""
    if Flag.NO_BLUEPRINT in tree.flags or Flag.NO_FACILITY in tree.flags:
        return None
    return _Pooler(ctx, tree, type_id, invention, max_job_seconds).run()


class _Pooler:
    def __init__(
        self,
        ctx: BuildContext,
        tree: BuildPlan,
        type_id: int,
        invention: Callable[[int], InventionResult | None],
        max_job_seconds: Decimal | None,
    ) -> None:
        self.ctx = ctx
        self.tree = tree
        self.type_id = type_id
        self.invention = invention
        self.max_job_seconds = max_job_seconds
        self._setups: dict[int, JobSetup | None] = {}
        self._access: dict[int, BlueprintAccess] = {}

    # -- setup ------------------------------------------------------------------

    def setup(self, type_id: int) -> JobSetup | None:
        if type_id in self._setups:
            return self._setups[type_id]
        ctx = self.ctx
        result: JobSetup | None = None
        recipe = ctx.recipe(type_id)
        item = ctx.items(type_id)
        if recipe is not None and item is not None:
            access = ctx.blueprint_access(recipe.blueprint_type_id)
            facility = ctx.facility(recipe.activity, item) if access else None
            if access is not None and facility is not None:
                self._access[type_id] = access
                result = JobSetup(
                    recipe, access, facility, self.invention(recipe.blueprint_type_id)
                )
        self._setups[type_id] = result
        return result

    # -- planning -----------------------------------------------------------------

    def plan(self, built: frozenset[int]) -> ProductionPlan:
        def setup(t: int) -> JobSetup | None:
            return self.setup(t) if t == self.type_id or t in built else None

        ctx = self.ctx
        return plan_production(
            PlanInputs(
                targets=((self.type_id, self.tree.units_produced),),
                items=ctx.items,
                setup=setup,
                skills=ctx.skills,
                buy_price=ctx.buy_price,
                adjusted_price=ctx.adjusted_price,
                constants=ctx.constants,
                max_job_seconds=self.max_job_seconds,
                invention_steps=False,  # charged per run below instead
            )
        )

    def blueprint_cost(self, plan: ProductionPlan) -> Decimal:
        return sum(
            (self._access[s.item.type_id].cost_per_run * s.runs for s in plan.steps),
            Decimal(0),
        )

    def total(self, plan: ProductionPlan) -> Decimal | None:
        if plan.missing_prices or plan.unknown:
            return None
        if any(self._access[s.item.type_id].missing_prices for s in plan.steps if s.runs):
            return None
        return plan.cash_cost + self.blueprint_cost(plan)

    # -- choice -------------------------------------------------------------------

    def candidates(self) -> list[_Candidate]:
        """Inputs whose build-or-buy choice is free (not forced, can be built)."""
        seen: dict[int, bool] = {}

        def walk(node: Node) -> None:
            t = node.item.type_id
            buildable = (
                node.plan is not None
                and Flag.NO_BLUEPRINT not in node.plan.flags
                and Flag.NO_FACILITY not in node.plan.flags
            )
            if buildable and t != self.type_id and t not in self.ctx.force:
                seen[t] = seen.get(t, False) or node.decision == Decision.BUILD
            if node.plan is not None:
                for child in node.plan.inputs:
                    walk(child)

        for node in self.tree.inputs:
            walk(node)
        return [_Candidate(t, b) for t, b in seen.items()]

    def unit_costs(self, plan: ProductionPlan, built: frozenset[int]) -> dict[int, Decimal]:
        """ISK per unit: buy price if bought; if built, its jobs' full spend / units made."""
        unit: dict[int, Decimal] = dict(self.ctx.buy_price)
        for step in plan.steps:  # deepest first, so inputs are priced before use
            t = step.item.type_id
            spend = self.step_spend(t, step.runs_per_job, unit, step.job_cost)
            if spend is not None and step.built:
                unit[t] = spend / step.built
            elif t in unit and t in built:
                del unit[t]
        return unit

    def step_spend(
        self,
        type_id: int,
        jobs: tuple[int, ...] | list[int],
        unit: dict[int, Decimal],
        fees: Decimal | None = None,
    ) -> Decimal | None:
        """Materials at ``unit`` prices, job fees and invention for these jobs."""
        setup = self.setup(type_id)
        item = self.ctx.items(type_id)
        if setup is None or item is None:
            return None
        recipe = setup.recipe
        material_mult, _, cost_mult = job_multipliers(
            recipe, setup.access, setup.facility, self.ctx.skills, item
        )
        total = Decimal(0)
        for runs in jobs:
            for m in job_materials(recipe.spec.materials, runs, material_mult):
                price = unit.get(m.type_id)
                if price is None:
                    return None
                total += price * m.quantity
            if fees is None:
                eiv, _ = estimated_item_value(recipe.spec.materials, runs, self.ctx.adjusted_price)
                total += job_cost(
                    eiv, recipe.activity, setup.facility, cost_mult, self.ctx.constants
                ).total
        if fees is not None:
            total += fees
        return total + setup.access.cost_per_run * sum(jobs)

    def estimate_build(
        self, type_id: int, quantity: int, unit: dict[int, Decimal]
    ) -> Decimal | None:
        """Spend to build ``quantity`` of a bought input instead, in pooled jobs."""
        setup = self.setup(type_id)
        item = self.ctx.items(type_id)
        if setup is None or item is None:
            return None
        recipe = setup.recipe
        runs = -(-quantity // recipe.units_per_run)
        _, time_mult, _ = job_multipliers(
            recipe, setup.access, setup.facility, self.ctx.skills, item
        )
        per_copy = setup.invention.runs_per_success if setup.invention else None
        copies = split_copies(runs, per_copy)
        cap = runs_within(recipe.spec.time, time_mult, self.max_job_seconds)
        jobs = [j for c in copies for j in split_evenly(c, cap)]
        return self.step_spend(type_id, jobs, unit)

    def flips(
        self, plan: ProductionPlan, built: frozenset[int], candidates: list[_Candidate]
    ) -> set[int]:
        unit = self.unit_costs(plan, built)
        steps = {s.item.type_id: s for s in plan.steps}
        bought: Counter[int] = Counter()
        for line in plan.purchases:
            bought[line.item.type_id] += line.quantity
        result: set[int] = set()
        for c in candidates:
            t = c.type_id
            price = self.ctx.buy_price.get(t)
            if t in built:
                step = steps.get(t)
                if step is None or not step.needed or price is None:
                    continue
                spend = self.step_spend(t, step.runs_per_job, unit, step.job_cost)
                if spend is not None and spend >= price * step.needed:
                    result.add(t)  # buying what's needed is no dearer
            elif bought[t]:
                estimate = self.estimate_build(t, bought[t], unit)
                if estimate is not None and (price is None or estimate < price * bought[t]):
                    result.add(t)
        return result

    # -- run ------------------------------------------------------------------------

    def run(self) -> PooledCost | None:
        candidates = self.candidates()
        built = frozenset(c.type_id for c in candidates if c.built_in_tree)
        built |= {t for t, d in self.ctx.force.items() if d == Decision.BUILD}
        try:
            plan = self.plan(built)
        except PlanError:
            return None
        best = (self.total(plan), plan, built)
        passes = 1
        free_choice = self.ctx.build_components and not self.ctx.build_all
        tried = {built}
        while free_choice and passes < MAX_PASSES:
            changes = self.flips(plan, built, candidates)
            if not changes:
                break
            built = frozenset(built ^ changes)
            if built in tried:
                break
            tried.add(built)
            try:
                plan = self.plan(built)
            except PlanError:
                break
            passes += 1
            cost = self.total(plan)
            if cost is not None and (best[0] is None or cost < best[0]):
                best = (cost, plan, built)
        cost, plan, built = best
        purchase = plan.purchase_cost
        return PooledCost(
            plan=plan,
            built=built,
            cost=cost,
            purchase_cost=purchase,
            job_fees=plan.job_fees,
            blueprint_cost=self.blueprint_cost(plan),
            leftover_value=plan.leftover_value,
            bought_volume=sum((x.volume for x in plan.purchases), Decimal(0)),
            passes=passes,
        )
