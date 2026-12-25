"""Catalog: SDE bonus data -> facilities, skills, blueprint access, invention, profit."""

from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest

from industrytool.catalog.catalog import Catalog, Prices
from industrytool.catalog.facilities import SettingsError, resolve_facility
from industrytool.catalog.planning import ProjectItem, decryptor_options, plan_project
from industrytool.catalog.settings import (
    FacilitySettings,
    InventionSettings,
    PriceSide,
    Settings,
)
from industrytool.catalog.static import StaticData
from industrytool.config import load_game_constants
from industrytool.engine.build import Decision, Flag
from industrytool.engine.formulas import broker_fee_rate
from industrytool.engine.plan import PlanError
from industrytool.engine.types import Activity, Kind
from industrytool.sde.importer import ReleaseInfo, build_database
from tests import sde_fixture as fx

GAME = load_game_constants()


@pytest.fixture(scope="module")
def static(tmp_path_factory: pytest.TempPathFactory) -> StaticData:
    base = tmp_path_factory.mktemp("sde")
    files = fx.write_tables(base / "tables")
    db = base / "sde.sqlite3"
    build_database(files, db, ReleaseInfo("r1", 1, "2026-12-16"), min_rows={})
    return StaticData(db)


PRICES = Prices(
    buy={
        fx.TRITANIUM: D("4"),
        fx.PYERITE: D("15"),
        fx.MORPHITE: D("10000"),
        fx.DATACORE_A: D("50000"),
        fx.DATACORE_B: D("50000"),
        fx.DECRYPTOR: D("1000000"),
        fx.GAS: D("100"),
        fx.MOD_T1: D("1000000"),  # expensive to buy: building it wins
    },
    sell={
        fx.MOD_T1: D("20000"),
        fx.MOD_T2: D("1000000"),
        fx.SHIP: D("200000"),
        fx.REACTION_OUT: D("10"),
    },
    adjusted={
        fx.TRITANIUM: D("3"),
        fx.PYERITE: D("12"),
        fx.MORPHITE: D("8000"),
        fx.MOD_T1: D("5000"),
        fx.GAS: D("80"),
    },
    average={},
    cost_indices={
        fx.JITA: {a: D("0.01") for a in Activity},
        fx.NULLSEC: {a: D("0.02") for a in Activity},
    },
)


def ec_settings(**extra: Any) -> Settings:
    return Settings(
        facilities=[
            FacilitySettings(
                name="null EC",
                structure="Raitaru",
                rigs=["Standup M-Set Equipment Manufacturing Material Efficiency I"],
                system="Nullsec",
                tax=D("0.01"),
                activities=[Activity.MANUFACTURING, Activity.INVENTION, Activity.COPYING],
            ),
            FacilitySettings(
                name="Tatara",
                structure="Tatara",
                rigs=["Standup L-Set Reactor Efficiency II"],
                system="Nullsec",
                tax=D("0.01"),
                activities=[Activity.REACTION],
            ),
        ],
        **extra,
    )


def test_structure_and_rig_bonuses_come_from_sde(static: StaticData) -> None:
    spec = ec_settings().facilities[0]
    resolved = resolve_facility(spec, static, PRICES.cost_indices, GAME)
    by_source = {(b.source, b.activity, b.kind): b for b in resolved.facility.bonuses}
    assert by_source[("Raitaru", Activity.MANUFACTURING, Kind.MATERIAL)].multiplier == D("0.99")
    assert by_source[("Raitaru", Activity.MANUFACTURING, Kind.TIME)].multiplier == D("0.85")
    assert by_source[("Raitaru", Activity.MANUFACTURING, Kind.COST)].multiplier == D("0.97")
    rig = by_source[(spec.rigs[0], Activity.MANUFACTURING, Kind.MATERIAL)]
    assert rig.multiplier == D("0.958")  # 1 - 2% x null-sec 2.1
    assert 7 in rig.category_ids  # Equipment filter
    assert resolved.facility.cost_indices[Activity.MANUFACTURING] == D("0.02")


def test_rig_without_security_multiplier_is_noted(static: StaticData) -> None:
    spec = FacilitySettings(
        name="hs",
        structure="Tatara",
        rigs=["Standup L-Set Reactor Efficiency II"],
        system="Jita",
        activities=[Activity.REACTION],
    )
    resolved = resolve_facility(spec, static, {}, GAME)
    assert resolved.notes and "no effect in high sec" in resolved.notes[0]


