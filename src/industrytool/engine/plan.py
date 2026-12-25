"""Production planner: what to build, buy, haul and invent for N units, using stock.

Unlike the per-item cost tree in ``build``, this plans one real build:

- every item's demand is pooled across the whole tree, so a component that two
  parents need becomes one requirement (one set of jobs), not two;
- items are processed top-down, so stock of a higher-level item (a component, a
  composite) is used before its own inputs are ever counted;
- materials are rounded per job, and an invented copy is one job of at most its
  runs, as in the game;
- each build site (facility) has its own stockpile. Stock at the site that needs
  an item is used first, then stock at other sites, which becomes a haul;
- invention attempts are planned so that all needed copies succeed with a given
  probability, not just on average.

Several items can be planned together (a project); their demand is pooled.
Which items to build is decided by the caller (``JobSetup`` or None to buy).
The units of a planned item are never taken from stock (they are what you are
making); the same item needed as a component of another planned item can be.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from industrytool.engine.build import BlueprintAccess, Recipe, job_multipliers
from industrytool.engine.constants import GameConstants
from industrytool.engine.formulas import (
    estimated_item_value,
    job_cost,
    job_materials,
    job_seconds,
)
from industrytool.engine.invention import InventionResult
from industrytool.engine.types import Activity, Facility, Item, Skills

Stock = Mapping[str, Mapping[int, int]]  # site -> type id -> units


@dataclass(frozen=True)
class JobSetup:
    """How the caller wants an item built: recipe, blueprint, where, and invention."""

    recipe: Recipe
    access: BlueprintAccess
    facility: Facility  # facility.name is the build site
    invention: InventionResult | None = None  # set when the blueprint is invented


@dataclass(frozen=True)
class PlanInputs:
    targets: tuple[tuple[int, int], ...]  # (type id, units) to make
    items: Callable[[int], Item | None]
    setup: Callable[[int], JobSetup | None]  # None = buy this item
    skills: Skills
    buy_price: Mapping[int, Decimal]
    adjusted_price: Mapping[int, Decimal]
    constants: GameConstants
    stock: Stock = field(default_factory=dict)
    confidence: Decimal = Decimal("0.9")  # chance that invention yields every copy needed
    # Longest a single job may run; longer ones are split. None = no limit.
    max_job_seconds: Decimal | None = None
    # Longest a reaction job may run, if shorter: reactions started at a weekly login
    # are split to finish by the next, so each week's output feeds the next week's jobs.
    max_reaction_seconds: Decimal | None = None
    # False: plan no invention jobs (the caller charges invention per run itself);
    # invented items are still split into one job per copy.
    invention_steps: bool = True


@dataclass(frozen=True)
class Step:
    """All jobs of one item, in build order."""

    item: Item
    site: str
    activity: str
    needed: int  # units the plan uses
    from_stock: int
    built: int  # units produced (>= needed - from_stock, batches round up)
    runs_per_job: tuple[int, ...]
    me: int
    te: int
    job_cost: Decimal
    seconds: Decimal  # all jobs, one after another
    longest_job: Decimal
    blueprint: str
    missing_adjusted: tuple[int, ...]
    job_seconds: tuple[Decimal, ...] = ()  # each job's time, in runs_per_job's order
    inputs: tuple[int, ...] = ()  # the recipe's materials (type ids), for job order

    @property
    def runs(self) -> int:
        return sum(self.runs_per_job)


@dataclass(frozen=True)
class InventionStep:
    item: Item  # what the invented copies manufacture
    site: str
    copies: int
    runs_per_copy: int
    chance: Decimal
    expected_attempts: Decimal
    attempts: int
    decryptor: str
    me: int
    te: int
    job_cost: Decimal  # invention and copy jobs, all attempts
    seconds: Decimal  # all attempts, one after another
    unused_runs: int = 0  # runs left on the copies after this plan's jobs
    copy_seconds: Decimal = Decimal(0)  # the copy job's part of each attempt (T2)
    source: str = ""  # the T1 blueprint copied for each attempt, or the relic (T3)
    copy_limit: int | None = None  # most copies one copy job may make


@dataclass(frozen=True)
class Line:
    """A quantity of one item at a site (stock used, purchase, leftover)."""

    site: str
    item: Item
    quantity: int
    unit_price: Decimal | None = None

    @property
    def value(self) -> Decimal | None:
        return None if self.unit_price is None else self.unit_price * self.quantity

    @property
    def volume(self) -> Decimal:
        return self.item.volume * self.quantity


@dataclass(frozen=True)
class Haul:
    source: str
    destination: str
    item: Item
    quantity: int
    reason: str  # "stock" or "product"

    @property
    def volume(self) -> Decimal:
        return self.item.volume * self.quantity


@dataclass(frozen=True)
class ProductionPlan:
    targets: tuple[tuple[Item, int], ...]
    steps: tuple[Step, ...]  # build order: deepest inputs first, the item last
    inventions: tuple[InventionStep, ...]
    stock_used: tuple[Line, ...]
    purchases: tuple[Line, ...]
    hauls: tuple[Haul, ...]
    leftovers: tuple[Line, ...]
    unknown: tuple[int, ...]  # type ids the SDE doesn't know
    missing_prices: tuple[int, ...]  # bought items with no price

    @property
    def purchase_cost(self) -> Decimal:
        return sum((p.value or Decimal(0) for p in self.purchases), Decimal(0))

    @property
    def job_fees(self) -> Decimal:
        return sum((s.job_cost for s in self.steps), Decimal(0)) + sum(
            (i.job_cost for i in self.inventions), Decimal(0)
        )

    @property
    def cash_cost(self) -> Decimal:
        """ISK to spend: purchases plus every job fee."""
        return self.purchase_cost + self.job_fees

    @property
    def stock_value(self) -> Decimal:
        """Stock used, at the price it would cost to buy now."""
        return sum((s.value or Decimal(0) for s in self.stock_used), Decimal(0))

    @property
    def leftover_value(self) -> Decimal:
        """Leftovers at the price it would cost to buy them now (unpriced ones count 0)."""
        return sum((x.value or Decimal(0) for x in self.leftovers), Decimal(0))


class PlanError(ValueError):
    """The item can't be planned (no recipe, no facility, ...)."""


