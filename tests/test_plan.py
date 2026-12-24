"""Production planner: stock at every level, pooling, per-job rounding, sites, invention.

A small chain shaped like a T2 ship:

    SHIP (invented 1-run copies, ME 2, built at the Sotiyo)
      45 x COMPONENT   (owned ME 10, Sotiyo)  -> 10 x COMPOSITE per run
       2 x PLATE       (owned ME 10, Sotiyo)  -> 10 x COMPOSITE per run
       5 x MORPH       (bought)
    COMPOSITE (reaction at the Tatara, 200 per run) -> 100 GOO + 5 FUEL per run
    invention: 2 x DATACORE per attempt, 50% chance

No structure bonuses or cost indices, so every number below can be checked by hand.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal as D

import pytest

from industrytool.config import load_game_constants
from industrytool.engine.build import BlueprintAccess, Recipe
from industrytool.engine.formulas import JobCost
from industrytool.engine.invention import NO_DECRYPTOR, InventionResult
from industrytool.engine.plan import (
    JobSetup,
    PlanError,
    PlanInputs,
    ProductionPlan,
    attempts_needed,
    plan_production,
)
from industrytool.engine.types import (
    Activity,
    ActivitySpec,
    Facility,
    Item,
    Material,
    Product,
    Skills,
)

GAME = load_game_constants()

SHIP, COMPONENT, PLATE, MORPH, COMPOSITE, GOO, FUEL, DATACORE = range(1, 9)
ITEMS = {
    t: Item(t, name, 1, 1, D(vol))
    for t, name, vol in [
        (SHIP, "Ship", "1000"),
        (COMPONENT, "Component", "1"),
        (PLATE, "Plate", "1"),
        (MORPH, "Morph", "0.01"),
        (COMPOSITE, "Composite", "1"),
        (GOO, "Goo", "0.05"),
        (FUEL, "Fuel", "5"),
        (DATACORE, "Datacore", "0.1"),
    ]
}
SOTIYO = Facility("Sotiyo", (), D(0), {})
TATARA = Facility("Tatara", (), D(0), {})


def _recipe(
    bp: int, activity: Activity, product: int, units: int, *mats: tuple[int, int]
) -> Recipe:
    spec = ActivitySpec(3600, tuple(Material(t, q) for t, q in mats), (Product(product, units),))
    return Recipe(bp, activity, spec, units)


INVENTION = InventionResult(
    decryptor=NO_DECRYPTOR,
    chance=D("0.5"),
    runs_per_success=1,
    me=2,
    te=4,
    datacore_cost=D(0),
    decryptor_cost=D(0),
    relic_cost=D(0),
    copy_job=None,
    invention_job=JobCost(D(0), D(100), D(0), D(0), D(0)),
    seconds_per_attempt=D(3600),
    missing_prices=(),
    materials=(Material(DATACORE, 2),),
    invention_facility="Sotiyo",
)
SETUPS = {
    SHIP: JobSetup(
        _recipe(101, Activity.MANUFACTURING, SHIP, 1, (COMPONENT, 45), (PLATE, 2), (MORPH, 5)),
        BlueprintAccess(2, 4, description="invented"),
        SOTIYO,
        INVENTION,
    ),
    COMPONENT: JobSetup(
        _recipe(102, Activity.MANUFACTURING, COMPONENT, 1, (COMPOSITE, 10)),
        BlueprintAccess(10, 20),
        SOTIYO,
    ),
    PLATE: JobSetup(
        _recipe(103, Activity.MANUFACTURING, PLATE, 1, (COMPOSITE, 10)),
        BlueprintAccess(10, 20),
        SOTIYO,
    ),
    COMPOSITE: JobSetup(
        _recipe(104, Activity.REACTION, COMPOSITE, 200, (GOO, 100), (FUEL, 5)),
        BlueprintAccess(0, 0),
        TATARA,
    ),
}
PRICES = {MORPH: D(10), GOO: D(2), FUEL: D(20), DATACORE: D(1000), COMPOSITE: D(50)}


def plan(units: int = 3, stock: Mapping[str, Mapping[int, int]] | None = None) -> ProductionPlan:
    return plan_production(
        PlanInputs(
            targets=((SHIP, units),),
            items=ITEMS.get,
            setup=SETUPS.get,
            skills=Skills({}),
            buy_price=PRICES,
            adjusted_price={},
            constants=GAME,
            stock=stock or {},
        )
    )


def bought(p: ProductionPlan) -> dict[tuple[str, int], int]:
    return {(x.site, x.item.type_id): x.quantity for x in p.purchases}


def used(p: ProductionPlan) -> dict[tuple[str, int], int]:
    return {(x.site, x.item.type_id): x.quantity for x in p.stock_used}


def hauled(p: ProductionPlan) -> dict[tuple[str, str, int, str], int]:
    return {(h.source, h.destination, h.item.type_id, h.reason): h.quantity for h in p.hauls}


def step(p: ProductionPlan, type_id: int):  # type: ignore[no-untyped-def]
    return next(s for s in p.steps if s.item.type_id == type_id)


def test_attempts_needed_matches_stepping_one_at_a_time() -> None:
    from industrytool.engine.plan import _at_least

    for copies in (1, 2, 3, 7, 20):
        for chance in ("0.17", "0.34", "0.5", "0.9"):
            for confidence in ("0.5", "0.9", "0.99"):
                n = copies
                while _at_least(copies, n, float(chance)) < float(confidence):
                    n += 1
                assert attempts_needed(copies, D(chance), D(confidence)) == n


def test_attempts_needed_is_fast_for_many_copies() -> None:
    import time

    start = time.perf_counter()
    n = attempts_needed(20_000, D("0.4"), D("0.9"))
    assert 50_000 < n < 51_000  # mean 50,000, plus about 1.28 standard deviations
    assert time.perf_counter() - start < 5


def test_attempts_needed() -> None:
    # 3 copies at 50%: P(>=3 of 8) = 1 - 37/256 = 0.855; P(>=3 of 9) = 1 - 46/512 = 0.910
    assert attempts_needed(3, D("0.5"), D("0.9")) == 9
    # 1 copy: 1 - 0.5^n >= 0.9 -> n = 4
    assert attempts_needed(1, D("0.5"), D("0.9")) == 4
    assert attempts_needed(3, D("0.5"), D(0)) == 6  # expected value only
    assert attempts_needed(3, D(1), D("0.9")) == 3
    assert attempts_needed(0, D("0.5"), D("0.9")) == 0
    with pytest.raises(PlanError):
        attempts_needed(1, D(0), D("0.9"))


def test_full_chain_without_stock() -> None:
    p = plan()
    # Ship: three 1-run jobs on 1-run copies. Per job: 45 x 0.98 = 44.1 -> 45
    # (one 3-run job would need only ceil(132.3) = 133).
    ship = step(p, SHIP)
    assert ship.runs_per_job == (1, 1, 1)
    # Component: 135 runs x 10 x 0.9 = 1215 composite; plate: 6 runs -> 54
    assert step(p, COMPONENT).runs_per_job == (135,)
    assert step(p, PLATE).runs_per_job == (6,)
    # Composite pooled into one requirement: 1269 -> 7 reaction runs (1400), 131 left over
    composite = step(p, COMPOSITE)
    assert composite.needed == 1269
    assert composite.runs_per_job == (7,)
    assert composite.built == 1400
    assert {(x.site, x.item.type_id): x.quantity for x in p.leftovers} == {
        ("Tatara", COMPOSITE): 131
    }
    assert p.leftover_value == 131 * 50  # at the composite's buy price
    # Build order: the reaction first, the ship last
    assert p.steps[0].item.type_id == COMPOSITE
    assert p.steps[-1].item.type_id == SHIP
    # Invention: 3 copies, 9 attempts for 90% confidence, 2 datacores each
    inv = p.inventions[0]
    assert (inv.copies, inv.attempts, inv.expected_attempts) == (3, 9, D(6))
    assert bought(p) == {
        ("Sotiyo", MORPH): 15,  # 3 jobs x ceil(4.9)
        ("Sotiyo", DATACORE): 18,
        ("Tatara", GOO): 700,
        ("Tatara", FUEL): 35,
    }
    assert hauled(p) == {("Tatara", "Sotiyo", COMPOSITE, "product"): 1269}
    # Cash: 150 + 18000 + 1400 + 700 purchases + 9 x 100 invention fees
    assert p.cash_cost == D(21150)
    assert p.stock_value == 0


def test_composites_in_stock_skip_the_reaction_and_goo() -> None:
    p = plan(stock={"Sotiyo": {COMPOSITE: 5000}})
    composite = step(p, COMPOSITE)
    assert (composite.needed, composite.from_stock, composite.built) == (1269, 1269, 0)
    assert composite.runs_per_job == ()
    assert ("Tatara", GOO) not in bought(p)
    assert ("Tatara", FUEL) not in bought(p)
    assert used(p) == {("Sotiyo", COMPOSITE): 1269}
    assert p.stock_value == 1269 * 50
    assert hauled(p) == {}


def test_components_in_stock_skip_their_inputs() -> None:
    # 35 components on hand: only 100 are built -> 900 + 54 composite
    p = plan(stock={"Sotiyo": {COMPONENT: 35}})
    assert step(p, COMPONENT).runs_per_job == (100,)
    assert step(p, COMPOSITE).needed == 954


def test_partial_stock_at_both_sites() -> None:
    p = plan(
        stock={
            "Sotiyo": {COMPOSITE: 700},
            "Tatara": {COMPOSITE: 200, GOO: 50},
        }
    )
    composite = step(p, COMPOSITE)
    # 1269 needed: 700 from the Sotiyo, 200 hauled from the Tatara, 369 reacted (2 runs)
    assert composite.from_stock == 900
    assert composite.runs_per_job == (2,)
    assert hauled(p) == {
        ("Tatara", "Sotiyo", COMPOSITE, "stock"): 200,
        ("Tatara", "Sotiyo", COMPOSITE, "product"): 369,
    }
    # 200 goo needed at the Tatara, 50 in stock there
    assert bought(p)[("Tatara", GOO)] == 150
    assert used(p)[("Tatara", GOO)] == 50


def test_datacores_from_stock() -> None:
    p = plan(stock={"Sotiyo": {DATACORE: 10}})
    assert bought(p)[("Sotiyo", DATACORE)] == 8


def test_finished_item_is_never_taken_from_stock() -> None:
    p = plan(stock={"Sotiyo": {SHIP: 5}})
    assert step(p, SHIP).runs_per_job == (1, 1, 1)
    assert used(p) == {}


def test_item_that_cant_be_built() -> None:
    with pytest.raises(PlanError):
        plan_production(
            PlanInputs(
                targets=((MORPH, 1),),
                items=ITEMS.get,
                setup=SETUPS.get,
                skills=Skills({}),
                buy_price=PRICES,
                adjusted_price={},
                constants=GAME,
            )
        )


def project(
    targets: tuple[tuple[int, int], ...],
    stock: Mapping[str, Mapping[int, int]] | None = None,
    setups: Mapping[int, JobSetup] = SETUPS,
    max_job_seconds: D | None = None,
    max_reaction_seconds: D | None = None,
) -> ProductionPlan:
    return plan_production(
        PlanInputs(
            targets=targets,
            items=ITEMS.get,
            setup=setups.get,
            skills=Skills({}),
            buy_price=PRICES,
            adjusted_price={},
            constants=GAME,
            stock=stock or {},
            max_job_seconds=max_job_seconds,
            max_reaction_seconds=max_reaction_seconds,
        )
    )


def test_project_pools_shared_inputs() -> None:
    # 3 ships need 6 plates; 10 more plates are planned on their own: one 16-run job
    p = project(((SHIP, 3), (PLATE, 10)))
    assert step(p, PLATE).runs_per_job == (16,)
    # composite: 1215 for components + 16 x 9 = 144 for plates = 1359 -> 7 runs
    assert step(p, COMPOSITE).needed == 1359
    assert step(p, COMPOSITE).runs_per_job == (7,)
    assert [(i.name, u) for i, u in p.targets] == [("Ship", 3), ("Plate", 10)]


def test_planned_units_are_not_taken_from_stock_but_inputs_are() -> None:
    # 8 plates in stock: 6 feed the ships, the 10 planned plates are all built
    p = project(((SHIP, 3), (PLATE, 10)), stock={"Sotiyo": {PLATE: 8}})
    plate = step(p, PLATE)
    assert (plate.needed, plate.from_stock, plate.runs_per_job) == (16, 6, (10,))


def test_unused_copy_runs_are_reported() -> None:
    eight_runs = InventionResult(**{**INVENTION.__dict__, "runs_per_success": 8, "me": 4})
    setups = {
        **SETUPS,
        SHIP: JobSetup(SETUPS[SHIP].recipe, BlueprintAccess(4, 4), SOTIYO, eight_runs),
    }
    p = project(((SHIP, 4),), setups=setups)
    inv = p.inventions[0]
    assert (inv.copies, inv.unused_runs) == (1, 4)
    assert step(p, SHIP).runs_per_job == (4,)
    # the whole copy's invention is charged: 1 copy at 50% -> 4 attempts at 90%
    assert inv.attempts == 4


def test_empty_project() -> None:
    with pytest.raises(PlanError):
        project(())


def test_long_jobs_are_split_evenly() -> None:
    # plates: 3600 s x TE 20 = 2880 s a run; a 3-hour limit fits 3 runs a job
    p = project(((PLATE, 10),), max_job_seconds=D(3 * 3600))
    assert step(p, PLATE).runs_per_job == (3, 3, 2, 2)
    assert step(p, PLATE).longest_job <= 3 * 3600
    # without a limit it is one job
    assert step(project(((PLATE, 10),)), PLATE).runs_per_job == (10,)


def test_invented_copies_are_split_by_time_too() -> None:
    eight_runs = InventionResult(**{**INVENTION.__dict__, "runs_per_success": 8, "me": 4})
    setups = {
        **SETUPS,
        SHIP: JobSetup(SETUPS[SHIP].recipe, BlueprintAccess(4, 4), SOTIYO, eight_runs),
    }
    # 3600 s x TE 4 = 3456 s a run -> 3 runs a job; 12 ships = copies of 8 + 4
    p = project(((SHIP, 12),), setups=setups, max_job_seconds=D(3 * 3600))
    assert step(p, SHIP).runs_per_job == (3, 3, 2, 2, 2)
    inv = p.inventions[0]
    assert (inv.copies, inv.unused_runs) == (2, 4)


def test_a_single_run_longer_than_the_limit_is_still_one_job() -> None:
    p = project(((PLATE, 2),), max_job_seconds=D(60))
    assert step(p, PLATE).runs_per_job == (1, 1)


def test_reactions_have_their_own_limit() -> None:
    """Reactions split to fit between reaction logins; manufacturing doesn't."""
    p = project(((COMPOSITE, 1400), (PLATE, 10)), max_reaction_seconds=D(60))
    assert set(step(p, COMPOSITE).runs_per_job) == {1}  # one run a job
    assert step(p, PLATE).runs_per_job == (10,)
    # The tighter of the two limits wins.
    p = project(((COMPOSITE, 1400),), max_job_seconds=D(60), max_reaction_seconds=D(10**9))
    assert set(step(p, COMPOSITE).runs_per_job) == {1}
    assert len(project(((COMPOSITE, 1400),)).steps[-1].runs_per_job) == 1  # no limits
