"""Plan a project from the catalog: what to build, decryptors, and sites.

Blueprint rule for planning (decided with the user): every T1, component and
reaction blueprint is owned at the ME/TE in settings; T2/T3 blueprints are
always invented, so their datacores, decryptors and relics are supplies.
Pass a catalog made with ``assume_owned=True`` so nothing is "not owned".
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal

from industrytool.catalog.catalog import Catalog, InventionChoice
from industrytool.engine.build import Decision, Node, TreeBuilder
from industrytool.engine.depth import Level, Walk, walk_purchases
from industrytool.engine.evaluate import sale_costs
from industrytool.engine.invention import NO_DECRYPTOR, Decryptor
from industrytool.engine.plan import (
    JobSetup,
    PlanError,
    PlanInputs,
    ProductionPlan,
    Stock,
    plan_production,
)
from industrytool.engine.types import Item

BEST = "best"  # maximize profit: pick the decryptor with the lowest cost


# Most units of one item a project can plan. Invention planning grows with the
# number of copies, so an absurd number would stall the Plan page.
MAX_UNITS = 1_000_000


@dataclass(frozen=True)
class ProjectItem:
    type_id: int
    units: int
    decryptor: str = BEST  # BEST, "none", or a decryptor's name


@dataclass(frozen=True)
class ItemSale:
    item: Item
    units: int
    decryptor: Decryptor | None  # None when the item isn't invented
    unit_sell_price: Decimal | None
    revenue: Decimal | None
    fees: Decimal | None  # sales tax + broker fee + shipping
    average_price: bool = False  # sold at CCP's average price: no orders at the hub


@dataclass(frozen=True)
class PlannedProject:
    plan: ProductionPlan
    sales: tuple[ItemSale, ...]
    notes: tuple[str, ...]
    shipping_in: Decimal = Decimal(0)  # hauling the purchases to the build sites
    # Purchases priced again by walking the sell orders (see with_depth); () = not done.
    depth: tuple[Walk, ...] = ()

    @property
    def depth_extra(self) -> Decimal:
        """What buying the whole quantity adds over the cheapest price."""
        return sum((w.extra for w in self.depth), Decimal(0))

    @property
    def cash_cost(self) -> Decimal:
        """ISK to spend: the plan's purchases and job fees, plus order depth."""
        return self.plan.cash_cost + self.depth_extra

    @property
    def revenue(self) -> Decimal | None:
        if any(s.revenue is None for s in self.sales):
            return None
        return sum((s.revenue or Decimal(0) for s in self.sales), Decimal(0))

    @property
    def fees(self) -> Decimal:
        return sum((s.fees or Decimal(0) for s in self.sales), Decimal(0))

    @property
    def profit_cash(self) -> Decimal | None:
        """Revenue after fees, minus the ISK you spend (stock counted as free)."""
        revenue = self.revenue
        if revenue is None:
            return None
        return revenue - self.fees - self.shipping_in - self.cash_cost

    @property
    def profit(self) -> Decimal | None:
        """Profit with the stock used valued at what it would cost to buy now."""
        cash = self.profit_cash
        return None if cash is None else cash - self.plan.stock_value


def with_depth(
    planned: PlannedProject,
    levels: Mapping[int, Sequence[Level]],
    *,
    skip: Collection[int] = (),
) -> PlannedProject:
    """``planned`` with each purchase priced by walking the sell orders.

    Quantities are summed over sites (it's all bought at the hub at once).
    ``skip`` lists items whose price doesn't come from sell orders.
    """
    quantities: Counter[int] = Counter()
    prices: dict[int, Decimal] = {}
    for line in planned.plan.purchases:
        type_id = line.item.type_id
        if type_id in skip or line.unit_price is None:
            continue
        quantities[type_id] += line.quantity
        prices[type_id] = line.unit_price
    return replace(planned, depth=walk_purchases(quantities, prices, levels))


