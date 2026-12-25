"""Invention (T2) and reverse engineering (T3): expected cost per invented run.

Both are the same game activity. T2 starts from a copy of a T1 original
(one copy run consumed per attempt); T3 consumes an ancient relic per attempt.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from industrytool.engine.constants import GameConstants
from industrytool.engine.formulas import (
    JobCost,
    estimated_item_value,
    invention_chance,
    job_cost,
    job_seconds,
)
from industrytool.engine.types import (
    Activity,
    Blueprint,
    Facility,
    Item,
    Kind,
    Material,
    Skills,
)


@dataclass(frozen=True)
class Decryptor:
    type_id: int | None  # None = no decryptor
    name: str
    probability_multiplier: Decimal
    me_modifier: int
    te_modifier: int
    runs_modifier: int


NO_DECRYPTOR = Decryptor(None, "No decryptor", Decimal(1), 0, 0, 0)


@dataclass(frozen=True)
class InventionInputs:
    source: Blueprint  # T1 blueprint, or the relic's blueprint record
    source_item: Item
    product_blueprint: Blueprint  # the T2/T3 blueprint that is invented
    product_item: Item  # what the invented blueprint manufactures
    is_relic: bool
    encryption_skill_ids: frozenset[int]


@dataclass(frozen=True)
class InventionResult:
    decryptor: Decryptor
    chance: Decimal
    runs_per_success: int
    me: int
    te: int
    datacore_cost: Decimal  # per attempt
    decryptor_cost: Decimal  # per attempt
    relic_cost: Decimal  # per attempt (T3)
    copy_job: JobCost | None  # per attempt (T2)
    invention_job: JobCost  # per attempt
    seconds_per_attempt: Decimal  # the copy job (T2) plus the invention job
    missing_prices: tuple[int, ...]
    # Consumed by each attempt: datacores, the decryptor, the relic (T3).
    materials: tuple[Material, ...] = ()
    invention_facility: str = ""
    copy_facility: str = ""  # empty for relics
    copy_seconds: Decimal = Decimal(0)  # the copy job's part of seconds_per_attempt
    # What each attempt starts from: the T1 blueprint to copy, or the relic (T3).
    source: str = ""
    # Most copies one copy job may make: the T1 blueprint's run limit (None: relics).
    copy_limit: int | None = None

    @property
    def cost_per_attempt(self) -> Decimal:
        copy = self.copy_job.total if self.copy_job else Decimal(0)
        return (
            self.datacore_cost
            + self.decryptor_cost
            + self.relic_cost
            + copy
            + self.invention_job.total
        )

    @property
    def cost_per_success(self) -> Decimal:
        return self.cost_per_attempt / self.chance if self.chance else Decimal(0)

    @property
    def cost_per_run(self) -> Decimal:
        """Expected invention cost carried by each manufacturing run of the copy."""
        return self.cost_per_success / self.runs_per_success


def invent(
    inputs: InventionInputs,
    decryptor: Decryptor,
    *,
    skills: Skills,
    invention_facility: Facility,
    copy_facility: Facility,
    buy_price: Mapping[int, Decimal],
    adjusted_price: Mapping[int, Decimal],
    constants: GameConstants,
) -> InventionResult | None:
    """Expected cost of one invention attempt and of each run it yields.

    Returns None if the source blueprint cannot invent the product blueprint.
    """
    spec = inputs.source.activities.get(Activity.INVENTION)
    if spec is None:
        return None
    product = next(
        (p for p in spec.products if p.type_id == inputs.product_blueprint.type_id), None
    )
    if product is None or product.probability is None:
        return None
    manufacturing = inputs.product_blueprint.activities.get(Activity.MANUFACTURING)
    if manufacturing is None:
        return None

    encryption = [s for s in spec.skills if s.skill_id in inputs.encryption_skill_ids]
    datacore = [s for s in spec.skills if s.skill_id not in inputs.encryption_skill_ids]
    enc_level = skills.level(encryption[0].skill_id) if encryption else 0
    dc_levels = (*(skills.level(s.skill_id) for s in datacore[:2]), 0, 0)
    chance = invention_chance(
        product.probability,
        enc_level,
        (dc_levels[0], dc_levels[1]),
        decryptor.probability_multiplier,
        constants.invention,
    )

    missing: list[int] = []

    def price(type_id: int) -> Decimal:
        value = buy_price.get(type_id)
        if value is None:
            missing.append(type_id)
            return Decimal(0)
        return value

    datacores = sum((price(m.type_id) * m.quantity for m in spec.materials), Decimal(0))
    decryptor_cost = price(decryptor.type_id) if decryptor.type_id is not None else Decimal(0)
    relic_cost = price(inputs.source.type_id) if inputs.is_relic else Decimal(0)

    jc = constants.job_cost
    product_eiv, missing_adj = estimated_item_value(manufacturing.materials, 1, adjusted_price)
    missing.extend(missing_adj)
    inv_mult = invention_facility.multiplier(Activity.INVENTION, Kind.COST, inputs.product_item)
    invention_job = job_cost(
        product_eiv * jc.invention_eiv_fraction,
        Activity.INVENTION,
        invention_facility,
        inv_mult,
        constants,
    )

    copy_job: JobCost | None = None
    copy_seconds = Decimal(0)
    if not inputs.is_relic:
        source_mfg = inputs.source.activities.get(Activity.MANUFACTURING)
        copying = inputs.source.activities.get(Activity.COPYING)
        if source_mfg is not None:
            source_eiv, missing_src = estimated_item_value(source_mfg.materials, 1, adjusted_price)
            missing.extend(missing_src)
            copy_mult = copy_facility.multiplier(Activity.COPYING, Kind.COST, inputs.source_item)
            copy_job = job_cost(
                source_eiv * jc.copying_eiv_fraction,
                Activity.COPYING,
                copy_facility,
                copy_mult,
                constants,
            )
        if copying is not None:
            copy_seconds = job_seconds(
                copying.time,
                1,
                copy_facility.multiplier(Activity.COPYING, Kind.TIME, inputs.source_item)
                * skills.time_multiplier(Activity.COPYING, copying.skills),
            )

    inv_seconds = job_seconds(
        spec.time,
        1,
        invention_facility.multiplier(Activity.INVENTION, Kind.TIME, inputs.product_item)
        * skills.time_multiplier(Activity.INVENTION, spec.skills),
    )

    return InventionResult(
        decryptor=decryptor,
        chance=chance,
        runs_per_success=max(1, product.quantity + decryptor.runs_modifier),
        me=max(0, min(10, constants.invention.base_me + decryptor.me_modifier)),
        te=max(0, min(20, constants.invention.base_te + decryptor.te_modifier)),
        datacore_cost=datacores,
        decryptor_cost=decryptor_cost,
        relic_cost=relic_cost,
        copy_job=copy_job,
        invention_job=invention_job,
        seconds_per_attempt=inv_seconds + copy_seconds,
        missing_prices=tuple(dict.fromkeys(missing)),
        materials=(
            *spec.materials,
            *((Material(decryptor.type_id, 1),) if decryptor.type_id is not None else ()),
            *((Material(inputs.source.type_id, 1),) if inputs.is_relic else ()),
        ),
        invention_facility=invention_facility.name,
        copy_facility="" if inputs.is_relic else copy_facility.name,
        copy_seconds=copy_seconds,
        source=inputs.source_item.name,
        copy_limit=None if inputs.is_relic else inputs.source.max_production_limit or None,
    )
