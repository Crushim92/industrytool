"""Evaluate items with the current settings, SDE and prices.

This is where settings meet the engine: it resolves facilities and skills,
decides how each blueprint is obtained (owned original, invention, relic) and
picks the best decryptor when asked to.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from industrytool.catalog.facilities import (
    ResolvedFacility,
    facility_allows,
    resolve_facility,
    resolve_skills,
    ship_class,
)
from industrytool.catalog.settings import PriceSide, Settings
from industrytool.catalog.static import StaticData, TypeInfo
from industrytool.engine.build import (
    BlueprintAccess,
    BuildContext,
    BuildPlan,
    Decision,
    Flag,
    Recipe,
    TreeBuilder,
)
from industrytool.engine.constants import GameConstants
from industrytool.engine.evaluate import Evaluation, MarketSettings, evaluate
from industrytool.engine.formulas import broker_fee_rate
from industrytool.engine.invention import (
    NO_DECRYPTOR,
    Decryptor,
    InventionInputs,
    InventionResult,
    invent,
)
from industrytool.engine.pooled import PooledCost, needs_pooling, pooled_cost
from industrytool.engine.types import Activity, Facility, Item

_RELIC_CATEGORY = 34
_T1_META_NAMES = frozenset({"Tech I", "Structure Tech I"})


@dataclass(frozen=True)
class Prices:
    buy: Mapping[int, Decimal]  # unit price to acquire an input
    sell: Mapping[int, Decimal]  # unit price an output sells for, before fees
    adjusted: Mapping[int, Decimal]
    average: Mapping[int, Decimal]  # CCP's average traded price, for sanity checks
    cost_indices: Mapping[int, Mapping[Activity, Decimal]]
    as_of: float | None = None
    sell_volume: Mapping[int, int] = field(default_factory=dict)  # units on sale at the hub
    # Units sold per day in the hub's region (market history), where fetched.
    units_per_day: Mapping[int, Decimal] = field(default_factory=dict)


@dataclass(frozen=True)
class ItemResult:
    info: TypeInfo
    evaluation: Evaluation | None  # None if the item cannot be built at all
    invention: InventionResult | None = None
    alternatives: tuple[tuple[Decryptor, Decimal | None], ...] = ()  # decryptor -> profit
    flags: tuple[Flag, ...] = ()
    # An invented item: the result with each other decryptor tried, most profitable
    # first. A copy with more runs makes longer build jobs, which can be worth more
    # than profit per unit says when slots wait for logins (see web.weekly).
    variants: tuple[ItemResult, ...] = ()


@dataclass(frozen=True)
class CatalogEntry:
    """One buildable product, for listing and filtering."""

    info: TypeInfo
    activity: Activity
    blueprint_type_id: int
    tech: str  # "I", "II", "III", "faction", ...
    ship_class: str
    inventable: bool
    obtainable: bool


@dataclass
class InventionChoice:
    decryptor: Decryptor
    results: dict[int, InventionResult] = field(default_factory=dict)


class Catalog:
    def __init__(
        self,
        static: StaticData,
        settings: Settings,
        prices: Prices,
        constants: GameConstants,
        *,
        assume_owned: bool = False,
    ) -> None:
        """``assume_owned``: treat blueprints you could not get as owned originals
        (default ME/TE). A blueprint you own never adds to the build cost."""
        self.static = static
        self.assume_owned = assume_owned
        self.settings = settings
        self.prices = prices
        self.constants = constants
        self.facilities: list[ResolvedFacility] = [
            resolve_facility(
                f, static, prices.cost_indices, constants, alpha_clone=settings.alpha_clone
            )
            for f in settings.facilities
        ]
        self.skills, self.encryption_skills = resolve_skills(settings.skills, static, constants)
        self.decryptors = self._load_decryptors()
        market = settings.market
        custom = market.custom_prices if market.use_custom_prices else {}
        self.market = MarketSettings(
            accounting_level=market.accounting_level,
            broker_relations_level=market.broker_relations_level,
            advanced_broker_relations_level=market.advanced_broker_relations_level,
            relists_per_sale=market.relists_per_sale,
            faction_standing=market.faction_standing,
            corp_standing=market.corp_standing,
            # Selling into buy orders is instant and pays no broker fee.
            sell_with_order=market.output_price == PriceSide.SELL,
            shipping_per_m3=market.shipping_per_m3,
            shipping_collateral_rate=market.shipping_collateral_rate,
            shipping_in_per_m3=market.shipping_in_per_m3,
        )
        bought = prices.buy
        if market.input_price == PriceSide.BUY:
            # Placing buy orders pays the broker fee on top of the order price.
            fee = 1 + broker_fee_rate(
                market.broker_relations_level,
                market.faction_standing,
                market.corp_standing,
                constants.market,
            )
            bought = {t: p * fee for t, p in bought.items()}
        self.buy_price: dict[int, Decimal] = {**bought, **custom}
        # No orders at the hub (capitals in Jita, for one): fall back to CCP's
        # average traded price. Real orders and custom prices still win.
        self.sell_from_average: frozenset[int] = frozenset(
            t for t, p in prices.average.items() if p and t not in prices.sell and t not in custom
        )
        self.sell_price: dict[int, Decimal] = {
            **{t: prices.average[t] for t in self.sell_from_average},
            **prices.sell,
            **custom,
        }
        # Meta groups of plain T1 items, which NPCs sell blueprints for ("Structure
        # Tech I" for Upwell rigs and modules); a type with none counts as T1 too.
        self._t1_meta: frozenset[int | None] = frozenset(
            {None, *(g for g, name in static.meta_groups.items() if name in _T1_META_NAMES)}
        )
        self.force = {t: Decision.BUY for t in settings.force_buy} | {
            t: Decision.BUILD for t in settings.force_build
        }
        self._entries: list[CatalogEntry] | None = None

    # -- the pieces the build tree needs ----------------------------------------

    def recipe(self, type_id: int) -> Recipe | None:
        producer = self.static.producers.get(type_id)
        if producer is None:
            return None
        bp_id, activity = producer
        spec = self.static.blueprints[bp_id].activities[activity]
        units = next((p.quantity for p in spec.products if p.type_id == type_id), 1)
        return Recipe(bp_id, activity, spec, units)

    def facility(self, activity: Activity, item: Item) -> Facility | None:
        for resolved in self.facilities:
            if facility_allows(resolved, activity, item, self.static, self.constants):
                return resolved.facility
        return None

    def _owned_access(self, bp_id: int) -> BlueprintAccess:
        owned = self.settings.me_te(bp_id)
        if owned is not None:
            me_te, description = owned
            return BlueprintAccess(me_te.me, me_te.te, description=description)
        return BlueprintAccess(self.settings.default_me, self.settings.default_te)

    def is_npc_seeded(self, bp_id: int) -> bool:
        """Best guess from the SDE (it has no such flag) that NPCs sell this blueprint.

        Faction, storyline, limited-edition and other variant items come from LP
        stores, drops or events; mark those as owned in settings to include them.
        """
        if bp_id in self.settings.not_npc_seeded:
            return False
        info = self.static.types.get(bp_id)
        if not (info and info.published and info.market_group_id is not None):
            return False
        if info.meta_group_id not in self._t1_meta:
            return False
        bp = self.static.blueprints.get(bp_id)
        spec = bp.activities.get(Activity.MANUFACTURING) if bp else None
        if spec is None:
            spec = bp.activities.get(Activity.REACTION) if bp else None
        if spec is None or not spec.products:
            return False
        product = self.static.types.get(spec.products[0].type_id)
        return bool(
            product and product.meta_group_id in self._t1_meta and product.variation_parent is None
        )

    def blueprint_access(
        self, bp_id: int, choice: InventionChoice | None = None
    ) -> BlueprintAccess | None:
        if self.settings.owns(bp_id):
            return self._owned_access(bp_id)
        if self.can_invent(bp_id) or (self.assume_owned and self.static.inventors.get(bp_id)):
            result = self.invention(bp_id, choice.decryptor if choice else self.fixed_decryptor())
            if result is None:
                return None
            if choice is not None:
                choice.results[bp_id] = result
            return BlueprintAccess(
                me=result.me,
                te=result.te,
                cost_per_run=result.cost_per_run,
                description=f"invented, {result.decryptor.name}, {result.chance:.1%} chance",
                missing_prices=result.missing_prices,
            )
        if self.is_npc_seeded(bp_id):
            return self._owned_access(bp_id)
        if self.assume_owned:
            access = self._owned_access(bp_id)
            return BlueprintAccess(access.me, access.te, description="not owned (assumed)")
        return None

    # -- invention ----------------------------------------------------------------

    def _load_decryptors(self) -> list[Decryptor]:
        result = [NO_DECRYPTOR]
        for info in self.static.types.values():
            if not info.published or info.group_name != self.constants.invention.decryptor_group:
                continue
            type_id = info.item.type_id
            prob = self.static.attribute(type_id, "inventionPropabilityMultiplier")
            if prob is None:
                continue

            def mod(name: str, type_id: int = type_id) -> int:
                return int(self.static.attribute(type_id, name) or 0)

            result.append(
                Decryptor(
                    type_id,
                    info.item.name,
                    prob,
                    mod("inventionMEModifier"),
                    mod("inventionTEModifier"),
                    mod("inventionMaxRunModifier"),
                )
            )
        return result

    def fixed_decryptor(self) -> Decryptor:
        wanted = self.settings.invention.decryptor
        if wanted in ("optimal", "none"):
            return NO_DECRYPTOR
        for d in self.decryptors:
            if d.name.lower() == wanted.lower():
                return d
        return NO_DECRYPTOR

    def invention_source(self, bp_id: int) -> int | None:
        """What ``bp_id`` is invented from: its T1 blueprint, or the relic in settings."""
        sources = self.static.inventors.get(bp_id, [])
        if not sources:
            return None
        relics = [s for s in sources if self.static.types[s].item.category_id == _RELIC_CATEGORY]
        if relics:
            prefix = self.settings.invention.relic.lower()
            for s in relics:
                name = self.static.types[s].item.name.lower()
                if name.startswith(prefix) or f" {prefix} " in f" {name} ":
                    return s
            return relics[0]
        return sources[0]

    def invention(self, bp_id: int, decryptor: Decryptor) -> InventionResult | None:
        source_id = self.invention_source(bp_id)
        if source_id is None:
            return None
        source = self.static.blueprints[source_id]
        product_bp = self.static.blueprints.get(bp_id)
        if product_bp is None:
            return None
        mfg = product_bp.activities.get(Activity.MANUFACTURING)
        source_item = self.static.item(source_id)
        product_item = self.static.item(mfg.products[0].type_id) if mfg and mfg.products else None
        if source_item is None or product_item is None:
            return None
        is_relic = source_item.category_id == _RELIC_CATEGORY
        inv_facility = self.facility(Activity.INVENTION, product_item)
        copy_facility = self.facility(Activity.COPYING, source_item)
        if inv_facility is None or (copy_facility is None and not is_relic):
            return None
        return invent(
            InventionInputs(
                source, source_item, product_bp, product_item, is_relic, self.encryption_skills
            ),
            decryptor,
            skills=self.skills,
            invention_facility=inv_facility,
            copy_facility=copy_facility or inv_facility,
            buy_price=self.buy_price,
            adjusted_price=self.prices.adjusted,
            constants=self.constants,
        )

    # -- evaluation -------------------------------------------------------------

    def context(self, choice: InventionChoice | None) -> BuildContext:
        return BuildContext(
            items=self.static.item,
            recipe=self.recipe,
            blueprint_access=lambda bp: self.blueprint_access(bp, choice),
            facility=self.facility,
            skills=self.skills,
            buy_price=self.buy_price,
            adjusted_price=self.prices.adjusted,
            constants=self.constants,
            build_components=self.settings.build_components,
            build_all=self.settings.build_all,
            force=self.force,
        )

    def max_job_seconds(self) -> Decimal | None:
        return self.settings.max_job_days * 86400 or None

    def pooled(
        self, tree: BuildPlan, type_id: int, choice: InventionChoice, *, always: bool = False
    ) -> PooledCost | None:
        """The tree's build with shared inputs planned once (see engine.pooled).

        Skipped (None) when it can't change the cost, unless ``always``.
        """
        limit = self.max_job_seconds()
        if not always and not needs_pooling(tree, limit):
            return None
        return pooled_cost(
            self.context(choice),
            tree,
            type_id,
            invention=choice.results.get,
            max_job_seconds=limit,
        )

    def evaluate(
        self, type_id: int, runs: int = 1, *, always_pool: bool = False
    ) -> ItemResult | None:
        """Cost and profit of ``runs`` runs. Tries every decryptor if set to optimal.

        Costs are pooled: an input that several components need is planned once,
        as in a real build. ``always_pool`` keeps the pooled plan even when it
        matches the tree, for showing it.
        """
        info = self.static.types.get(type_id)
        recipe = self.recipe(type_id)
        if info is None or recipe is None:
            return None
        inventable = bool(self.static.inventors.get(recipe.blueprint_type_id))
        optimal = self.settings.invention.decryptor == "optimal"
        options = self.decryptors if inventable and optimal else [self.fixed_decryptor()]

        best: tuple[Evaluation, InventionChoice] | None = None
        alternatives: list[tuple[Decryptor, Decimal | None]] = []
        tried: list[tuple[Evaluation, InventionChoice]] = []
        for decryptor in options:
            choice = InventionChoice(decryptor)
            plan = TreeBuilder(self.context(choice)).plan(type_id, runs)
            if plan is None:
                continue
            pooled = self.pooled(plan, type_id, choice, always=always_pool)
            result = evaluate(
                plan,
                info.item,
                self.sell_price.get(type_id),
                self.market,
                self.constants,
                # CCP's average traded price, else its adjusted price, as a sanity check.
                self.prices.average.get(type_id) or self.prices.adjusted.get(type_id),
                pooled,
            )
            alternatives.append((decryptor, result.profit))
            tried.append((result, choice))
            if best is None or _better(result, best[0]):
                best = (result, choice)
        if best is None:
            return ItemResult(info, None, flags=(Flag.NO_BLUEPRINT,))
        evaluation, choice = best
        others = sorted(
            (t for t in tried if t[1] is not choice and t[0].profit is not None),
            key=lambda t: -(t[0].profit or Decimal(0)),
        )
        return ItemResult(
            info,
            evaluation,
            invention=choice.results.get(recipe.blueprint_type_id),
            alternatives=tuple(alternatives) if len(alternatives) > 1 else (),
            flags=evaluation.flags,
            variants=tuple(
                ItemResult(
                    info,
                    ev,
                    invention=c.results.get(recipe.blueprint_type_id),
                    flags=ev.flags,
                )
                for ev, c in others
            ),
        )

    def obtainable(self, bp_id: int) -> bool:
        return self.can_invent(bp_id) or self.is_npc_seeded(bp_id) or self.settings.owns(bp_id)

    def can_invent(self, bp_id: int) -> bool:
        """Whether ``bp_id`` can be invented from something you can get.

        A T1 blueprint to copy must be NPC-sold or owned; Sleeper relics (T3)
        are bought on the market, so they always count. A blueprint listed as
        one you can't get isn't invented either.
        """
        if bp_id in self.settings.not_npc_seeded:
            return False
        for source in self.static.inventors.get(bp_id, ()):
            info = self.static.types.get(source)
            if info is not None and info.item.category_id == _RELIC_CATEGORY:
                return True
            if self.is_npc_seeded(source) or self.settings.owns(source):
                return True
        return False

    # -- listing --------------------------------------------------------------------

    def entries(self) -> list[CatalogEntry]:
        """Every published product that a blueprint can make, with listing metadata."""
        if self._entries is not None:
            return self._entries
        entries = []
        for type_id, (bp_id, activity) in self.static.producers.items():
            info = self.static.types.get(type_id)
            if info is None or not info.published:
                continue
            inventable = bool(self.static.inventors.get(bp_id))
            obtainable = self.obtainable(bp_id)
            entries.append(
                CatalogEntry(
                    info=info,
                    activity=activity,
                    blueprint_type_id=bp_id,
                    tech=_tech(info, self.static),
                    ship_class=ship_class(info.item, self.static, self.constants).value,
                    inventable=inventable,
                    obtainable=obtainable,
                )
            )
        entries.sort(key=lambda e: e.info.item.name)
        self._entries = entries
        return entries


def _better(a: Evaluation, b: Evaluation) -> bool:
    if a.profit is None:
        return False
    if b.profit is None:
        return True
    return a.profit > b.profit


def _tech(info: TypeInfo, static: StaticData) -> str:
    meta = str(static.meta_groups.get(info.meta_group_id or 0, ""))
    if meta in ("Tech II", "Tech III"):
        return meta.removeprefix("Tech ")
    if meta in ("Faction", "Storyline", "Officer", "Deadspace"):
        return meta.lower()
    if info.tech_level in (2, 3):
        return "II" if info.tech_level == 2 else "III"
    return "I"