def test_unknown_names_are_errors(static: StaticData) -> None:
    with pytest.raises(SettingsError):
        resolve_facility(
            FacilitySettings(name="x", system="Nowhere", activities=[]), static, {}, GAME
        )
    with pytest.raises(SettingsError):
        resolve_facility(
            FacilitySettings(name="x", structure="Nope", system="Jita", activities=[]),
            static,
            {},
            GAME,
        )


def test_t1_module_in_rigged_null_structure(static: StaticData) -> None:
    catalog = Catalog(static, ec_settings(), PRICES, GAME)
    result = catalog.evaluate(fx.MOD_T1, runs=10)
    assert result is not None and result.evaluation is not None
    plan = result.evaluation.plan
    trit = next(n for n in plan.inputs if n.item.type_id == fx.TRITANIUM)
    # 10 x 1000 x 0.9 (ME10) x 0.99 (Raitaru) x 0.958 (rig) = 8535.78 -> 8536
    assert trit.quantity == 8536
    # EIV = 10 x (1000 x 3 + 100 x 12) = 42000. Each part in whole ISK:
    # SCI part 42000 x 2% = 840, less the Raitaru's 3% of it (25.2 -> 25) = 815;
    # tax 1% = 420; SCC 4% = 1680. Total 2915.
    assert plan.job.eiv == D("42000")
    assert plan.job.system_cost == D("815")
    assert plan.job.total == D("2915")
    # time: 600 x 10 x 0.8 (TE20) x 0.85 (Raitaru) x 0.8 (Industry V) x 0.85 (Adv. Ind. V)
    assert plan.seconds == 2774  # 2774.4 to the nearest second


def test_reaction_needs_low_sec_refinery(static: StaticData) -> None:
    catalog = Catalog(static, ec_settings(), PRICES, GAME)
    result = catalog.evaluate(fx.REACTION_OUT, runs=1)
    assert result is not None and result.evaluation is not None
    plan = result.evaluation.plan
    assert plan.facility == "Tatara"
    assert plan.inputs[0].quantity == 98  # 100 x (1 - 2.4% x 1.1) = 97.36 -> 98
    # time: 10800 x Tatara 0.75 x rig (1 - 24% x 1.1) x Reactions V 0.8
    assert plan.seconds == 4769  # 10800 x 0.75 x 0.736 x 0.8 = 4769.28, nearest second

    npc = Catalog(static, Settings(), PRICES, GAME)  # default: Jita NPC station only
    result = npc.evaluate(fx.REACTION_OUT, runs=1)
    assert result is not None and result.evaluation is not None
    assert Flag.NO_FACILITY in result.evaluation.flags


def test_faction_blueprint_is_not_assumed_owned(static: StaticData) -> None:
    catalog = Catalog(static, ec_settings(), PRICES, GAME)
    entries = {e.info.item.type_id: e for e in catalog.entries()}
    assert entries[fx.MOD_T1].obtainable and entries[fx.SHIP].obtainable
    assert not entries[fx.FACTION_MOD].obtainable
    assert entries[fx.MOD_T2].inventable and entries[fx.MOD_T2].tech == "II"
    owned = Catalog(static, ec_settings(owned_blueprints=[fx.FACTION_MOD_BP]), PRICES, GAME)
    assert {e.info.item.type_id: e for e in owned.entries()}[fx.FACTION_MOD].obtainable


def test_structure_tech_i_blueprints_are_npc_sold(static: StaticData) -> None:
    """Upwell rigs and modules have their own T1 meta group ("Structure Tech I")."""
    import copy
    from dataclasses import replace

    structure = copy.copy(static)
    structure.meta_groups = {**static.meta_groups, 54: "Structure Tech I"}
    structure.types = dict(static.types)
    for t in (fx.MOD_T1, fx.MOD_T1_BP):
        structure.types[t] = replace(static.types[t], meta_group_id=54)
    assert Catalog(structure, ec_settings(), PRICES, GAME).is_npc_seeded(fx.MOD_T1_BP)
    # Without the name it's an unknown meta group: not taken as NPC-sold.
    del structure.meta_groups[54]
    assert not Catalog(structure, ec_settings(), PRICES, GAME).is_npc_seeded(fx.MOD_T1_BP)


