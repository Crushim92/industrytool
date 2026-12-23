"""Turning a production plan into scheduler jobs (engine.plan_schedule)."""

from __future__ import annotations

from decimal import Decimal as D

from industrytool.engine.plan import InventionStep, ProductionPlan, Step
from industrytool.engine.plan_schedule import plan_jobs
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
    assert set(jobs) == {
        "copy:30", "invent:30:0", "invent:30:1", "invent:30:2",
        "reaction:10:0", "reaction:10:1", "manufacturing:20:0", "manufacturing:30:0",
    }  # fmt: skip
    assert jobs["reaction:10:0"].after == ()  # minerals are bought: nothing to wait for
    assert jobs["reaction:10:1"].kind == SlotKind.REACTION
    assert jobs["manufacturing:20:0"].after == ("reaction:10:0", "reaction:10:1")
    t2 = jobs["manufacturing:30:0"]
    assert set(t2.after) == {"manufacturing:20:0", "invent:30:0", "invent:30:1", "invent:30:2"}


def test_invention_jobs() -> None:
    jobs = {j.key: j for j in plan_jobs(PLAN)}
    assert jobs["copy:30"].kind == SlotKind.SCIENCE
    assert jobs["copy:30"].seconds == 300  # one copy run per attempt
    assert jobs["invent:30:1"].seconds == 900  # 1000 per attempt, less the copy's 100
    assert jobs["invent:30:1"].after == ("copy:30",)


def test_relics_have_no_copy_job() -> None:
    relic = InventionStep(**{**INVENTION.__dict__, "copy_seconds": D(0)})
    jobs = {j.key: j for j in plan_jobs(plan(inventions=(relic,)))}
    assert "copy:30" not in jobs
    assert jobs["invent:30:0"].after == () and jobs["invent:30:0"].seconds == 1000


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
    slots = SlotSettings(manufacturing=1, reaction=2, science=3, cycle_days=D(1))
    # A batch every day, each out for 1400 s of jobs plus 2 days to sell: 3 out at once.
    result = schedule_plan(planned, slots, {T2: D(2), COMPONENT: None})
    assert result.sell_seconds == 2 * 86400
    assert result.peak_batches == 3
    assert result.peak_capital == planned.cash_cost * 3
    assert result.no_history == (COMPONENT,)
    assert result.work_days[SlotKind.REACTION] == D(1000) / 86400
