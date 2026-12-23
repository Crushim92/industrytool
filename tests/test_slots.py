"""Slot time and lead time (engine.slots), on hand-built trees."""

from __future__ import annotations

from decimal import Decimal as D

from industrytool.engine.build import BuildPlan, Decision, Node
from industrytool.engine.evaluate import Evaluation
from industrytool.engine.formulas import JobCost
from industrytool.engine.invention import NO_DECRYPTOR, InventionResult
from industrytool.engine.plan import ProductionPlan, Step
from industrytool.engine.pooled import PooledCost
from industrytool.engine.slots import slot_use
from industrytool.engine.types import Activity, Item

NO_FEE = JobCost(D(0), D(0), D(0), D(0), D(0))


def item(type_id: int) -> Item:
    return Item(type_id, f"Item {type_id}", 1, 1, D(1))


def job(type_id: int, activity: Activity, seconds: int, *inputs: Node, runs: int = 1) -> BuildPlan:
    return BuildPlan(
        activity, type_id + 1000, "site", runs, runs, 10, 20, D(seconds), NO_FEE, D(0), "",
        inputs, D(0), (),
    )  # fmt: skip


def built(plan: BuildPlan, type_id: int) -> Node:
    return Node(item(type_id), 1, Decision.BUILD, None, None, plan)


def bought(type_id: int, plan: BuildPlan | None = None) -> Node:
    return Node(item(type_id), 1, Decision.BUY, D(1), D(1), plan)


def evaluation(plan: BuildPlan, pooled: PooledCost | None = None) -> Evaluation:
    return Evaluation(
        item(1), plan, plan.units_produced, None, None, None, None, None, None, None, (), pooled
    )


# A hull from two components; component A needs a reaction, B a slower one.
# Reaction C is also built inside the bought input D's tree, which must not count.
REACTION_A = job(10, Activity.REACTION, 7200)
REACTION_B = job(11, Activity.REACTION, 36000)
COMPONENT_A = job(2, Activity.MANUFACTURING, 3600, built(REACTION_A, 10))
COMPONENT_B = job(3, Activity.MANUFACTURING, 1800, built(REACTION_B, 11))
UNUSED = job(4, Activity.MANUFACTURING, 99999, built(job(12, Activity.REACTION, 99999), 12))
HULL = job(
    1,
    Activity.MANUFACTURING,
    10000,
    built(COMPONENT_A, 2),
    built(COMPONENT_B, 3),
    bought(4, UNUSED),
)


def test_tree_slot_time_counts_built_jobs_only() -> None:
    use = slot_use(evaluation(HULL))
    assert use.manufacturing == 10000 + 3600 + 1800
    assert use.reaction == 7200 + 36000
    assert use.science == 0
    assert use.total == 10000 + 3600 + 1800 + 7200 + 36000


def test_lead_time_is_the_slowest_chain() -> None:
    # Chain B (36000 + 1800) is slower than chain A (7200 + 3600).
    assert slot_use(evaluation(HULL)).lead == 10000 + 1800 + 36000


def test_pooled_slot_time_comes_from_its_jobs() -> None:
    def step(type_id: int, activity: Activity, seconds: int) -> Step:
        return Step(
            item(type_id), "site", activity.value, 1, 0, 1, (1,), 10, 20, D(0), D(seconds),
            D(seconds), "", (),
        )  # fmt: skip

    plan = ProductionPlan(
        targets=((item(1), 1),),
        # The two reactions pooled into one longer job; component B bought.
        steps=(
            step(10, Activity.REACTION, 40000),
            step(2, Activity.MANUFACTURING, 3600),
            step(1, Activity.MANUFACTURING, 10000),
        ),
        inventions=(),
        stock_used=(),
        purchases=(),
        hauls=(),
        leftovers=(),
        unknown=(),
        missing_prices=(),
    )
    pooled = PooledCost(plan, frozenset({2, 10}), D(0), D(0), D(0), D(0), D(0), D(0), 1)
    use = slot_use(evaluation(HULL, pooled))
    assert use.manufacturing == 13600
    assert use.reaction == 40000
    # Lead time follows the pooled choice: B is bought, so only chain A counts.
    assert use.lead == 10000 + 3600 + 7200


def test_invention_is_the_expected_attempts_per_run() -> None:
    invention = InventionResult(
        decryptor=NO_DECRYPTOR,
        chance=D("0.5"),
        runs_per_success=10,
        me=2,
        te=4,
        datacore_cost=D(0),
        decryptor_cost=D(0),
        relic_cost=D(0),
        copy_job=None,
        invention_job=NO_FEE,
        seconds_per_attempt=D(5000),
        missing_prices=(),
        copy_seconds=D(1000),
    )
    t2 = job(1, Activity.MANUFACTURING, 2000, runs=4)
    use = slot_use(evaluation(t2), invention)
    attempts = D(4) / (D("0.5") * 10)  # 0.8 attempts for 4 runs
    assert use.copying == attempts * 1000
    assert use.invention == attempts * 4000
    assert use.manufacturing == 2000
    # One copy and one attempt must finish before the build starts.
    assert use.lead == 2000 + 5000
