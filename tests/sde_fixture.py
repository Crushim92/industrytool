"""A tiny synthetic SDE, shaped like the real one (field names as of 2026-12).

Values for structures, rigs, skills and decryptors are copied from the real SDE
so the tests exercise real bonus data. Type ids are real where it helps.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# ids
TRITANIUM, PYERITE, MORPHITE = 34, 35, 11399
MOD_T1, MOD_T1_BP = 2046, 2047  # Damage Control I
MOD_T2, MOD_T2_BP = 2048, 2049  # Damage Control II
DATACORE_A, DATACORE_B = 20416, 25887
SHIP, SHIP_BP = 587, 691  # Rifter
FACTION_MOD, FACTION_MOD_BP = 98823, 99057
GAS, REACTION_OUT, REACTION_BP = 30375, 16670, 46206
RAITARU, TATARA = 35825, 35836
ME_RIG = 43920  # Standup M-Set Equipment Manufacturing Material Efficiency I
REACTOR_RIG = 46497  # Standup L-Set Reactor Efficiency II
THUKKER_RIG = 90001  # a Thukker rig: its own material attribute besides the usual one
INDUSTRY, ADV_INDUSTRY, REACTIONS = 3380, 3388, 45746
MECH_ENG, ELEC_ENG, ENCRYPTION = 11452, 11453, 23087
DECRYPTOR = 34201  # Accelerant
OLD_DECRYPTOR = 23180
JITA, LOWSEC, NULLSEC = 30000142, 30002813, 30004759
JITA_STATION = 60003760

ATTR = {
    "strEngMatBonus": 2600,
    "strEngCostBonus": 2601,
    "strEngTimeBonus": 2602,
    "attributeEquipmentManufactureMaterialMultiplier": 2538,
    "reactionCompMatMultiplier": 2718,
    "reactionCompTimeMultiplier": 2717,
    "strReactionTimeMultiplier": 2721,
    "hiSecModifier": 2355,
    "lowSecModifier": 2356,
    "nullSecModifier": 2357,
    "attributeEngRigMatBonus": 2594,
    "attributeEngRigTimeBonus": 2593,
    "attributeEngRigCostBonus": 2595,
    "RefRigMatBonus": 2714,
    "attributeThukkerEngRigMatBonus": 2653,
    "RefRigTimeBonus": 2713,
    "manufacturingTimeBonus": 440,
    "advancedIndustrySkillIndustryJobTimeBonus": 1961,
    "reactionTimeBonus": 2660,
    "manufactureTimePerLevel": 1982,
    "copySpeedBonus": 387,
    "mineralNeedResearchBonus": 468,
    "blueprintmanufactureTimeBonus": 452,
    "inventionPropabilityMultiplier": 1112,
    "inventionMEModifier": 1113,
    "inventionTEModifier": 1114,
    "inventionMaxRunModifier": 1124,
}


def _name(text: str) -> dict[str, str]:
    return {"en": text, "de": text}


def _type(type_id: int, name: str, group: int, **extra: Any) -> dict[str, Any]:
    return {
        "typeID": type_id,
        "groupID": group,
        "name": _name(name),
        "published": True,
        "portionSize": 1,
        "volume": 1.0,
        **extra,
    }


def tables() -> dict[str, list[dict[str, Any]]]:
    categories = [
        (4, "Material"),
        (6, "Ship"),
        (7, "Module"),
        (9, "Blueprint"),
        (16, "Skill"),
        (17, "Commodity"),
        (24, "Reaction"),
        (35, "Decryptors"),
        (65, "Structure"),
        (66, "Structure Module"),
    ]
    groups = [
        (18, 4, "Mineral"),
        (25, 6, "Frigate"),
        (60, 7, "Damage Control"),
        (105, 9, "Frigate Blueprint"),
        (140, 9, "Damage Control Blueprint"),
        (333, 17, "Datacores"),
        (268, 16, "Production"),
        (270, 16, "Science"),
        (1218, 16, "Resource Processing"),
        (1304, 35, "Generic Decryptor"),
        (728, 35, "Decryptors - Amarr"),
        (1404, 65, "Engineering Complex"),
        (1406, 65, "Refinery"),
        (1816, 66, "Structure Engineering Rig M - ME"),
        (1939, 66, "Structure Refinery Rig L"),
        (429, 4, "Composite"),
        (711, 4, "Gas"),
        (1888, 9, "Composite Reaction Formulas"),
    ]
    types = [
        _type(TRITANIUM, "Tritanium", 18, marketGroupID=1857, volume=0.01),
        _type(PYERITE, "Pyerite", 18, marketGroupID=1857, volume=0.01),
        _type(MORPHITE, "Morphite", 18, marketGroupID=1857, volume=0.01),
        _type(MOD_T1, "Damage Control I", 60, marketGroupID=615, metaGroupID=1, volume=5),
        _type(MOD_T1_BP, "Damage Control I Blueprint", 140, marketGroupID=1542, metaGroupID=1),
        _type(
            MOD_T2,
            "Damage Control II",
            60,
            marketGroupID=615,
            metaGroupID=2,
            variationParentTypeID=MOD_T1,
            volume=5,
        ),
        _type(MOD_T2_BP, "Damage Control II Blueprint", 140, marketGroupID=1542, metaGroupID=2),
        _type(DATACORE_A, "Datacore - Mechanical Engineering", 333, marketGroupID=1880),
        _type(DATACORE_B, "Datacore - Electronic Engineering", 333, marketGroupID=1880),
        _type(
            SHIP, "Rifter", 25, marketGroupID=64, metaGroupID=1, packagedVolume=2500, volume=27289
        ),
        _type(SHIP_BP, "Rifter Blueprint", 105, marketGroupID=264),
        _type(
            FACTION_MOD,
            "True Sansha Damage Control",
            60,
            marketGroupID=1696,
            metaGroupID=4,
            variationParentTypeID=MOD_T1,
        ),
        _type(
            FACTION_MOD_BP,
            "True Sansha Damage Control Blueprint",
            140,
            marketGroupID=1548,
            metaGroupID=4,
        ),
        _type(GAS, "Fullerite-C50", 711, marketGroupID=1859),
        _type(REACTION_OUT, "Fullerides", 429, marketGroupID=500),
        _type(REACTION_BP, "Fullerides Reaction Formula", 1888, marketGroupID=1849),
        _type(RAITARU, "Raitaru", 1404, marketGroupID=2324),
        _type(TATARA, "Tatara", 1406, marketGroupID=2325),
        _type(
            ME_RIG,
            "Standup M-Set Equipment Manufacturing Material Efficiency I",
            1816,
            marketGroupID=2347,
        ),
        _type(REACTOR_RIG, "Standup L-Set Reactor Efficiency II", 1939, marketGroupID=2348),
        _type(THUKKER_RIG, "Standup M-Set Thukker Equipment Efficiency", 1816),
        _type(INDUSTRY, "Industry", 268, marketGroupID=369),
        _type(ADV_INDUSTRY, "Advanced Industry", 268, marketGroupID=369),
        _type(REACTIONS, "Reactions", 1218, marketGroupID=369),
        _type(MECH_ENG, "Mechanical Engineering", 270, marketGroupID=375),
        _type(ELEC_ENG, "Electronic Engineering", 270, marketGroupID=375),
        _type(ENCRYPTION, "Amarr Encryption Methods", 270, marketGroupID=375),
        _type(DECRYPTOR, "Accelerant Decryptor", 1304, marketGroupID=1873),
        _type(OLD_DECRYPTOR, "Occult Process", 728, marketGroupID=1873),
    ]
    blueprints = [
        {
            "blueprintTypeID": MOD_T1_BP,
            "maxProductionLimit": 300,
            "activities": {
                "manufacturing": {
                    "time": 600,
                    "materials": [
                        {"typeID": TRITANIUM, "quantity": 1000},
                        {"typeID": PYERITE, "quantity": 100},
                    ],
                    "products": [{"typeID": MOD_T1, "quantity": 1}],
                    "skills": [{"typeID": INDUSTRY, "level": 1}],
                },
                "copying": {"time": 480},
                "invention": {
                    "time": 63900,
                    "materials": [
                        {"typeID": DATACORE_A, "quantity": 2},
                        {"typeID": DATACORE_B, "quantity": 2},
                    ],
                    "products": [{"typeID": MOD_T2_BP, "quantity": 10, "probability": 0.34}],
                    "skills": [
                        {"typeID": MECH_ENG, "level": 1},
                        {"typeID": ELEC_ENG, "level": 1},
                        {"typeID": ENCRYPTION, "level": 1},
                    ],
                },
                "research_material": {"time": 210},
                "research_time": {"time": 210},
            },
        },
        {
            "blueprintTypeID": MOD_T2_BP,
            "maxProductionLimit": 10,
            "activities": {
                "manufacturing": {
                    "time": 2340,
                    "materials": [
                        {"typeID": MOD_T1, "quantity": 1},
                        {"typeID": MORPHITE, "quantity": 10},
                    ],
                    "products": [{"typeID": MOD_T2, "quantity": 1}],
                    "skills": [
                        {"typeID": INDUSTRY, "level": 5},
                        {"typeID": MECH_ENG, "level": 1},
                    ],
                },
            },
        },
        {
            "blueprintTypeID": SHIP_BP,
            "maxProductionLimit": 30,
            "activities": {
                "manufacturing": {
                    "time": 6000,
                    "materials": [{"typeID": TRITANIUM, "quantity": 32000}],
                    "products": [{"typeID": SHIP, "quantity": 1}],
                },
            },
        },
        {
            "blueprintTypeID": FACTION_MOD_BP,
            "maxProductionLimit": 1,
            "activities": {
                "manufacturing": {
                    "time": 600,
                    "materials": [{"typeID": TRITANIUM, "quantity": 10}],
                    "products": [{"typeID": FACTION_MOD, "quantity": 1}],
                },
            },
        },
        {
            "blueprintTypeID": REACTION_BP,
            "maxProductionLimit": 1000,
            "activities": {
                "reaction": {
                    "time": 10800,
                    "materials": [{"typeID": GAS, "quantity": 100}],
                    "products": [{"typeID": REACTION_OUT, "quantity": 3000}],
                    "skills": [{"typeID": REACTIONS, "level": 1}],
                },
            },
        },
    ]
    dogma_values: dict[int, dict[str, float]] = {
        RAITARU: {"strEngMatBonus": 0.99, "strEngCostBonus": 0.97, "strEngTimeBonus": 0.85},
        TATARA: {"strReactionTimeMultiplier": 0.75},
        ME_RIG: {
            "hiSecModifier": 1,
            "lowSecModifier": 1.9,
            "nullSecModifier": 2.1,
            "attributeEngRigMatBonus": -2,
            "attributeEngRigTimeBonus": 0,
            "attributeEngRigCostBonus": 0,
        },
        THUKKER_RIG: {
            "hiSecModifier": 1,
            "lowSecModifier": 1.9,
            "nullSecModifier": 2.1,
            "attributeEngRigMatBonus": -2,
            "attributeThukkerEngRigMatBonus": -3.7,
        },
        REACTOR_RIG: {
            "lowSecModifier": 1,
            "nullSecModifier": 1.1,
            "RefRigMatBonus": -2.4,
            "RefRigTimeBonus": -24,
        },
        INDUSTRY: {"manufacturingTimeBonus": -4},
        ADV_INDUSTRY: {"advancedIndustrySkillIndustryJobTimeBonus": -3},
        REACTIONS: {"reactionTimeBonus": -4},
        MECH_ENG: {"manufactureTimePerLevel": -1},
        ELEC_ENG: {"manufactureTimePerLevel": -1},
        DECRYPTOR: {
            "inventionPropabilityMultiplier": 1.2,
            "inventionMEModifier": 2,
            "inventionTEModifier": 10,
            "inventionMaxRunModifier": 1,
        },
        OLD_DECRYPTOR: {
            "inventionPropabilityMultiplier": 1.1,
            "inventionMEModifier": 0,
            "inventionTEModifier": 0,
            "inventionMaxRunModifier": 0,
        },
    }
    type_dogma = [
        {
            "typeID": type_id,
            "dogmaAttributes": [{"attributeID": ATTR[k], "value": v} for k, v in values.items()],
            "dogmaEffects": [],
        }
        for type_id, values in dogma_values.items()
    ]
    structure_mods = {
        "manufacturing": {
            "material": [{"dogmaAttributeID": 2600}],
            "time": [{"dogmaAttributeID": 2602}],
            "cost": [{"dogmaAttributeID": 2601}],
        },
        "invention": {"cost": [{"dogmaAttributeID": 2601}], "time": [{"dogmaAttributeID": 2602}]},
        "copying": {"cost": [{"dogmaAttributeID": 2601}], "time": [{"dogmaAttributeID": 2602}]},
        "researchMaterial": {"time": [{"dogmaAttributeID": 2602}]},
    }
    modifier_sources = [
        {"typeID": RAITARU, **structure_mods},
        {"typeID": TATARA, "reaction": {"material": [], "time": [{"dogmaAttributeID": 2721}]}},
        {
            "typeID": ME_RIG,
            "manufacturing": {"material": [{"dogmaAttributeID": 2538, "filterID": 2}]},
        },
        {
            "typeID": THUKKER_RIG,
            "manufacturing": {"material": [{"dogmaAttributeID": 2538, "filterID": 2}]},
        },
        {
            "typeID": REACTOR_RIG,
            "reaction": {
                "material": [{"dogmaAttributeID": 2718, "filterID": 18}],
                "time": [{"dogmaAttributeID": 2717, "filterID": 18}],
            },
        },
    ]
    target_filters = [
        {"targetFilterID": 2, "categoryIDs": [7, 20, 22], "groupIDs": [12], "name": "Equipment"},
        {
            "targetFilterID": 18,
            "categoryIDs": [],
            "groupIDs": [428, 429],
            "name": "Composite Reactions",
        },
    ]
    return {
        "categories": [
            {"categoryID": c, "name": _name(n), "published": True} for c, n in categories
        ],
        "groups": [
            {
                "groupID": g,
                "categoryID": c,
                "name": _name(n),
                "published": True,
                "anchorable": False,
            }
            for g, c, n in groups
        ],
        "metaGroups": [
            {"metaGroupID": 1, "name": _name("Tech I")},
            {"metaGroupID": 2, "name": _name("Tech II")},
            {"metaGroupID": 4, "name": _name("Faction")},
        ],
        "marketGroups": [{"marketGroupID": 1, "name": _name("Root"), "hasTypes": False}],
        "types": types,
        "blueprints": blueprints,
        "dogmaAttributes": [
            {"attributeID": a, "name": n, "defaultValue": 0, "dataType": 4} for n, a in ATTR.items()
        ],
        "typeDogma": type_dogma,
        "industryModifierSources": modifier_sources,
        "industryTargetFilters": target_filters,
        "mapRegions": [{"regionID": 10000002, "name": _name("The Forge")}],
        "mapSolarSystems": [
            {
                "solarSystemID": JITA,
                "regionID": 10000002,
                "name": _name("Jita"),
                "securityStatus": 0.9459,
            },
            {
                "solarSystemID": LOWSEC,
                "regionID": 10000002,
                "name": _name("Lowsec"),
                "securityStatus": 0.35,
            },
            {
                "solarSystemID": NULLSEC,
                "regionID": 10000002,
                "name": _name("Nullsec"),
                "securityStatus": -0.25,
            },
        ],
        "npcStations": [{"stationID": JITA_STATION, "solarSystemID": JITA, "typeID": 1529}],
    }


def write_tables(
    directory: Path, data: dict[str, list[dict[str, Any]]] | None = None
) -> dict[str, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    files = {}
    for table, rows in (data or tables()).items():
        path = directory / f"{table}.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        files[table] = path
    return files
