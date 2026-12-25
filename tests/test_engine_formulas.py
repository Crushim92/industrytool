"""Engine formulas against hand-worked numbers (see FORMULAS.md for sources)."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from industrytool.config import load_game_constants
from industrytool.engine.formulas import (
    broker_fee_rate,
    estimated_item_value,
    invention_chance,
    job_cost,
    material_quantity,
    me_multiplier,
    sales_tax_rate,
    security_band,
    te_multiplier,
)
from industrytool.engine.types import (
    Activity,
    Facility,
    Material,
    SecurityBand,
    SkillEffect,
    SkillRequirement,
    Skills,
)

GAME = load_game_constants()


def test_material_quantity_combines_me_structure_and_rig_then_rounds_up() -> None:
    # 10 runs x 100 x ME10 0.9 x Raitaru 0.99 x null-sec T1 rig (1 - 2% x 2.1)
    mult = me_multiplier(10) * D("0.99") * (1 - D("0.02") * D("2.1"))
    assert 1000 * mult == D("853.578")
    assert material_quantity(100, 10, mult) == 854


def test_material_quantity_never_below_one_per_run() -> None:
    assert material_quantity(1, 10, D("0.9")) == 10  # 9 would be below one per run


def test_material_quantity_rounds_to_two_places_before_ceiling() -> None:
    assert material_quantity(1, 1, D("100.004")) == 100  # 100.00 -> 100
    assert material_quantity(1, 1, D("100.005")) == 101  # 100.01 -> 101


def test_material_quantity_is_per_job_not_per_run() -> None:
    # per run: ceil(1 x 0.9) = 1 -> 10 units; per job: ceil(10 x 9 x 0.9 = 81) = 81
    assert material_quantity(9, 10, D("0.9")) == 81


def test_me_and_te_ranges() -> None:
    assert me_multiplier(0) == 1 and te_multiplier(20) == D("0.8")
    with pytest.raises(ValueError):
        me_multiplier(11)
    with pytest.raises(ValueError):
        te_multiplier(21)


def test_estimated_item_value_uses_base_quantities_and_reports_missing() -> None:
    eiv, missing = estimated_item_value(
        [Material(34, 1000), Material(35, 100), Material(36, 5)], 2, {34: D("4"), 35: D("10")}
    )
    assert eiv == D("10000")  # (1000 x 4 + 100 x 10) x 2 runs
    assert missing == (36,)


def test_job_cost_formula() -> None:
    facility = Facility("x", (), D("0.01"), {Activity.MANUFACTURING: D("0.05")})
    cost = job_cost(D("1000000"), Activity.MANUFACTURING, facility, D("0.97"), GAME)
    assert cost.system_cost == D("48500")  # EIV x SCI x structure bonus
    assert cost.facility_tax == D("10000")
    assert cost.scc_surcharge == D("40000")  # 4%
    assert cost.alpha_tax == 0
    assert cost.total == D("98500")


def test_job_cost_alpha_tax() -> None:
    facility = Facility("x", (), D(0), {}, alpha_clone=True)
    # 0.25% of 1000 = 2.5, whole ISK rounding halves away from zero -> 3
    assert job_cost(D("1000"), Activity.MANUFACTURING, facility, D(1), GAME).alpha_tax == D("3")


def test_invention_chance() -> None:
    # destroyer 30% x (1 + 5/40 + 10/30) x Parity 1.5 = 65.625%
    chance = invention_chance(D("0.30"), 5, (5, 5), D("1.5"), GAME.invention)
    assert chance.quantize(D("0.00001")) == D("0.65625")
    assert invention_chance(D("0.9"), 5, (5, 5), D("1.9"), GAME.invention) == 1  # capped


def test_market_fees() -> None:
    assert sales_tax_rate(5, GAME.market) == D("0.03375")  # 7.5% x (1 - 0.55)
    assert sales_tax_rate(0, GAME.market) == D("0.075")
    assert broker_fee_rate(5, D(0), D(0), GAME.market) == D("0.015")
    assert broker_fee_rate(5, D(10), D(10), GAME.market) == D("0.010")


def test_security_bands() -> None:
    assert security_band(D("0.45"), GAME) == SecurityBand.HIGH
    assert security_band(D("0.449"), GAME) == SecurityBand.LOW
    assert security_band(D("0.0"), GAME) == SecurityBand.NULL
    # Wormhole systems are -0.99 down to -0.0003 in the SDE; they use null-sec rig bonuses.
    assert security_band(D("-0.000298"), GAME) == SecurityBand.NULL
    assert security_band(D("-0.99"), GAME) == SecurityBand.NULL
    assert security_band(D("-1.0"), GAME) == SecurityBand.NULL


def test_skill_time_multiplier() -> None:
    mfg = frozenset({Activity.MANUFACTURING})
    skills = Skills(
        levels={1: 5, 2: 5, 3: 4},
        effects={
            1: SkillEffect(D("0.04"), mfg),  # Industry
            2: SkillEffect(D("0.03"), mfg),  # Advanced Industry
            3: SkillEffect(D("0.01"), mfg, only_if_required=True),  # science skill
        },
    )
    assert skills.time_multiplier(Activity.MANUFACTURING, ()) == D("0.80") * D("0.85")
    required = (SkillRequirement(3, 1),)
    assert skills.time_multiplier(Activity.MANUFACTURING, required) == D("0.68") * D("0.96")
    assert skills.time_multiplier(Activity.REACTION, ()) == 1


def test_relisting_pays_part_of_the_broker_fee_again() -> None:
    from industrytool.engine.evaluate import MarketSettings, sale_costs
    from industrytool.engine.formulas import relist_fee_share

    # 50% + 6% per level of Advanced Broker Relations off: 20% of the fee at level V.
    assert relist_fee_share(5, GAME.market) == D("0.20")
    assert relist_fee_share(0, GAME.market) == D("0.50")
    # 1.5% broker fee at Broker Relations V; two price changes add 2 x 20% of it.
    _, broker, _ = sale_costs(D(1000), D(0), MarketSettings(relists_per_sale=D(2)), GAME)
    assert broker == D(1000) * D("0.015") * D("1.4")
    _, none, _ = sale_costs(D(1000), D(0), MarketSettings(), GAME)
    assert none == D(15)
    # Selling into buy orders: no order, no fee, no relists.
    instant = MarketSettings(relists_per_sale=D(2), sell_with_order=False)
    assert sale_costs(D(1000), D(0), instant, GAME)[1] == 0