def attempts_needed(copies: int, chance: Decimal, confidence: Decimal) -> int:
    """Fewest attempts n with P(at least ``copies`` successes in n) >= confidence.

    Successes are binomial(n, chance). A confidence of 0 plans on the expected
    value: ceil(copies / chance).
    """
    if copies <= 0:
        return 0
    if chance <= 0:
        raise PlanError("invention chance is zero")
    if chance >= 1:
        return copies
    if confidence <= 0:
        return math.ceil(copies / chance)
    if confidence >= 1:
        raise PlanError("confidence must be below 100%")
    p, target = float(chance), float(confidence)
    # P(at least `copies` in n) rises with n, so binary search for the fewest n.
    # Each probe costs O(copies); stepping n one at a time would be O(copies^2).
    low, high = copies - 1, max(copies, math.ceil(copies / p))  # low always fails
    while _at_least(copies, high, p) < target:
        low, high = high, high * 2
    while high - low > 1:
        mid = (low + high) // 2
        if _at_least(copies, mid, p) < target:
            low = mid
        else:
            high = mid
    return high


def _at_least(k: int, n: int, p: float) -> float:
    """P(X >= k) for X ~ binomial(n, p), summed in log space to avoid underflow."""
    log_p, log_q = math.log(p), math.log1p(-p)
    below = 0.0
    for i in range(k):
        log_pmf = (
            math.lgamma(n + 1)
            - math.lgamma(i + 1)
            - math.lgamma(n - i + 1)
            + i * log_p
            + (n - i) * log_q
        )
        below += math.exp(log_pmf)
    return 1.0 - below


def plan_production(inputs: PlanInputs) -> ProductionPlan:
    planner = _Planner(inputs)
    return planner.run()