def test_invention_needs_a_t1_blueprint_you_can_get(static: StaticData) -> None:
    """A T2 invented from an LP-store T1 blueprint isn't obtainable unless you own it."""
    lp_store = ec_settings(not_npc_seeded=[fx.MOD_T1_BP])
    catalog = Catalog(static, lp_store, PRICES, GAME)
    entries = {e.info.item.type_id: e for e in catalog.entries()}
    assert not entries[fx.MOD_T1].obtainable and not entries[fx.MOD_T2].obtainable
    assert catalog.blueprint_access(fx.MOD_T2_BP) is None
    # Owning the T1 blueprint (copies bought from the store) makes the T2 inventable.
    owned = ec_settings(not_npc_seeded=[fx.MOD_T1_BP], owned_blueprints=[fx.MOD_T1_BP])
    catalog = Catalog(static, owned, PRICES, GAME)
    assert {e.info.item.type_id: e for e in catalog.entries()}[fx.MOD_T2].obtainable
    access = catalog.blueprint_access(fx.MOD_T2_BP)
    assert access is not None and "invented" in access.description
    # Listing the T2 blueprint itself works too.
    t2_listed = Catalog(static, ec_settings(not_npc_seeded=[fx.MOD_T2_BP]), PRICES, GAME)
    entries = {e.info.item.type_id: e for e in t2_listed.entries()}
    assert entries[fx.MOD_T1].obtainable and not entries[fx.MOD_T2].obtainable
    # Planning assumes blueprints owned, so it still invents.
    assumed = Catalog(static, lp_store, PRICES, GAME, assume_owned=True)
    access = assumed.blueprint_access(fx.MOD_T2_BP)
    assert access is not None and "invented" in access.description


def test_only_current_decryptors_are_offered(static: StaticData) -> None:
    catalog = Catalog(static, ec_settings(), PRICES, GAME)
    names = [d.name for d in catalog.decryptors]
    assert names == ["No decryptor", "Accelerant Decryptor"]


def test_t2_invention_cost_per_run(static: StaticData) -> None:
    settings = ec_settings(invention=InventionSettings(decryptor="none"))
    catalog = Catalog(static, settings, PRICES, GAME)
    inv = catalog.invention(fx.MOD_T2_BP, catalog.decryptors[0])
    assert inv is not None
    # 34% x (1 + 5/40 + (5 + 5)/30)
    assert inv.chance.quantize(D("0.000001")) == D("0.495833")
    assert inv.runs_per_success == 10 and (inv.me, inv.te) == (2, 4)
    assert inv.datacore_cost == D("200000")  # 2 x 50k + 2 x 50k
    # invention job: 2% of the T2 product's EIV (1 x 5000 + 10 x 8000 = 85000)
    assert inv.invention_job.eiv == D("1700")
    # copy job: 2% of the T1 product's EIV (1000 x 3 + 100 x 12 = 4200)
    assert inv.copy_job is not None and inv.copy_job.eiv == D("84")
    expected = (D("200000") + inv.invention_job.total + inv.copy_job.total) / inv.chance / 10
    assert inv.cost_per_run == expected


def test_optimal_decryptor_picks_highest_profit(static: StaticData) -> None:
    catalog = Catalog(static, ec_settings(), PRICES, GAME)
    result = catalog.evaluate(fx.MOD_T2, runs=1)
    assert result is not None and result.evaluation is not None
    assert len(result.alternatives) == 2
    best_profit = max(p for _, p in result.alternatives if p is not None)
    assert result.evaluation.profit == best_profit
    plan = result.evaluation.plan
    assert plan.blueprint_description.startswith("invented")
    t1 = next(n for n in plan.inputs if n.item.type_id == fx.MOD_T1)
    assert t1.decision == Decision.BUILD  # 1M to buy vs a few k to build
    # The other decryptor is kept as a variant, with its own invention result.
    (other,) = result.variants
    assert result.invention is not None and other.invention is not None
    assert other.invention.decryptor != result.invention.decryptor
    assert other.evaluation is not None and other.evaluation.profit is not None
    assert other.evaluation.profit <= best_profit


