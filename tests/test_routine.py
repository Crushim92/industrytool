"""The weekly routine: jobs started on each day of a settled cycle (engine.routine)."""

from __future__ import annotations

from decimal import Decimal as D

from industrytool.engine.routine import routine
from industrytool.engine.schedule import SlotKind
from tests.test_plan_schedule import COMPONENT, INVENTION, MINERAL, REACTION, T2, plan, step

M, R, S = SlotKind.MANUFACTURING, SlotKind.REACTION, SlotKind.SCIENCE
DAY = 86400
WEEK = D(7 * DAY)
SLOTS = {M: 10, R: 10, S: 10}
LOGINS = {M: D(DAY), R: WEEK, S: WEEK}  # builds daily, reactions and science weekly

# Reactions take 2 days, the component a day, the T2 item half a day.
CHAIN = plan(
    step(REACTION, "reaction", (2 * DAY, 2 * DAY), (MINERAL,)),
    step(COMPONENT, "manufacturing", (DAY,), (REACTION, MINERAL)),
    step(T2, "manufacturing", (DAY // 2,), (COMPONENT, MINERAL)),
    inventions=(INVENTION,),
)


def test_each_day_lists_what_to_start() -> None:
    week = routine(CHAIN, SLOTS, WEEK, LOGINS)
    assert week.settled and week.cycle_days == 7
    by_day = {
        d.day: [(line.kind, line.label, line.jobs, line.age) for line in d.lines] for d in week.days
    }
    # The weekly login: reactions first, then the invention for last week's batch
    # (it waits for the next science login after its copy), then this batch's copy.
    assert by_day[1] == [
        (R, "Item 10", 2, 0),
        (S, "Invent Item 30 (3 runs)", 1, 1),
        (S, "Copy blueprint for Item 30 (3 runs)", 1, 0),
    ]
    # Last week's item, once its invention is done; this week's component once the
    # reactions are (2 days).
    assert by_day[2] == [(M, "Item 30", 1, 1)]
    assert by_day[3] == [(M, "Item 20", 1, 0)]
    assert set(by_day) == {1, 2, 3}
    assert (week.jobs(R), week.jobs(S), week.jobs(M)) == (2, 2, 2)
    # Reactions and copy on day 1, invention a week later, the item the day after.
    assert week.batch_days == D("8.5")


def test_runs_per_job_and_the_longest_job() -> None:
    week = routine(CHAIN, SLOTS, WEEK, LOGINS)
    (reactions,) = [line for line in week.days[0].lines if line.kind == R]
    assert reactions.runs_per_job == (1, 1)
    assert reactions.longest == 2 * DAY


def test_a_long_chain_is_simulated_long_enough_to_settle() -> None:
    slow = plan(
        step(REACTION, "reaction", (10 * DAY,), (MINERAL,)),
        step(T2, "manufacturing", (10 * DAY,), (REACTION,)),
    )
    week = routine(slow, SLOTS, WEEK, LOGINS)
    assert week.batch_days == 20
    # One cycle of a running operation starts both: this week's reaction and the
    # build of the batch started earlier.
    assert week.jobs(R) == 1 and week.jobs(M) == 1


def test_each_day_keeps_its_jobs_one_by_one() -> None:
    week = routine(CHAIN, SLOTS, WEEK, LOGINS)
    first = week.days[0]
    assert sum(line.jobs for line in first.lines) == len(first.started)
    assert [(j.activity, j.type_id, j.runs) for j in first.started] == [
        ("reaction", REACTION, 1),
        ("reaction", REACTION, 1),
        ("copy", T2, 3),
        ("invent", T2, 3),
    ]
    assert all(j.start == 0 for j in first.started)  # the weekly login
    (build,) = week.days[1].started
    assert (build.activity, build.type_id, build.kind) == ("manufacturing", T2, M)
    assert DAY <= build.start < 2 * DAY
