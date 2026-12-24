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


def test_best_original_of_each_blueprint() -> None:
    from industrytool.catalog.character_blueprints import originals

    def bp(type_id: int, me: int, te: int, quantity: int) -> dict[str, Any]:
        return {"type_id": type_id, "material_efficiency": me, "time_efficiency": te,
                "quantity": quantity, "runs": -1 if quantity == -1 else 10}  # fmt: skip

    character = [bp(1, 8, 16, -1), bp(2, 10, 20, -2)]  # 2 is a copy
    corporation = [bp(1, 10, 4, -1), bp(1, 10, 2, -1), bp(3, 0, 0, -1)]
    assert originals([character, corporation]) == {1: (10, 4), 3: (0, 0)}
