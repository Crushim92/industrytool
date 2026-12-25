"""Game constants not found in the SDE. Loaded from ``config/game.yaml`` by
``industrytool.config.load_game_constants`` (the engine itself does no I/O)."""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class JobCostConstants(_Section):
    scc_surcharge: Decimal
    alpha_clone_tax: Decimal
    npc_facility_tax: Decimal
    default_cost_index: Decimal
    invention_eiv_fraction: Decimal
    copying_eiv_fraction: Decimal


class InventionConstants(_Section):
    encryption_divisor: int
    datacore_divisor: int
    base_me: int
    base_te: int
    decryptor_group: str


class MarketConstants(_Section):
    sales_tax_base: Decimal
    sales_tax_reduction_per_accounting_level: Decimal
    broker_fee_base: Decimal
    broker_fee_reduction_per_level: Decimal
    broker_fee_reduction_per_faction_standing: Decimal
    broker_fee_reduction_per_corp_standing: Decimal
    upwell_broker_fee_base: Decimal
    relist_discount_base: Decimal
    relist_discount_per_advanced_broker_level: Decimal


class SecurityConstants(_Section):
    highsec_min: Decimal
    lowsec_min: Decimal


class SkillTimeEffect(_Section):
    activities: tuple[str, ...]
    only_if_required: bool = False


class SkillConstants(_Section):
    time_effects: dict[str, SkillTimeEffect]
    encryption_skill_suffix: str


class ShipClassConstants(_Section):
    capital_groups: tuple[str, ...]
    supercapital_groups: tuple[str, ...]
    highsec_capital_groups: tuple[str, ...]
    capital_structures: tuple[str, ...]
    supercapital_structures: tuple[str, ...]


class FacilityRuleConstants(_Section):
    reactions_need_structure: bool
    reactions_allowed_in_highsec: bool


class GameConstants(_Section):
    job_cost: JobCostConstants
    invention: InventionConstants
    market: MarketConstants
    security: SecurityConstants
    skills: SkillConstants
    ship_classes: ShipClassConstants
    facility_rules: FacilityRuleConstants
