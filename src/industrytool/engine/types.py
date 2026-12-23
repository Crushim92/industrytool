"""Plain data the engine works on. Built from the SDE and market data by callers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum


class Activity(StrEnum):
    MANUFACTURING = "manufacturing"
    REACTION = "reaction"
    INVENTION = "invention"
    COPYING = "copying"
    RESEARCH_MATERIAL = "research_material"
    RESEARCH_TIME = "research_time"


class Kind(StrEnum):
    """What a bonus changes."""

    MATERIAL = "material"
    TIME = "time"
    COST = "cost"


class SecurityBand(StrEnum):
    HIGH = "high"
    LOW = "low"
    NULL = "null"  # includes wormholes


@dataclass(frozen=True)
class Material:
    type_id: int
    quantity: int


@dataclass(frozen=True)
class Product:
    type_id: int
    quantity: int
    probability: Decimal | None = None


@dataclass(frozen=True)
class SkillRequirement:
    skill_id: int
    level: int


@dataclass(frozen=True)
class ActivitySpec:
    time: int  # seconds per run, before any bonus
    materials: tuple[Material, ...] = ()
    products: tuple[Product, ...] = ()
    skills: tuple[SkillRequirement, ...] = ()


@dataclass(frozen=True)
class Blueprint:
    type_id: int
    max_production_limit: int
    activities: Mapping[Activity, ActivitySpec]


@dataclass(frozen=True)
class Item:
    type_id: int
    name: str
    group_id: int
    category_id: int
    volume: Decimal  # m3 per unit, packaged where the item has a packaged volume


@dataclass(frozen=True)
class Bonus:
    """One multiplier from a structure or rig, already resolved for its security band.

    Applies to items whose group or category is listed; if both sets are empty
    it applies to every item of the activity.
    """

    activity: Activity
    kind: Kind
    multiplier: Decimal
    source: str  # human-readable, for the cost breakdown
    group_ids: frozenset[int] = frozenset()
    category_ids: frozenset[int] = frozenset()

    def applies_to(self, item: Item) -> bool:
        if not self.group_ids and not self.category_ids:
            return True
        return item.group_id in self.group_ids or item.category_id in self.category_ids


@dataclass(frozen=True)
class Facility:
    name: str
    bonuses: tuple[Bonus, ...]
    facility_tax: Decimal  # fraction, e.g. 0.01 for 1%
    cost_indices: Mapping[Activity, Decimal]  # the facility's system, per activity
    alpha_clone: bool = False

    def multiplier(self, activity: Activity, kind: Kind, item: Item) -> Decimal:
        result = Decimal(1)
        for bonus in self.bonuses:
            if bonus.activity == activity and bonus.kind == kind and bonus.applies_to(item):
                result *= bonus.multiplier
        return result


@dataclass(frozen=True)
class SkillEffect:
    """Time multiplier per trained level of a skill, e.g. Industry -4% -> 0.04."""

    time_reduction_per_level: Decimal
    activities: frozenset[Activity]
    # True: applies only when the blueprint lists the skill (T2 science skills).
    only_if_required: bool = False


@dataclass(frozen=True)
class Skills:
    levels: Mapping[int, int]  # skill type id -> trained level
    effects: Mapping[int, SkillEffect] = field(default_factory=dict)
    implant_time_multiplier: Mapping[Activity, Decimal] = field(default_factory=dict)

    def level(self, skill_id: int) -> int:
        return self.levels.get(skill_id, 0)

    def time_multiplier(
        self, activity: Activity, required: tuple[SkillRequirement, ...]
    ) -> Decimal:
        required_ids = {r.skill_id for r in required}
        result = self.implant_time_multiplier.get(activity, Decimal(1))
        for skill_id, effect in self.effects.items():
            if activity not in effect.activities:
                continue
            if effect.only_if_required and skill_id not in required_ids:
                continue
            result *= 1 - effect.time_reduction_per_level * self.level(skill_id)
        return result
