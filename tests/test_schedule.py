"""The job scheduler (engine.schedule), on small cases with obvious answers."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from industrytool.engine.schedule import (
    Job,
    SlotKind,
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