class _Planner:
    def __init__(self, inputs: PlanInputs) -> None:
        self.i = inputs
        self.stock: dict[str, dict[int, int]] = {
            site: {t: q for t, q in items.items() if q > 0} for site, items in inputs.stock.items()
        }
        # type id -> site where it is consumed -> units
        self.demand: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self.setups: dict[int, JobSetup] = {}
        self.unknown: list[int] = []
        self.stock_used: dict[tuple[str, int], int] = defaultdict(int)
        self.hauls: dict[tuple[str, str, int, str], int] = defaultdict(int)
        self.purchases: dict[tuple[str, int], int] = defaultdict(int)
        self.leftovers: dict[tuple[str, int], int] = defaultdict(int)
        self.steps: list[Step] = []
        self.inventions: list[InventionStep] = []
        self.top: dict[int, int] = {}  # planned item -> units (never from stock)

    def item(self, type_id: int) -> Item:
        item = self.i.items(type_id)
        if item is None:
            if type_id not in self.unknown:
                self.unknown.append(type_id)
            return Item(type_id, f"type {type_id}", 0, 0, Decimal(0))
        return item

    def run(self) -> ProductionPlan:
        for type_id, units in self.i.targets:
            if units < 1:
                raise PlanError(f"{self.item(type_id).name}: units must be at least 1")
            if self.i.setup(type_id) is None:
                name = self.item(type_id).name
                raise PlanError(f"{name} can't be built with the current settings")
            self.top[type_id] = self.top.get(type_id, 0) + units
        if not self.top:
            raise PlanError("nothing to plan")
        for type_id in self._order(list(self.top)):
            self._build(type_id)
        for type_id in list(self.demand):
            if type_id not in self.setups:
                self._buy(type_id)
        self.steps.reverse()  # deepest inputs first
        return self._result()

    # -- order --------------------------------------------------------------------

    def _order(self, targets: list[int]) -> list[int]:
        """Built items, every consumer before its inputs (reverse post-order)."""
        post: list[int] = []
        state: dict[int, int] = {}  # 1 = visiting, 2 = done

        def visit(type_id: int) -> None:
            if state.get(type_id) == 2:
                return
            if state.get(type_id) == 1:
                raise PlanError(f"recipe cycle at {self.item(type_id).name}")
            state[type_id] = 1
            setup = self.setups.get(type_id) or self.i.setup(type_id)
            if setup is not None:
                self.setups[type_id] = setup
                for m in setup.recipe.spec.materials:
                    visit(m.type_id)
            state[type_id] = 2
            if setup is not None:
                post.append(type_id)

        for target in targets:
            visit(target)
        return list(reversed(post))

    # -- stock ----------------------------------------------------------------------

    def _take_stock(self, type_id: int, wanted: dict[str, int]) -> dict[str, int]:
        """Use stock for each consuming site, own site first; return what's still short."""
        short = dict(wanted)
        for site, need in short.items():
            have = self.stock.get(site, {}).get(type_id, 0)
            use = min(have, need)
            if use:
                self.stock[site][type_id] = have - use
                self.stock_used[site, type_id] += use
                short[site] = need - use
        for site, need in short.items():
            for source, items in self.stock.items():
                if need == 0:
                    break
                if source == site:
                    continue
                use = min(items.get(type_id, 0), need)
                if use:
                    items[type_id] -= use
                    self.stock_used[source, type_id] += use
                    self.hauls[source, site, type_id, "stock"] += use
                    need -= use
            short[site] = need
        return {s: q for s, q in short.items() if q > 0}

    # -- build ----------------------------------------------------------------------

    def _build(self, type_id: int) -> None:
        setup = self.setups[type_id]
        wanted = dict(self.demand.get(type_id, {}))  # as an input of other items
        top_units = self.top.get(type_id, 0)
        needed = sum(wanted.values()) + top_units
        if needed == 0:
            return
        short = self._take_stock(type_id, wanted) if wanted else {}
        from_stock = sum(wanted.values()) - sum(short.values())
        shortfall = sum(short.values()) + top_units
        item = self.item(type_id)
        site = setup.facility.name
        if shortfall == 0:
            self.steps.append(self._step(setup, item, needed, from_stock, 0, ()))
            return
        for consumer, qty in short.items():
            if consumer != site:
                self.hauls[site, consumer, type_id, "product"] += qty

        recipe = setup.recipe
        runs = -(-shortfall // recipe.units_per_run)
        per_copy = setup.invention.runs_per_success if setup.invention else None
        copies = split_copies(runs, per_copy)
        material_mult, time_mult, _ = job_multipliers(
            recipe, setup.access, setup.facility, self.i.skills, item
        )
        limit = self.i.max_job_seconds
        if recipe.activity == Activity.REACTION and self.i.max_reaction_seconds:
            limit = min(limit or self.i.max_reaction_seconds, self.i.max_reaction_seconds)
        cap = runs_within(recipe.spec.time, time_mult, limit)
        jobs = [j for copy_runs in copies for j in split_evenly(copy_runs, cap)]
        for job_runs in jobs:
            for m in job_materials(recipe.spec.materials, job_runs, material_mult):
                self.demand[m.type_id][site] += m.quantity
        built = runs * recipe.units_per_run
        if built > shortfall:
            self.leftovers[site, type_id] += built - shortfall
        self.steps.append(self._step(setup, item, needed, from_stock, built, tuple(jobs)))
        if setup.invention is not None and self.i.invention_steps:
            unused = len(copies) * setup.invention.runs_per_success - runs
            self._invent(setup.invention, item, len(copies), unused)

    def _step(
        self,
        setup: JobSetup,
        item: Item,
        needed: int,
        from_stock: int,
        built: int,
        jobs: tuple[int, ...],
    ) -> Step:
        recipe = setup.recipe
        _, time_mult, cost_mult = job_multipliers(
            recipe, setup.access, setup.facility, self.i.skills, item
        )
        fees = Decimal(0)
        seconds: list[Decimal] = []
        missing: list[int] = []
        for job_runs in jobs:
            eiv, missing_adj = estimated_item_value(
                recipe.spec.materials, job_runs, self.i.adjusted_price
            )
            missing.extend(t for t in missing_adj if t not in missing)
            fees += job_cost(
                eiv, recipe.activity, setup.facility, cost_mult, self.i.constants
            ).total
            seconds.append(job_seconds(recipe.spec.time, job_runs, time_mult))
        reaction = recipe.activity == Activity.REACTION
        return Step(
            item=item,
            site=setup.facility.name,
            activity=recipe.activity.value,
            needed=needed,
            from_stock=from_stock,
            built=built,
            runs_per_job=jobs,
            me=0 if reaction else setup.access.me,
            te=0 if reaction else setup.access.te,
            job_cost=fees,
            seconds=sum(seconds, Decimal(0)),
            longest_job=max(seconds, default=Decimal(0)),
            blueprint=setup.access.description,
            missing_adjusted=tuple(missing),
            job_seconds=tuple(seconds),
            inputs=tuple(m.type_id for m in recipe.spec.materials),
        )

    def _invent(self, result: InventionResult, item: Item, copies: int, unused: int) -> None:
        attempts = attempts_needed(copies, result.chance, self.i.confidence)
        site = result.invention_facility
        for m in result.materials:
            self.demand[m.type_id][site] += m.quantity * attempts
        per_attempt = result.invention_job.total + (
            result.copy_job.total if result.copy_job else Decimal(0)
        )
        self.inventions.append(
            InventionStep(
                item=item,
                site=site,
                copies=copies,
                runs_per_copy=result.runs_per_success,
                chance=result.chance,
                expected_attempts=Decimal(copies) / result.chance,
                attempts=attempts,
                decryptor=result.decryptor.name,
                me=result.me,
                te=result.te,
                job_cost=per_attempt * attempts,
                seconds=result.seconds_per_attempt * attempts,
                unused_runs=unused,
                copy_seconds=result.copy_seconds,
                source=result.source,
                copy_limit=result.copy_limit,
            )
        )

    def _buy(self, type_id: int) -> None:
        short = self._take_stock(type_id, dict(self.demand[type_id]))
        for site, qty in short.items():
            self.purchases[site, type_id] += qty

    # -- result ---------------------------------------------------------------------

    def _line(self, site: str, type_id: int, quantity: int) -> Line:
        return Line(site, self.item(type_id), quantity, self.i.buy_price.get(type_id))

    def _result(self) -> ProductionPlan:
        def lines(source: Mapping[tuple[str, int], int]) -> tuple[Line, ...]:
            result = [self._line(s, t, q) for (s, t), q in source.items() if q > 0]
            return tuple(sorted(result, key=lambda x: (x.site, x.item.name)))

        purchases = lines(self.purchases)
        hauls = tuple(
            sorted(
                (
                    Haul(src, dst, self.item(t), q, reason)
                    for (src, dst, t, reason), q in self.hauls.items()
                    if q > 0
                ),
                key=lambda h: (h.source, h.destination, h.item.name),
            )
        )
        return ProductionPlan(
            targets=tuple((self.item(t), u) for t, u in self.top.items()),
            steps=tuple(self.steps),
            inventions=tuple(self.inventions),
            stock_used=lines(self.stock_used),
            purchases=purchases,
            hauls=hauls,
            leftovers=lines(self.leftovers),
            unknown=tuple(self.unknown),
            missing_prices=tuple(
                dict.fromkeys(p.item.type_id for p in purchases if p.unit_price is None)
            ),
        )


def split_copies(runs: int, per_job: int | None) -> list[int]:
    """Split runs into jobs of at most ``per_job`` runs (one per invented copy)."""
    if per_job is None or runs <= per_job:
        return [runs]
    full, rest = divmod(runs, per_job)
    return [per_job] * full + ([rest] if rest else [])


def runs_within(base_seconds: int, multiplier: Decimal, max_seconds: Decimal | None) -> int | None:
    """Most runs one job can take without running past ``max_seconds``."""
    if max_seconds is None or base_seconds <= 0 or multiplier <= 0:
        return None
    cap = max(1, int(max_seconds / (Decimal(base_seconds) * multiplier)))
    while cap > 1 and job_seconds(base_seconds, cap, multiplier) > max_seconds:
        cap -= 1
    return cap


def split_evenly(runs: int, per_job: int | None) -> list[int]:
    """Split runs into as few jobs of at most ``per_job`` runs as possible, evened out."""
    if per_job is None or runs <= per_job:
        return [runs]
    count = -(-runs // per_job)
    size, extra = divmod(runs, count)
    return [size + 1] * extra + [size] * (count - extra)
