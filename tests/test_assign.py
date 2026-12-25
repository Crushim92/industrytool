"""Giving the routine's jobs to characters (engine.assign)."""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from industrytool.engine.assign import (
    ChanceSkills,
    CharacterSkills,
    JobToAssign,
    Reason,
    assign,
)
from industrytool.engine.schedule import SlotKind
from industrytool.engine.types import SkillRequirement

M, R, S = SlotKind.MANUFACTURING, SlotKind.REACTION, SlotKind.SCIENCE
DAY = D(86400)
WEEK = 7 * DAY
INDUSTRY, REACTIONS, ENC, DC1, DC2 = 1, 2, 3, 4, 5


def pilot(n: int, m: int = 0, r: int = 0, s: int = 0, **levels: int) -> CharacterSkills:
    ids = {"industry": INDUSTRY, "reactions": REACTIONS, "enc": ENC, "dc1": DC1, "dc2": DC2}
    return CharacterSkills(
        n, f"Pilot {n}", {M: m, R: r, S: s}, {ids[k]: v for k, v in levels.items()}
    )


def job(
    key: str,
    kind: SlotKind = M,
    *,
    day: int = 1,
    hours: int = 12,
    site: str = "EC",
    required: tuple[SkillRequirement, ...] | None = None,
    chance: ChanceSkills | None = None,
) -> JobToAssign:
    return JobToAssign(
        day=day,
        key=key,
        kind=kind,
        label=f"Item {key}",
        runs=1,
        start=(day - 1) * DAY,
        seconds=hours * D(3600),
        site=site,
        required=required,
        chance=chance,
    )


def owner(result: object, key: str) -> int | None:
    from industrytool.engine.assign import Assignment

    assert isinstance(result, Assignment)
    return next((g.character_id for g in result.given if g.job.key == key), None)


def test_fills_the_first_character_before_the_next() -> None:
    result = assign([job(str(n)) for n in range(3)], [pilot(1, m=2), pilot(2, m=2)], WEEK)
    assert [owner(result, str(n)) for n in range(3)] == [1, 1, 2]
    assert not result.not_given


def test_a_slot_is_free_again_once_its_job_ends() -> None:
    # Two 12-hour jobs, one a day apart: one slot does both.
    jobs = [job("a", day=1), job("b", day=2)]
    result = assign(jobs, [pilot(1, m=1)], WEEK)
    assert {owner(result, "a"), owner(result, "b")} == {1}


def test_a_job_past_the_cycle_end_takes_its_slot_at_the_start_too() -> None:
    # Started on day 7 for two days: last cycle's copy runs on day 1 of this one.
    jobs = [job("late", day=7, hours=48), job("early", day=1, hours=12)]
    result = assign(jobs, [pilot(1, m=1), pilot(2, m=1)], WEEK)
    assert owner(result, "early") == 1  # starts earlier, so placed first
    assert owner(result, "late") == 2  # would overlap "early" on pilot 1


def test_a_job_longer_than_the_cycle_holds_more_than_one_slot() -> None:
    # Ten days on a week's cycle: this cycle's and last cycle's copies overlap.
    result = assign([job("long", hours=240)], [pilot(1, m=1), pilot(2, m=2)], WEEK)
    assert owner(result, "long") == 2


def test_what_does_not_fit_is_reported_with_why() -> None:
    reaction = job("r", R, required=(SkillRequirement(REACTIONS, 1),))
    jobs = [job("a"), job("b"), reaction]
    result = assign(jobs, [pilot(1, m=1, r=1)], WEEK)
    reasons = {n.job.key: n.reason for n in result.not_given}
    assert reasons == {"b": Reason.NO_SLOT, "r": Reason.NO_SKILLS}
    unfit = result.unfit_days()
    assert [(day.day, reason, [line.label for line in day.lines]) for day, reason in unfit] == [
        (1, Reason.NO_SKILLS, ["Item r"]),
        (1, Reason.NO_SLOT, ["Item b"]),
    ]


def test_skills_gate_jobs() -> None:
    t2 = job("t2", required=(SkillRequirement(INDUSTRY, 5),))
    result = assign([t2], [pilot(1, m=5, industry=4), pilot(2, m=5, industry=5)], WEEK)
    assert owner(result, "t2") == 2


def test_unknown_requirements_go_by_slots_only() -> None:
    result = assign([job("x", required=None)], [pilot(1, m=1)], WEEK)
    assert owner(result, "x") == 1


def chance_skills(planned: str = "0.4") -> ChanceSkills:
    planned_factor = 1 + D(5) / 40 + D(10) / 30  # the planner had every skill at 5
    return ChanceSkills(ENC, (DC1, DC2), D(planned), planned_factor, D(40), D(30))


def test_invention_goes_to_the_best_inventor_first() -> None:
    weak = pilot(1, s=5, enc=3, dc1=3, dc2=3)
    strong = pilot(2, s=5, enc=5, dc1=5, dc2=4)
    invent = job("inv", S, chance=chance_skills())
    copy = job("copy", S)  # starts at the same time, given out after invention
    result = assign([copy, invent], [weak, strong], WEEK)
    assert owner(result, "inv") == 2
    given = next(g for g in result.given if g.job.key == "inv")
    factor = 1 + D(5) / 40 + D(9) / 30
    assert given.chance == D("0.4") * factor / chance_skills().planned_factor
    assert given.chance is not None and given.chance < D("0.4")
    # The copy has no skill preference: it follows the inventor to the same facility,
    # and goes to the first character when it is elsewhere.
    assert owner(result, "copy") == 2
    elsewhere = job("copy", S, site="Lab")
    assert owner(assign([elsewhere, invent], [weak, strong], WEEK), "copy") == 1


def test_a_character_chance_is_capped_at_one() -> None:
    skills = chance_skills("0.99")
    assert skills.chance({ENC: 5, DC1: 5, DC2: 5}) == D("0.99")
    assert ChanceSkills(ENC, (), D("0.9"), D(1), D(40), D(30)).chance({ENC: 5}) == 1


def test_characters_keep_to_one_facility() -> None:
    jobs = [job("a", site="EC 1"), job("b", site="EC 2"), job("c", site="EC 1")]
    result = assign(jobs, [pilot(1, m=5), pilot(2, m=5)], WEEK)
    assert [owner(result, k) for k in "abc"] == [1, 2, 1]
    by = result.by_character()
    assert [c.sites for c in by] == [("EC 1",), ("EC 2",)]


def test_per_character_view_groups_alike_jobs_by_day() -> None:
    jobs = [job("a"), job("b"), job("c", day=3), job("d", R)]
    result = assign(jobs, [pilot(1, m=5, r=1), pilot(2, m=1)], WEEK)
    first, second = result.by_character()
    assert [d.day for d in first.days] == [1, 3]
    assert [(line.kind, line.label) for line in first.days[0].lines] == [
        (R, "Item d"),
        (M, "Item a"),
        (M, "Item b"),
    ]
    assert first.jobs(M) == 3 and first.jobs(R) == 1
    assert result.jobs(M) == 3 and result.slots(M) == 6 and result.slots(S) == 0
    assert second.days == ()  # idle characters are listed too


def test_same_input_same_assignment() -> None:
    jobs = [job(str(n), day=1 + n % 7, hours=30) for n in range(40)]
    crew = [pilot(n, m=3) for n in range(5)]
    assert assign(jobs, crew, WEEK) == assign(list(reversed(jobs)), crew, WEEK)


def test_the_cycle_must_be_positive() -> None:
    with pytest.raises(ValueError):
        assign([], [], D(0))
