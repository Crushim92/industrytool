"""The job scheduler (engine.schedule), on small cases with obvious answers."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from industrytool.engine.schedule import (
    Job,
    SlotKind,
    held,
    next_login,
    peak_overlap,
    schedule,
    steady_state,
)

M, R, S = SlotKind.MANUFACTURING, SlotKind.REACTION, SlotKind.SCIENCE
DAY = D(86400)


def job(key: str, kind: SlotKind, seconds: int, *after: str, release: int = 0) -> Job:
    return Job(key, kind, D(seconds), tuple(after), D(release))


def starts(jobs: list[Job], slots: dict[SlotKind, int]) -> dict[str, tuple[int, int]]:
    """Start and end of each job, in whole seconds (every test time is whole)."""
    result = schedule(jobs, slots)
    assert not result.unscheduled
    return {p.job.key: (int(p.start), int(p.end)) for p in result.placed}


def test_a_job_waits_for_its_inputs() -> None:
    times = starts([job("react", R, 10), job("build", M, 5, "react")], {M: 1, R: 1})
    assert times == {"react": (0, 10), "build": (10, 15)}


def test_jobs_queue_for_slots() -> None:
    jobs = [job("a", M, 10), job("b", M, 10), job("c", M, 10)]
    times = starts(jobs, {M: 2})
    assert sorted(end for _, end in times.values()) == [10, 10, 20]


def test_longest_chain_goes_first() -> None:
    # One science slot. "copy" leads to a 100 s build; "spare" leads nowhere.
    jobs = [job("spare", S, 1), job("copy", S, 1), job("build", M, 100, "copy")]
    times = starts(jobs, {S: 1, M: 1})
    assert times["copy"] == (0, 1)
    assert times["spare"] == (1, 2)
    assert times["build"] == (1, 101)


def test_a_free_slot_takes_any_ready_job() -> None:
    # "final" can't start before its reaction; "other" uses the slot meanwhile.
    jobs = [job("react", R, 10), job("final", M, 50, "react"), job("other", M, 4)]
    times = starts(jobs, {M: 1, R: 1})
    assert times["other"] == (0, 4)
    assert times["final"] == (10, 60)


def test_release_time() -> None:
    times = starts([job("late", M, 5, release=50), job("now", M, 5)], {M: 1})
    assert times == {"now": (0, 5), "late": (50, 55)}


def test_no_slot_of_a_kind_leaves_jobs_and_their_dependents_unscheduled() -> None:
    jobs = [job("react", R, 10), job("build", M, 5, "react"), job("other", M, 1)]
    result = schedule(jobs, {M: 1})
    assert {j.key for j in result.unscheduled} == {"react", "build"}
    assert [p.job.key for p in result.placed] == ["other"]


def test_bad_input() -> None:
    with pytest.raises(ValueError, match="unique"):
        schedule([job("a", M, 1), job("a", M, 1)], {M: 1})
    with pytest.raises(ValueError, match="unknown"):
        schedule([job("a", M, 1, "nope")], {M: 1})
    with pytest.raises(ValueError, match="cycle"):
        schedule([job("a", M, 1, "b"), job("b", M, 1, "a")], {M: 1})


# -- steady state -----------------------------------------------------------------------


def test_a_batch_that_fits_settles() -> None:
    # A 3-day build on one slot, every 7 days.
    state = steady_state([job("build", M, 3 * 86400)], {M: 1}, 7 * DAY)
    assert state.load[M] == D(3) / 7
    assert state.busy[M] == D(3) / 7
    assert state.keeps_up
    assert state.lead == 3 * DAY
    assert state.batch_seconds == (3 * DAY,) * 4


def test_reactions_overlap_last_weeks_builds() -> None:
    # 5 days of reactions, then 5 days of building: 10 days per batch, but with one
    # slot of each kind a new batch can start every 7 days.
    batch = [job("react", R, 5 * 86400), job("build", M, 5 * 86400, "react")]
    state = steady_state(batch, {M: 1, R: 1}, 7 * DAY)
    assert state.keeps_up
    assert state.lead == 10 * DAY
    assert state.busy[R] == D(5) / 7 and state.busy[M] == D(5) / 7


def test_too_much_work_falls_behind() -> None:
    state = steady_state([job("build", M, 10 * 86400)], {M: 1}, 7 * DAY)
    assert state.load[M] == D(10) / 7
    assert not state.keeps_up
    assert state.batch_seconds == tuple(D(n) * DAY for n in (10, 13, 16, 19))  # 3 days later each


def test_missing_slot_kind() -> None:
    state = steady_state([job("react", R, 10)], {M: 1}, 7 * DAY)
    assert not state.keeps_up
    assert state.load[R] == D("Infinity")


def test_peak_overlap() -> None:
    assert peak_overlap([]) == 0
    assert peak_overlap([(D(0), D(10)), (D(5), D(15)), (D(10), D(20))]) == 2
    assert peak_overlap([(D(0), D(10)), (D(10), D(20))]) == 1  # one ends as the next starts


def test_milestones_take_no_slot() -> None:
    jobs = [
        job("a", M, 10),
        job("b", M, 20),
        Job("ab done", None, D(0), ("a", "b")),
        job("next", R, 5, "ab done"),
    ]
    result = schedule(jobs, {M: 2, R: 1})
    assert not result.unscheduled
    assert result.reached == {"ab done"}
    times = {p.job.key: (int(p.start), int(p.end)) for p in result.placed}
    assert "ab done" not in times
    assert times["next"] == (20, 25)


# -- logins ---------------------------------------------------------------------------


def test_next_login() -> None:
    assert next_login(D(0), D(100)) == 0
    assert next_login(D(1), D(100)) == 100
    assert next_login(D(100), D(100)) == 100
    assert next_login(D("100.5"), D(100)) == 200
    assert next_login(D(7), None) == 7  # no logins: any moment
    assert held(D(30), D(100)) == 100


def test_jobs_start_only_at_logins() -> None:
    # Reactions log in every 100 s, manufacturing every 10 s.
    jobs = [job("react", R, 30), job("again", R, 30), job("build", M, 5, "react")]
    result = schedule(jobs, {R: 1, M: 1}, {R: D(100), M: D(10)})
    times = {p.job.key: (int(p.start), int(p.end)) for p in result.placed}
    assert times["react"] == (0, 30)
    assert times["again"] == (100, 130)  # the slot is free at 30 but waits for a login
    assert times["build"] == (30, 35)  # manufacturing logs in at 30


def test_weekly_logins_hold_slots_until_the_next() -> None:
    # One reaction slot, logins every 100 s, a cycle of 100 s: a 30 s job holds it all.
    state = steady_state([job("react", R, 30)], {R: 1}, D(100), logins={R: D(100)})
    assert state.work[R] == 100 and state.load[R] == 1
    assert state.busy[R] == 1
    assert state.keeps_up
    # Two such jobs a cycle need two slots.
    two = [job("a", R, 30), job("b", R, 30)]
    assert not steady_state(two, {R: 1}, D(100), logins={R: D(100)}).keeps_up
    assert steady_state(two, {R: 2}, D(100), logins={R: D(100)}).keeps_up


def test_batches_that_alternate_with_the_logins_keep_up() -> None:
    """A half-week cycle with weekly logins: every other batch waits for the next login."""
    day, week = 86400, D(7 * 86400)
    state = steady_state([job("react", R, day)], {R: 2}, week / 2, logins={R: week})
    assert state.batch_seconds == (D(day), D("4.5") * day, D(day), D("4.5") * day)
    assert state.keeps_up
    assert state.lead == D("4.5") * day


def test_a_two_step_reaction_chain_runs_in_halves() -> None:
    """Intermediates one week, the final reaction the next, both every week."""
    week = D(100)
    batch = [job("intermediate", R, 90), job("final", R, 90, "intermediate")]
    state = steady_state(batch, {R: 2}, week, logins={R: week})
    assert state.keeps_up and state.load[R] == 1
    assert state.lead == 190  # starts at 0, final starts at the next login (100)


def test_a_milestone_released_with_its_batch_doesnt_skip_the_week() -> None:
    # An item taken all from stock is a milestone with nothing to wait for. Released
    # with each batch, it once hid the events after it: the simulation jumped to the
    # next batch, and the second reaction of batch 1 waited from day 10.5 to day 14.
    batch = [
        Job("done:9", None, D(0)),  # all from stock
        Job("reaction:1:0", R, D("2.1") * DAY),
        Job("done:1", None, D(0), ("reaction:1:0",)),
        Job("reaction:2:0", R, D(3) * DAY, ("done:1", "done:9")),
    ]
    st = steady_state(batch, {R: 10}, 7 * DAY, batches=3, logins={R: D("3.5") * DAY})
    starts = {p.job.key: p.start / DAY for p in st.schedule.placed}
    assert starts["1:reaction:1:0"] == 7
    assert starts["1:reaction:2:0"] == D("10.5")
    assert starts["2:reaction:2:0"] == D("17.5")


def test_a_job_of_no_time_doesnt_skip_what_ends_later() -> None:
    jobs = [
        Job("a", M, D(0), release=D(10)),
        Job("b", M, D(5)),
        Job("c", M, D(1), ("b",)),
    ]
    starts = {p.job.key: p.start for p in schedule(jobs, {M: 2}).placed}
    assert starts["c"] == 5
