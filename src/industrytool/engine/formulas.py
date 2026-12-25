"""Industry formulas. Pure functions on Decimal; sources in FORMULAS.md."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

from industrytool.engine.constants import GameConstants, InventionConstants, MarketConstants
from industrytool.engine.types import Activity, Facility, Material, SecurityBand

_CENT = Decimal("0.01")
_ISK = Decimal(1)
_ONE = Decimal(1)


def security_band(security_status: Decimal, constants: GameConstants) -> SecurityBand:
    if security_status >= constants.security.highsec_min:
        return SecurityBand.HIGH
    if security_status > constants.security.lowsec_min:
        return SecurityBand.LOW
    return SecurityBand.NULL


def me_multiplier(me: int) -> Decimal:
    if not 0 <= me <= 10:
        raise ValueError(f"ME must be 0-10, got {me}")
    return _ONE - Decimal(me) / 100


def te_multiplier(te: int) -> Decimal:
    if not 0 <= te <= 20:
        raise ValueError(f"TE must be 0-20, got {te}")
    return _ONE - Decimal(te) / 100


def material_quantity(base_quantity: int, runs: int, multiplier: Decimal) -> int:
    """Units needed for a whole job.

    required = max(runs, ceil(round(runs * base * multiplier, 2))). Rounding is
    per job, not per run, and no material drops below one unit per run.
    Source: Qoi "Formulas for EVE Industry" v2.2; EVE University "Manufacturing".
    """
    if runs < 1:
        raise ValueError("runs must be at least 1")
    exact = (Decimal(runs) * Decimal(base_quantity) * multiplier).quantize(
        _CENT, rounding=ROUND_HALF_UP
    )
    return max(runs, int(exact.to_integral_value(rounding=ROUND_CEILING)))


def job_materials(
    materials: Iterable[Material], runs: int, multiplier: Decimal
) -> tuple[Material, ...]:
    return tuple(
        Material(m.type_id, material_quantity(m.quantity, runs, multiplier)) for m in materials
    )


def job_seconds(base_seconds: int, runs: int, multiplier: Decimal) -> Decimal:
    """Whole seconds: ceil(base x runs) x multiplier, rounded to nearest, ties to even.

    Source: EveGuru decompile notes (EVEGURU_FINDINGS.md, "Duration rounding").
    """
    base = (Decimal(base_seconds) * runs).to_integral_value(rounding=ROUND_CEILING)
    return (base * multiplier).to_integral_value(rounding=ROUND_HALF_EVEN)


def round_isk(value: Decimal) -> Decimal:
    """Whole ISK, halves away from zero, as the game rounds each part of a job cost."""
    return value.quantize(_ISK, rounding=ROUND_HALF_UP)


def estimated_item_value(
    materials: Iterable[Material], runs: int, adjusted_prices: Mapping[int, Decimal]
) -> tuple[Decimal, tuple[int, ...]]:
    """EIV: base (ME0, no bonus) quantities x adjusted prices.

    Returns the value and the type ids that had no adjusted price (counted as 0).
    """
    total = Decimal(0)
    missing: list[int] = []
    for m in materials:
        price = adjusted_prices.get(m.type_id)
        if price is None:
            missing.append(m.type_id)
            continue
        total += price * m.quantity * runs
    return round_isk(total), tuple(missing)


@dataclass(frozen=True)
class JobCost:
    eiv: Decimal
    system_cost: Decimal  # EIV x SCI x structure/rig cost bonus
    facility_tax: Decimal
    scc_surcharge: Decimal
    alpha_tax: Decimal

    @property
    def total(self) -> Decimal:
        return self.system_cost + self.facility_tax + self.scc_surcharge + self.alpha_tax


def job_cost(
    eiv: Decimal,
    activity: Activity,
    facility: Facility,
    cost_multiplier: Decimal,
    constants: GameConstants,
) -> JobCost:
    """Job cost = EIV x (SCI x cost bonus + facility tax + SCC [+ alpha tax]).

    Each part is rounded to whole ISK: the SCI part, then the structure/rig
    reduction of that part only, then tax, SCC and alpha tax on the base.
    Sources: EVE University "Manufacturing" (2026); EveGuru decompile notes. For
    invention and copying the caller passes the reduced base (2% of the EIV).
    """
    base = round_isk(eiv)
    sci = facility.cost_indices.get(activity, Decimal(0))
    jc = constants.job_cost
    sci_part = round_isk(base * sci)
    reduction = round_isk((1 - cost_multiplier) * sci_part)
    return JobCost(
        eiv=base,
        system_cost=sci_part - reduction,
        facility_tax=round_isk(base * facility.facility_tax),
        scc_surcharge=round_isk(base * jc.scc_surcharge),
        alpha_tax=round_isk(base * jc.alpha_clone_tax) if facility.alpha_clone else Decimal(0),
    )


def invention_chance(
    base_chance: Decimal,
    encryption_level: int,
    datacore_levels: tuple[int, int],
    decryptor_multiplier: Decimal,
    constants: InventionConstants,
) -> Decimal:
    """chance = base x (1 + enc/40 + (dc1 + dc2)/30) x decryptor, capped at 1."""
    skill = (
        _ONE
        + Decimal(encryption_level) / constants.encryption_divisor
        + Decimal(sum(datacore_levels)) / constants.datacore_divisor
    )
    return min(_ONE, base_chance * skill * decryptor_multiplier)


def sales_tax_rate(accounting_level: int, constants: MarketConstants) -> Decimal:
    return constants.sales_tax_base * (
        _ONE - constants.sales_tax_reduction_per_accounting_level * accounting_level
    )


def relist_fee_share(advanced_broker_relations_level: int, constants: MarketConstants) -> Decimal:
    """Share of the broker fee paid each time a sell order's price is lowered.

    Per EVE University "Trade": the fee on the new value, less 50% plus 6% per
    level of Advanced Broker Relations (a price rise also pays the full fee on
    the increase; undercutting only lowers prices).
    """
    discount = (
        constants.relist_discount_base
        + constants.relist_discount_per_advanced_broker_level * advanced_broker_relations_level
    )
    return max(Decimal(0), _ONE - discount)


def broker_fee_rate(
    broker_relations_level: int,
    faction_standing: Decimal,
    corp_standing: Decimal,
    constants: MarketConstants,
) -> Decimal:
    """NPC station broker fee. Unmodified standings, per EVE University "Tax"."""
    rate = (
        constants.broker_fee_base
        - constants.broker_fee_reduction_per_level * broker_relations_level
        - constants.broker_fee_reduction_per_faction_standing * faction_standing
        - constants.broker_fee_reduction_per_corp_standing * corp_standing
    )
    return max(Decimal(0), rate)