def test_custom_prices_override_market(static: StaticData) -> None:
    settings = ec_settings()
    settings.market.custom_prices = {fx.MOD_T1: D("123")}
    catalog = Catalog(static, settings, PRICES, GAME)
    assert catalog.buy_price[fx.MOD_T1] == D("123")
    settings.market.use_custom_prices = False
    assert Catalog(static, settings, PRICES, GAME).buy_price[fx.MOD_T1] == D("1000000")


def test_search(static: StaticData) -> None:
    names = [t.item.name for t in static.search("damage")]
    assert names[:2] == ["Damage Control I", "Damage Control I Blueprint"]
    assert static.search("  ") == []


def test_static_refuses_old_schema(static: StaticData, tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE meta (key TEXT, value TEXT)")
    conn.execute("INSERT INTO meta VALUES ('schema_version', '1')")
    conn.commit()
    conn.close()
    with pytest.raises(RuntimeError, match="sde update"):
        StaticData(db)


@pytest.mark.parametrize(
    ("structure", "system", "hull", "message"),
    [
        ("Raitaru", "Nullsec", "capital", "can't fit a Capital Shipyard"),
        ("Azbel", "Nullsec", "supercapital", "supercapitals need a Sotiyo"),
        ("Sotiyo", "Lowsec", "supercapital", "sovereign null sec"),
        (None, "Nullsec", "supercapital", "supercapitals need a Sotiyo"),
    ],
)
def test_hull_rules_refuse_impossible_facilities(
    static: StaticData, structure: str | None, system: str, hull: str, message: str
) -> None:
    spec = FacilitySettings.model_validate(
        {
            "name": "x",
            "structure": structure,
            "system": system,
            "activities": ["manufacturing"],
            "ship_classes": ["standard", hull],
        }
    )
    with pytest.raises(SettingsError, match=message):
        resolve_facility(spec, static, {}, GAME)


def test_capitals_allowed_in_npc_station_and_large_structures(static: StaticData) -> None:
    # Passes the hull check; the fixture SDE has no Azbel, so only the
    # structure lookup that follows can fail.
    npc = FacilitySettings.model_validate(
        {
            "name": "x",
            "system": "Lowsec",
            "activities": ["manufacturing"],
            "ship_classes": ["standard", "capital"],
        }
    )
    resolve_facility(npc, static, {}, GAME)
    azbel = npc.model_copy(update={"structure": "'Moreau' Fortizar"})
    with pytest.raises(SettingsError, match="unknown structure"):
        resolve_facility(azbel, static, {}, GAME)


def test_plan_project_invents_and_uses_stock(static: StaticData) -> None:
    settings = ec_settings(invention=InventionSettings(decryptor="none"))
    catalog = Catalog(static, settings, PRICES, GAME, assume_owned=True)
    project = plan_project(
        catalog, [ProjectItem(fx.MOD_T2, 20, "none")], {"null EC": {fx.MOD_T1: 1}}
    )
    p = project.plan
    t2 = next(s for s in p.steps if s.item.type_id == fx.MOD_T2)
    assert t2.runs_per_job == (10, 10)  # two invented 10-run copies
    t1 = next(s for s in p.steps if s.item.type_id == fx.MOD_T1)
    # 1 per run x 0.98 (ME2) x 0.99 x 0.958 -> 9.29 -> 10 per job; 20 needed, 1 in stock
    assert (t1.needed, t1.from_stock, t1.runs_per_job) == (20, 1, (19,))
    inv = p.inventions[0]
    # 2 copies at 49.58%: P(>=2 of 6) = 0.886, P(>=2 of 7) = 0.934
    assert (inv.copies, inv.attempts, inv.site, inv.unused_runs) == (2, 7, "null EC", 0)
    buys = {x.item.type_id: x.quantity for x in p.purchases}
    assert buys[fx.DATACORE_A] == 14 and buys[fx.DATACORE_B] == 14
    assert project.revenue == D("20000000")
    assert project.profit is not None and project.profit_cash is not None
    assert project.profit == project.profit_cash - p.stock_value


def test_plan_project_decryptor_per_item(static: StaticData) -> None:
    catalog = Catalog(static, ec_settings(), PRICES, GAME, assume_owned=True)
    # 5 units with Accelerant (+1 run -> 11-run copy): one copy, 6 runs unused
    project = plan_project(catalog, [ProjectItem(fx.MOD_T2, 5, "Accelerant Decryptor")], {})
    inv = project.plan.inventions[0]
    assert inv.decryptor == "Accelerant Decryptor"
    assert (inv.copies, inv.runs_per_copy, inv.unused_runs) == (1, 11, 6)
    assert project.sales[0].decryptor is not None
    with pytest.raises(PlanError):
        plan_project(catalog, [ProjectItem(fx.MOD_T2, 5, "Nonsense")], {})


def test_maximize_profit_picks_the_best_estimate(static: StaticData) -> None:
    catalog = Catalog(static, ec_settings(), PRICES, GAME, assume_owned=True)
    options = decryptor_options(catalog, fx.MOD_T2, 5)
    assert [d.name for d, _, _ in options] == ["No decryptor", "Accelerant Decryptor"]
    best = max((p, d.name) for d, _, p in options if p is not None)[1]
    project = plan_project(catalog, [ProjectItem(fx.MOD_T2, 5)], {})
    assert project.sales[0].decryptor is not None
    assert project.sales[0].decryptor.name == best


def test_thukker_rig_uses_its_own_material_bonus(static: StaticData) -> None:
    spec = (
        ec_settings()
        .facilities[0]
        .model_copy(update={"rigs": ["Standup M-Set Thukker Equipment Efficiency"]})
    )
    resolved = resolve_facility(spec, static, PRICES.cost_indices, GAME)
    rig = next(b for b in resolved.facility.bonuses if b.source == spec.rigs[0])
    assert rig.multiplier == D("0.9223")  # 1 - 3.7% x null-sec 2.1, not the -2% one


def test_system_without_listed_index_gets_the_default(static: StaticData) -> None:
    spec = ec_settings().facilities[0]
    resolved = resolve_facility(spec, static, {}, GAME)
    assert resolved.facility.cost_indices[Activity.MANUFACTURING] == D("0.0014")


def test_buying_through_buy_orders_adds_the_broker_fee(static: StaticData) -> None:
    settings = ec_settings()
    settings.market.input_price = PriceSide.BUY
    settings.market.custom_prices = {fx.MOD_T1: D("123")}
    catalog = Catalog(static, settings, PRICES, GAME)
    m = settings.market
    rate = broker_fee_rate(
        m.broker_relations_level, m.faction_standing, m.corp_standing, GAME.market
    )
    assert catalog.buy_price[fx.TRITANIUM] == D("4") * (1 + rate)
    assert catalog.buy_price[fx.MOD_T1] == D("123")  # custom prices are taken as given


def test_selling_into_buy_orders_pays_no_broker_fee(static: StaticData) -> None:
    settings = ec_settings()
    assert Catalog(static, settings, PRICES, GAME).market.sell_with_order
    settings.market.output_price = PriceSide.BUY
    catalog = Catalog(static, settings, PRICES, GAME)
    assert not catalog.market.sell_with_order
    result = catalog.evaluate(fx.MOD_T1, 1)
    ev = result.evaluation if result else None
    assert ev is not None and ev.broker_fee == 0


def test_shipping_materials_in(static: StaticData) -> None:
    settings = ec_settings(invention=InventionSettings(decryptor="none"))
    plain = Catalog(static, settings, PRICES, GAME, assume_owned=True)
    settings.market.shipping_in_per_m3 = D("1000")
    shipped = Catalog(static, settings, PRICES, GAME, assume_owned=True)

    before, after = plain.evaluate(fx.MOD_T1, 1), shipped.evaluate(fx.MOD_T1, 1)
    a = after.evaluation if after else None
    b = before.evaluation if before else None
    assert a is not None and b is not None
    assert a.shipping is not None and b.shipping is not None
    assert a.shipping > b.shipping

    items = [ProjectItem(fx.MOD_T2, 10, "none")]
    project = plan_project(shipped, items, {})
    volume = sum((x.volume for x in project.plan.purchases), D(0))
    assert volume > 0 and project.shipping_in == volume * 1000
    base = plan_project(plain, items, {})
    assert base.profit_cash is not None and project.profit_cash is not None
    assert project.profit_cash == base.profit_cash - project.shipping_in


def test_no_orders_at_hub_falls_back_to_ccp_average(static: StaticData) -> None:
    from dataclasses import replace

    sell = {k: v for k, v in PRICES.sell.items() if k != fx.MOD_T2}
    prices = replace(PRICES, sell=sell, average={fx.MOD_T2: D("900000"), fx.MOD_T1: D("1")})
    catalog = Catalog(static, ec_settings(), prices, GAME, assume_owned=True)
    assert catalog.sell_price[fx.MOD_T2] == D("900000")
    assert catalog.sell_price[fx.MOD_T1] == D("20000")  # real orders win
    assert catalog.sell_from_average == {fx.MOD_T2}
    project = plan_project(catalog, [ProjectItem(fx.MOD_T2, 5, "none")], {})
    assert project.sales[0].average_price and project.revenue == D("4500000")

    settings = ec_settings()
    settings.market.custom_prices = {fx.MOD_T2: D("123")}
    custom = Catalog(static, settings, prices, GAME, assume_owned=True)
    assert custom.sell_price[fx.MOD_T2] == D("123")  # custom prices win
    assert not custom.sell_from_average


@pytest.mark.parametrize("mode", ["cheapest", "build", "buy"])
def test_item_cost_equals_a_one_item_project(static: StaticData, mode: str) -> None:
    """The item table and a project must cost the same build the same way."""
    from industrytool.catalog.settings import set_input_mode

    settings = ec_settings()
    set_input_mode(settings, mode)
    catalog = Catalog(static, settings, PRICES, GAME, assume_owned=True)
    checked = 0
    for entry in catalog.entries():
        if entry.inventable:
            continue  # the table charges expected invention; a project whole copies
        type_id = entry.info.item.type_id
        result = catalog.evaluate(type_id, 1)
        ev = result.evaluation if result else None
        if ev is None or ev.cost is None:
            continue
        project = plan_project(
            catalog,
            [ProjectItem(type_id, ev.quantity)],
            {},
            build_all=settings.build_all,
            max_job_seconds=catalog.max_job_seconds(),
        )
        assert project.plan.cash_cost == ev.cost, entry.info.item.name
        checked += 1
    assert checked >= 3


@pytest.mark.parametrize("mode", ["cheapest", "build", "buy"])
def test_excess_from_the_tree_matches_the_pooled_leftovers(static: StaticData, mode: str) -> None:
    """The table's Excess column (tree, when pooling is skipped) agrees with the pooled plan."""
    from industrytool.catalog.settings import set_input_mode

    settings = ec_settings()
    set_input_mode(settings, mode)
    catalog = Catalog(static, settings, PRICES, GAME, assume_owned=True)
    for entry in catalog.entries():
        type_id = entry.info.item.type_id
        for runs in (1, 7):
            tree = catalog.evaluate(type_id, runs)
            pooled = catalog.evaluate(type_id, runs, always_pool=True)
            if tree is None or tree.evaluation is None or pooled is None:
                continue
            assert pooled.evaluation is not None and pooled.evaluation.pooled is not None
            if tree.evaluation.pooled is None:  # pooling skipped: the tree must agree
                assert tree.evaluation.excess == pooled.evaluation.pooled.leftover_value, (
                    entry.info.item.name,
                    runs,
                )


def test_your_originals_count_as_owned_at_their_me_te(static: StaticData) -> None:
    from industrytool.catalog.settings import BlueprintOverride

    mine = ec_settings(
        character_blueprints={fx.FACTION_MOD_BP: BlueprintOverride(me=8, te=14)},
    )
    catalog = Catalog(static, mine, PRICES, GAME)
    assert {e.info.item.type_id: e for e in catalog.entries()}[fx.FACTION_MOD].obtainable
    access = catalog.blueprint_access(fx.FACTION_MOD_BP)
    assert access is not None and (access.me, access.te) == (8, 14)
    assert access.description == "owned (your original)"
    # ME/TE set by hand win over the original's.
    mine.blueprints = {fx.FACTION_MOD_BP: BlueprintOverride(me=10, te=20)}
    access = Catalog(static, mine, PRICES, GAME).blueprint_access(fx.FACTION_MOD_BP)
    assert access is not None and (access.me, access.te) == (10, 20)
