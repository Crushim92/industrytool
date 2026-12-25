"""The routine's jobs and your characters, ready for engine.assign.

Joins what the engine can't know on its own: each character's slots and
skills (from their last skill read, see catalog.character_skills), and for
each job its facility, the skills its blueprint requires (from the SDE), and
for invention what its chance depends on.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from decimal import Decimal
from typing import Any

from industrytool.catalog import character_skills
from industrytool.catalog.catalog import Catalog
from industrytool.engine.assign import ChanceSkills, CharacterSkills, JobToAssign
from industrytool.engine.plan import InventionStep, ProductionPlan, Step
from industrytool.engine.routine import Routine, RoutineJob
from industrytool.engine.types import Activity, SkillRequirement


def characters(
    skill_reads: Iterable[tuple[int, str, Mapping[str, Any]]],
    skill_id: Callable[[str], int | None],
) -> list[CharacterSkills]:
    """Characters from (character id, name, ESI skill list), in the order given."""
    return [
        CharacterSkills(
            character_id,
            name,
            character_skills.slots([skills], skill_id),
            character_skills.levels([skills]),
        )
        for character_id, name, skills in skill_reads
    ]


def routine_jobs(routine: Routine, plan: ProductionPlan, catalog: Catalog) -> list[JobToAssign]:
    """Every job the routine starts in one cycle, with where and how to install it."""
    steps = {(s.activity, s.item.type_id): s for s in plan.steps}
    inventions: dict[int, InventionStep] = {}
    for inv in plan.inventions:
        inventions.setdefault(inv.item.type_id, inv)
    return [
        _job(day.day, job, steps, inventions, catalog)
        for day in routine.days
        for job in day.started
    ]


def _job(
    day: int,
    job: RoutineJob,
    steps: Mapping[tuple[str, int], Step],
    inventions: Mapping[int, InventionStep],
    catalog: Catalog,
) -> JobToAssign:
    site, detail = "", ""
    required: tuple[SkillRequirement, ...] | None = None
    chance: ChanceSkills | None = None
    inv = inventions.get(job.type_id)
    if job.activity in ("copy", "invent") and inv is not None:
        source = _source(catalog, job.type_id)
        spec = None
        if source is not None:
            blueprint = catalog.static.blueprints.get(source)
            activity = Activity.COPYING if job.activity == "copy" else Activity.INVENTION
            spec = blueprint.activities.get(activity) if blueprint else None
        required = spec.skills if spec is not None else None
        if job.activity == "copy":
            site, detail = _copy_site(catalog, source) or inv.site, _name(catalog, source)
        else:
            site, detail = inv.site, inv.decryptor
            chance = _chance(catalog, inv, required or ())
    else:
        step = steps.get((job.activity, job.type_id))
        if step is not None:
            site = step.site
            detail = _copy(inv) if inv is not None else step.blueprint
        required = _build_skills(catalog, job.type_id, job.activity)
    return JobToAssign(
        day=day,
        key=job.key,
        kind=job.kind,
        label=job.label,
        runs=job.runs,
        start=job.start,
        seconds=job.seconds,
        site=site,
        detail=detail,
        required=required,
        chance=chance,
        age=job.age,
    )


def _source(catalog: Catalog, type_id: int) -> int | None:
    """The blueprint the item's invented blueprint comes from."""
    producer = catalog.static.producers.get(type_id)
    return catalog.invention_source(producer[0]) if producer else None


def _name(catalog: Catalog, type_id: int | None) -> str:
    item = catalog.static.item(type_id) if type_id is not None else None
    return item.name if item else ""


def _copy_site(catalog: Catalog, source: int | None) -> str | None:
    item = catalog.static.item(source) if source is not None else None
    facility = catalog.facility(Activity.COPYING, item) if item else None
    return facility.name if facility else None


def _copy(inv: InventionStep) -> str:
    """Which invented copy a T2 build uses."""
    return f"invented copy, {inv.runs_per_copy} runs, ME {inv.me} TE {inv.te}, {inv.decryptor}"


def _build_skills(
    catalog: Catalog, type_id: int, activity: str
) -> tuple[SkillRequirement, ...] | None:
    """Skills the item's blueprint requires for this job; None if the SDE has no blueprint."""
    producer = catalog.static.producers.get(type_id)
    if producer is None or producer[1].value != activity:
        return None
    spec = catalog.static.blueprints[producer[0]].activities.get(producer[1])
    return spec.skills if spec is not None else None


def _chance(
    catalog: Catalog, inv: InventionStep, required: tuple[SkillRequirement, ...]
) -> ChanceSkills:
    """The skills the invention's chance depends on, as engine.invention reads them."""
    encryption = [r.skill_id for r in required if r.skill_id in catalog.encryption_skills]
    datacores = tuple(r.skill_id for r in required if r.skill_id not in catalog.encryption_skills)
    constants = catalog.constants.invention
    skills = ChanceSkills(
        encryption=encryption[0] if encryption else None,
        datacores=datacores[:2],
        planned_chance=inv.chance,
        planned_factor=Decimal(0),
        encryption_divisor=Decimal(constants.encryption_divisor),
        datacore_divisor=Decimal(constants.datacore_divisor),
    )
    return replace(skills, planned_factor=skills.factor(catalog.skills.levels))