def plan_project(
    catalog: Catalog,
    items: list[ProjectItem],
    stock: Stock,
    *,
    build_all: bool = False,
    confidence: Decimal = Decimal("0.9"),
    max_job_seconds: Decimal | None = None,
    max_reaction_seconds: Decimal | None = None,
) -> PlannedProject:
    if not items:
        raise PlanError("the project has no items")
    default_choice = InventionChoice(catalog.fixed_decryptor())
    choices: dict[int, InventionChoice] = {}  # blueprint -> the item's decryptor
    chosen: dict[int, Decryptor | None] = {}
    build: set[int] = set()
    for entry in items:
        recipe = catalog.recipe(entry.type_id)
        if recipe is None or catalog.static.item(entry.type_id) is None:
            raise PlanError(f"{_name(catalog, entry.type_id)} has no blueprint")
        runs = -(-entry.units // recipe.units_per_run)
        decryptor = _decryptor(catalog, entry, runs)
        chosen[entry.type_id] = decryptor
        choice = InventionChoice(decryptor) if decryptor is not None else default_choice
        choices[recipe.blueprint_type_id] = choice
        if build_all:
            build |= _buildable(catalog, entry.type_id, choice)
        else:
            build.add(entry.type_id)
            top = TreeBuilder(catalog.context(choice)).plan(entry.type_id, runs)
            if top is not None:
                # Build or buy as decided on pooled costs, as in the item table.
                pooled = catalog.pooled(top, entry.type_id, choice, always=True)
                if pooled is not None:
                    build |= pooled.built
                else:
                    for node in top.inputs:
                        _collect_builds(node, build)

    notes: list[str] = []

    def setup(t: int) -> JobSetup | None:
        if t not in build:
            return None
        r = catalog.recipe(t)
        it = catalog.static.item(t)
        if r is None or it is None:
            return None
        choice = choices.get(r.blueprint_type_id, default_choice)
        access = catalog.blueprint_access(r.blueprint_type_id, choice)
        if access is None:
            why = (
                "no facility for invention or copying"
                if catalog.static.inventors.get(r.blueprint_type_id)
                else "blueprint not available"
            )
            notes.append(f"{it.name}: {why}, bought instead")
            return None
        facility = catalog.facility(r.activity, it)
        if facility is None:
            notes.append(f"{it.name}: no facility allows {r.activity.value}, bought instead")
            return None
        return JobSetup(r, access, facility, choice.results.get(r.blueprint_type_id))

    plan = plan_production(
        PlanInputs(
            targets=tuple((e.type_id, e.units) for e in items),
            items=catalog.static.item,
            setup=setup,
            skills=catalog.skills,
            buy_price=catalog.buy_price,
            adjusted_price=catalog.prices.adjusted,
            constants=catalog.constants,
            stock=stock,
            confidence=confidence,
            max_job_seconds=max_job_seconds,
            max_reaction_seconds=max_reaction_seconds,
        )
    )
    invented = {i.item.type_id for i in plan.inventions}
    sales = []
    for item, units in plan.targets:
        sell = catalog.sell_price.get(item.type_id)
        revenue = fees = None
        if sell is not None:
            revenue = sell * units
            tax, broker, shipping = sale_costs(
                revenue, item.volume * units, catalog.market, catalog.constants
            )
            fees = tax + broker + shipping
        decryptor = chosen.get(item.type_id) if item.type_id in invented else None
        sales.append(
            ItemSale(
                item,
                units,
                decryptor,
                sell,
                revenue,
                fees,
                average_price=item.type_id in catalog.sell_from_average,
            )
        )
    volume = sum((line.volume for line in plan.purchases), Decimal(0))
    return PlannedProject(
        plan,
        tuple(sales),
        tuple(dict.fromkeys(notes)),
        shipping_in=volume * catalog.market.shipping_in_per_m3,
    )


def _name(catalog: Catalog, type_id: int) -> str:
    item = catalog.static.item(type_id)
    return item.name if item else f"type {type_id}"


def _decryptor(catalog: Catalog, entry: ProjectItem, runs: int) -> Decryptor | None:
    """The item's decryptor: the one named, or the most profitable one."""
    recipe = catalog.recipe(entry.type_id)
    if recipe is None or not catalog.static.inventors.get(recipe.blueprint_type_id):
        return None
    wanted = entry.decryptor.strip().lower()
    if wanted == "none":
        return NO_DECRYPTOR
    if wanted != BEST:
        for d in catalog.decryptors:
            if d.name.lower() == wanted:
                return d
        raise PlanError(f"unknown decryptor {entry.decryptor!r}")
    options = decryptor_options(catalog, entry.type_id, entry.units)
    priced = [(cost, d) for d, cost, _ in options if cost is not None]
    return min(priced, key=lambda x: x[0])[1] if priced else NO_DECRYPTOR


def decryptor_options(
    catalog: Catalog, type_id: int, units: int
) -> list[tuple[Decryptor, Decimal | None, Decimal | None]]:
    """Each decryptor with the estimated cost and profit of making ``units``.

    Whole invented copies are charged (an 8-run copy used for 4 units costs a
    full copy). Stock is not counted here; the plan itself uses it. Revenue is
    the same for every decryptor, so the lowest cost is the highest profit.
    """
    recipe = catalog.recipe(type_id)
    item = catalog.static.item(type_id)
    if recipe is None or item is None:
        return []
    runs = -(-units // recipe.units_per_run)
    sell = catalog.sell_price.get(type_id)
    net: Decimal | None = None
    if sell is not None:
        revenue = sell * units
        tax, broker, shipping = sale_costs(
            revenue, item.volume * units, catalog.market, catalog.constants
        )
        net = revenue - tax - broker - shipping
    result: list[tuple[Decryptor, Decimal | None, Decimal | None]] = []
    for d in catalog.decryptors:
        choice = InventionChoice(d)
        plan = TreeBuilder(catalog.context(choice)).plan(type_id, runs)
        invention = choice.results.get(recipe.blueprint_type_id)
        if plan is None or plan.cost is None or invention is None:
            result.append((d, None, None))
            continue
        copies = -(-runs // invention.runs_per_success)
        cost = plan.cost - plan.blueprint_cost + copies * invention.cost_per_success
        result.append((d, cost, None if net is None else net - cost))
    return result


def _collect_builds(node: Node, build: set[int]) -> None:
    if node.decision == Decision.BUILD and node.plan is not None:
        build.add(node.item.type_id)
        for child in node.plan.inputs:
            _collect_builds(child, build)


def _buildable(catalog: Catalog, type_id: int, choice: InventionChoice) -> set[int]:
    """Every item in the tree that has a recipe, except those forced to be bought."""
    force_buy = set(catalog.settings.force_buy)
    seen: set[int] = set()
    todo = [type_id]
    while todo:
        t = todo.pop()
        if t in seen:
            continue
        recipe = catalog.recipe(t)
        if recipe is None or (t != type_id and t in force_buy):
            continue
        if catalog.blueprint_access(recipe.blueprint_type_id, choice) is None:
            continue
        seen.add(t)
        todo.extend(m.type_id for m in recipe.spec.materials)
    return seen
