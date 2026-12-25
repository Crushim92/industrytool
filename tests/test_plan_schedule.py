"""Turning a production plan into scheduler jobs (engine.plan_schedule)."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from industrytool.engine.plan import InventionStep, ProductionPlan, Step
from industrytool.engine.plan_schedule import job_count, plan_jobs
from industrytool.engine.schedule import SlotKind, steady_state
from industrytool.engine.types import Item

REACTION, COMPONENT, T2, MINERAL = 10, 20, 30, 40


def item(type_id: int) -> Item:
    return Item(type_id, f"Item {type_id}", 1, 1, D(1))


def step(
    type_id: int, activity: str, job_seconds: tuple[int, ...], inputs: tuple[int, ...]
) -> Step:
    seconds = tuple(D(s) for s in job_seconds)
    return Step(
        item(type_id), "site", activity, 1, 0, 1, (1,) * len(seconds), 10, 20, D(0),
        sum(seconds, D(0)), max(seconds), "", (), seconds, inputs,
    )  # fmt: skip


def plan(*steps: Step, inventions: tuple[InventionStep, ...] = ()) -> ProductionPlan:
    return ProductionPlan(((item(T2), 1),), steps, inventions, (), (), (), (), (), ())


INVENTION = InventionStep(
    item=item(T2), site="site", copies=1, runs_per_copy=10, chance=D("0.5"),
    expected_attempts=D(2), attempts=3, decryptor="No decryptor", me=2, te=4,
    job_cost=D(0), seconds=D(3 * 1000), copy_seconds=D(100),
)  # fmt: skip

PLAN = plan(
    step(REACTION, "reaction", (500, 500), (MINERAL,)),  # two reaction jobs
    step(COMPONENT, "manufacturing", (300,), (REACTION, MINERAL)),
    step(T2, "manufacturing", (200,), (COMPONENT, MINERAL)),
    inventions=(INVENTION,),
)


def test_jobs_per_step_and_their_order() -> None:
    jobs = {j.key: j for j in plan_jobs(PLAN)}
    slot_jobs = {k for k, j in jobs.items() if j.kind is not None}
    assert slot_jobs == {
        "copy:30:0", "invent:30:0", "invent:30:1", "invent:30:2",
        "reaction:10:0", "reaction:10:1", "manufacturing:20:0", "manufacturing:30:0",
    }  # fmt: skip
    assert jobs["reaction:10:0"].after == ()  # minerals are bought: nothing to wait for
    assert jobs["reaction:10:1"].kind == SlotKind.REACTION
    # Each step waits on one milestone per input, which waits on all of that input's jobs.
    assert jobs["done:10"].after == ("reaction:10:0", "reaction:10:1")
    assert jobs["manufacturing:20:0"].after == ("done:10",)
    assert set(jobs["manufacturing:30:0"].after) == {"done:20", "invented:30"}
    assert jobs["invented:30"].after == ("invent:30:0", "invent:30:1", "invent:30:2")
    assert job_count(PLAN) == len(slot_jobs)


def test_links_grow_linearly() -> None:
    many = plan(
        step(REACTION, "reaction", (1,) * 500, (MINERAL,)),
        step(COMPONENT, "manufacturing", (1,) * 500, (REACTION,)),
    )
    links = sum(len(j.after) for j in plan_jobs(many))
    assert links == 500 + 500 + 500  # milestones, plus one link per component job


def test_invention_jobs() -> None:
    jobs = {j.key: j for j in plan_jobs(PLAN)}
    assert jobs["copy:30:0"].kind == SlotKind.SCIENCE
    assert jobs["copy:30:0"].seconds == 300  # one copy run per attempt
    assert jobs["invent:30:1"].seconds == 900  # 1000 per attempt, less the copy's 100
    assert jobs["invent:30:1"].after == ("copy:30:0",)


def test_relics_have_no_copy_job() -> None:
    relic = InventionStep(**{**INVENTION.__dict__, "copy_seconds": D(0)})
    jobs = {j.key: j for j in plan_jobs(plan(inventions=(relic,)))}
    assert "copy:30:0" not in jobs
    assert jobs["invent:30:0"].after == () and jobs["invent:30:0"].seconds == 1000


# No logins: jobs start whenever a slot is free.
ANY_TIME = {f"{k}_login_days": D(0) for k in ("manufacturing", "reaction", "science")}


def test_invention_runs_grouped_to_fit_between_logins() -> None:
    # Copy runs are 100 s, attempts 900 s; with logins every 2000 s,
    # the 3 copy runs fit one job and the 3 attempts take two (2 + 1 runs).
    jobs = {j.key: j for j in plan_jobs(PLAN, science_job=D(2000))}
    science = sorted(k for k, j in jobs.items() if j.kind == SlotKind.SCIENCE)
    assert science == ["copy:30:0", "invent:30:0", "invent:30:1"]
    assert jobs["copy:30:0"].seconds == 300
    assert (jobs["invent:30:0"].seconds, jobs["invent:30:1"].seconds) == (D(1800), D(900))
    assert jobs["invented:30"].after == ("invent:30:0", "invent:30:1")
    assert job_count(PLAN, science_job=D(2000)) == 3 + 4  # science, then 4 build jobs


def test_plan_jobs_schedule() -> None:
    slots = {SlotKind.MANUFACTURING: 1, SlotKind.REACTION: 2, SlotKind.SCIENCE: 3}
    state = steady_state(plan_jobs(PLAN), slots, D(86400))
    # Science is the slow path: the copy job (3 runs, 300) then the three attempts side
    # by side (900) take 1200, against 800 for the reactions (500) and component (300).
    # The T2 build (200) waits for both.
    assert state.lead == 300 + 900 + 200
    assert state.keeps_up


def test_schedule_plan_peak_capital() -> None:
    from industrytool.catalog.planning import PlannedProject
    from industrytool.catalog.scheduling import schedule_plan
    from industrytool.catalog.settings import SlotSettings

    planned = PlannedProject(plan=PLAN, sales=(), notes=())
    slots = SlotSettings(manufacturing=1, reaction=2, science=3, cycle_days=D(1), **ANY_TIME)
    # A batch every day, each out for 1400 s of jobs plus 2 days to sell: 3 out at once.
    result = schedule_plan(planned, slots, {T2: D(2), COMPONENT: None})
    assert result.sell_seconds == 2 * 86400
    assert result.peak_batches == 3
    assert result.peak_capital == planned.cash_cost * 3
    assert result.no_history == (COMPONENT,)
    assert result.work_days[SlotKind.REACTION] == D(1000) / 86400


def test_batches_out_for_many_cycles_all_tie_up_isk() -> None:
    from industrytool.catalog.planning import PlannedProject
    from industrytool.catalog.scheduling import batches_out, schedule_plan
    from industrytool.catalog.settings import SlotSettings

    assert batches_out(D(0), D(10)) == 0
    assert batches_out(D(10), D(10)) == 1  # one ends as the next starts
    assert batches_out(D(11), D(10)) == 2
    planned = PlannedProject(plan=PLAN, sales=(), notes=())
    slots = SlotSettings(manufacturing=1, reaction=2, science=3, cycle_days=D(1), **ANY_TIME)
    # A batch every day, each out 1400 s plus 9 days to sell: 10 out at once, though
    # only 4 batches are simulated.
    result = schedule_plan(planned, slots, {T2: D(9)})
    assert result.steady.batches == 4
    assert result.peak_batches == 10
    assert result.peak_capital == planned.cash_cost * 10


def test_schedule_plan_refuses_too_many_jobs() -> None:
    from industrytool.catalog.planning import PlannedProject
    from industrytool.catalog.scheduling import MAX_JOBS, TooManyJobs, schedule_plan
    from industrytool.catalog.settings import SlotSettings

    huge = InventionStep(**{**INVENTION.__dict__, "attempts": MAX_JOBS, "seconds": D(MAX_JOBS)})
    planned = PlannedProject(plan=plan(inventions=(huge,)), sales=(), notes=())
    with pytest.raises(TooManyJobs, match="10,001 jobs"):  # the attempts and one copy job
        schedule_plan(planned, SlotSettings(**ANY_TIME), {})


def test_each_items_isk_is_out_for_its_own_selling_time() -> None:
    from industrytool.catalog.planning import ItemSale, PlannedProject
    from industrytool.catalog.scheduling import schedule_plan
    from industrytool.catalog.settings import SlotSettings

    def sale(type_id: int, revenue: int) -> ItemSale:
        return ItemSale(item(type_id), 1, None, D(revenue), D(revenue), D(0))

    # 90% of the sales sell in 2 days, 10% (a slow item) in 9: with a batch a day,
    # that's 3 and 10 batches out, 3.7 on average, not 10 for all of it.
    planned = PlannedProject(plan=PLAN, sales=(sale(T2, 900), sale(COMPONENT, 100)), notes=())
    slots = SlotSettings(manufacturing=1, reaction=2, science=3, cycle_days=D(1), **ANY_TIME)
    result = schedule_plan(planned, slots, {T2: D(2), COMPONENT: D(9)})
    assert result.peak_batches == 10  # the slowest item
    assert result.capital_batches == D("0.9") * 3 + D("0.1") * 10
    assert result.peak_capital == planned.cash_cost * D("3.7")


def test_hauling_the_purchases_in_is_isk_tied_up_too() -> None:
    from industrytool.catalog.planning import PlannedProject
    from industrytool.catalog.scheduling import schedule_plan
    from industrytool.catalog.settings import SlotSettings

    planned = PlannedProject(plan=PLAN, sales=(), notes=(), shipping_in=D(500))
    slots = SlotSettings(manufacturing=1, reaction=2, science=3, cycle_days=D(1), **ANY_TIME)
    result = schedule_plan(planned, slots, {T2: D(2)})
    assert result.cash_per_batch == planned.cash_cost + 500


def test_copy_jobs_keep_to_the_blueprints_run_limit() -> None:
    from dataclasses import replace

    from industrytool.engine.plan_schedule import science_runs

    # 129 attempts from a blueprint that copies at most 100 at a time: two copy jobs.
    inv = replace(INVENTION, attempts=129, copy_limit=100, source="Item 1 Blueprint")
    copies, _ = science_runs(inv, None)
    assert copies == [65, 64]
    jobs = {j.key: j for j in plan_jobs(plan(inventions=(inv,)))}
    assert jobs["copy:30:0"].label == "Copy Item 1 Blueprint for Item 30 (65 runs)"
    assert "copy:30:1" in jobs and "copy:30:2" not in jobs
    # A login limit that allows fewer still wins.
    copies, _ = science_runs(inv, D(100 * 50))
    assert copies == [43, 43, 43]
