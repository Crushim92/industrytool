"""Skill levels and job slots from characters' skill lists."""

from __future__ import annotations

from typing import Any

from industrytool.catalog.character_skills import levels, slots
from industrytool.engine.schedule import SlotKind

IDS = {"Mass Production": 3387, "Advanced Mass Production": 24625,
       "Laboratory Operation": 3406, "Advanced Laboratory Operation": 24624,
       "Mass Reactions": 45748, "Advanced Mass Reactions": 45749}  # fmt: skip


def skills(**trained: int) -> dict[str, Any]:
    return {
        "skills": [
            {"skill_id": IDS.get(name.replace("_", " "), int(name.removeprefix("s"))
                                 if name.startswith("s") and name[1:].isdigit() else 0),
             "active_skill_level": level, "trained_skill_level": level}
            for name, level in trained.items()
        ]
    }  # fmt: skip


def test_best_level_any_character_can_use() -> None:
    a = {
        "skills": [
            {"skill_id": 1, "active_skill_level": 3},
            {"skill_id": 2, "active_skill_level": 5},
        ]
    }
    b = {
        "skills": [
            {"skill_id": 1, "active_skill_level": 5},
            {"skill_id": 3, "active_skill_level": 0},
        ]
    }
    assert levels([a, b]) == {1: 5, 2: 5, 3: 0}
    assert levels([{}]) == {}


def test_slots_add_up_over_characters() -> None:
    maxed = skills(**{"Mass_Production": 5, "Advanced_Mass_Production": 5,
                      "Laboratory_Operation": 5, "Advanced_Laboratory_Operation": 5,
                      "Mass_Reactions": 5, "Advanced_Mass_Reactions": 5})  # fmt: skip
    novice = skills(Mass_Production=2)
    counts = slots([maxed, novice], IDS.get)
    assert counts == {SlotKind.MANUFACTURING: 11 + 3, SlotKind.SCIENCE: 11 + 1,
                      SlotKind.REACTION: 11 + 1}  # fmt: skip
    assert slots([], IDS.get) == dict.fromkeys(SlotKind, 0)
