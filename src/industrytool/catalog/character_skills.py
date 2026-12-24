"""Skill levels and job slots from logged-in characters' skills (ESI's skill lists).

Skills: each skill at the best level any character can use now
(``active_skill_level``, which an Alpha clone caps). That is a little optimistic,
since one job runs on one character's skills, but the planner takes one set.

Slots: each character has one of each kind, plus one per level of two skills.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from industrytool.engine.schedule import SlotKind

# Skills that add a slot per level, per kind of slot.
SLOT_SKILLS = {
    SlotKind.MANUFACTURING: ("Mass Production", "Advanced Mass Production"),
    SlotKind.SCIENCE: ("Laboratory Operation", "Advanced Laboratory Operation"),
    SlotKind.REACTION: ("Mass Reactions", "Advanced Mass Reactions"),
}


def levels(skill_lists: Iterable[Mapping[str, Any]]) -> dict[int, int]:
    """Skill ID -> the best level any character can use."""
    best: dict[int, int] = {}
    for skills in skill_lists:
        for s in skills.get("skills", []):
            skill_id, level = int(s["skill_id"]), int(s["active_skill_level"])
            best[skill_id] = max(level, best.get(skill_id, 0))
    return best


def slots(
    skill_lists: Iterable[Mapping[str, Any]], skill_id: Callable[[str], int | None]
) -> dict[SlotKind, int]:
    """Slots of each kind over all the characters."""
    ids = {kind: [skill_id(name) for name in names] for kind, names in SLOT_SKILLS.items()}
    total = dict.fromkeys(SLOT_SKILLS, 0)
    for skills in skill_lists:
        trained = {
            int(s["skill_id"]): int(s["active_skill_level"]) for s in skills.get("skills", [])
        }
        for kind, skill_ids in ids.items():
            total[kind] += 1 + sum(trained.get(i, 0) for i in skill_ids if i is not None)
    return total
