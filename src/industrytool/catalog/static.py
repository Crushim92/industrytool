"""In-memory view of the static-data database, shaped for the engine.

Loaded once per SDE release (a couple of seconds); everything after that is
dictionary lookups.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from industrytool.engine.types import (
    Activity,
    ActivitySpec,
    Blueprint,
    Item,
    Kind,
    Material,
    Product,
    SkillRequirement,
)
from industrytool.sde.importer import SCHEMA_VERSION
from industrytool.store import connect

# Categories whose dogma we keep in memory (bonus sources and skill effects).
_DOGMA_CATEGORIES = (16, 65, 66)  # Skill, Structure, Structure Module
_DOGMA_EXTRA_CATEGORIES = (35,)  # Decryptors


@dataclass(frozen=True)
class TypeInfo:
    item: Item
    group_name: str
    category_name: str
    published: bool
    market_group_id: int | None
    meta_group_id: int | None
    tech_level: int | None
    variation_parent: int | None


@dataclass(frozen=True)
class ModifierRef:
    activity: Activity
    kind: Kind
    attribute_id: int
    filter_id: int | None


@dataclass(frozen=True)
class SolarSystem:
    system_id: int
    name: str
    region_id: int
    security: Decimal


def _dec(value: float) -> Decimal:
    return Decimal(repr(value))


class StaticData:
    def __init__(self, path: Path) -> None:
        conn = connect(path, read_only=True)
        try:
            self._load(conn)
        finally:
            conn.close()

    # -- loading --------------------------------------------------------------

    def _load(self, conn: sqlite3.Connection) -> None:
        q = conn.execute
        self.release = dict(q("SELECT key, value FROM meta").fetchall())
        if self.release.get("schema_version") != str(SCHEMA_VERSION):
            raise RuntimeError(
                "static data was built by an older version; run `industrytool sde update`"
            )
        self.categories = dict(q("SELECT category_id, name FROM categories").fetchall())
        groups = q("SELECT group_id, category_id, name FROM groups").fetchall()
        self.group_names = {g: n for g, _, n in groups}
        self.group_category = {g: c for g, c, _ in groups}
        self.group_ids_by_name: dict[str, int] = {n: g for g, _, n in groups}
        self.meta_groups = dict(q("SELECT meta_group_id, name FROM meta_groups").fetchall())

        self.types: dict[int, TypeInfo] = {}
        self.type_ids_by_name: dict[str, int] = {}
        self._ids_by_lower_name: dict[str, int] = {}
        for row in q(
            "SELECT type_id, name, group_id, market_group_id, meta_group_id, tech_level, "
            "COALESCE(packaged_volume, volume, 0), published, variation_parent_type_id FROM types"
        ):
            (type_id, name, group_id, market_group, meta_group, tech, volume, published, parent) = (
                row
            )
            category = self.group_category.get(group_id, 0)
            item = Item(type_id, name, group_id, category, _dec(volume))
            self.types[type_id] = TypeInfo(
                item,
                self.group_names.get(group_id, ""),
                self.categories.get(category, ""),
                bool(published),
                market_group,
                meta_group,
                tech,
                parent,
            )
            if published or name not in self.type_ids_by_name:
                self.type_ids_by_name[name] = type_id
                self._ids_by_lower_name[name.lower()] = type_id

        self._load_blueprints(conn)
        self._load_dogma(conn)

        self.modifiers: dict[int, list[ModifierRef]] = defaultdict(list)
        for type_id, activity, kind, attr, filter_id in q(
            "SELECT type_id, activity, kind, attribute_id, filter_id FROM industry_modifiers"
        ):
            self.modifiers[type_id].append(
                ModifierRef(Activity(activity), Kind(kind), attr, filter_id)
            )
        self.filters: dict[int, tuple[frozenset[int], frozenset[int]]] = {}
        members: dict[int, tuple[set[int], set[int]]] = defaultdict(lambda: (set(), set()))
        for filter_id, kind, member in q(
            "SELECT filter_id, member_kind, member_id FROM industry_filter_members"
        ):
            members[filter_id][0 if kind == "group" else 1].add(member)
        for filter_id in [r[0] for r in q("SELECT filter_id FROM industry_filters")]:
            g, c = members[filter_id]
            self.filters[filter_id] = (frozenset(g), frozenset(c))

        self.regions = dict(q("SELECT region_id, name FROM regions").fetchall())
        self.systems: dict[int, SolarSystem] = {}
        self.system_ids_by_name: dict[str, int] = {}
        for system_id, region_id, name, sec in q(
            "SELECT solar_system_id, region_id, name, security_status FROM solar_systems"
        ):
            self.systems[system_id] = SolarSystem(system_id, name, region_id, _dec(sec))
            self.system_ids_by_name[name.lower()] = system_id
        self.station_system = dict(q("SELECT station_id, solar_system_id FROM npc_stations"))

    def _load_blueprints(self, conn: sqlite3.Connection) -> None:
        q = conn.execute
        materials: dict[tuple[int, str], list[Material]] = defaultdict(list)
        for bp, act, type_id, qty in q(
            "SELECT blueprint_type_id, activity, type_id, quantity FROM blueprint_materials"
        ):
            materials[(bp, act)].append(Material(type_id, qty))
        products: dict[tuple[int, str], list[Product]] = defaultdict(list)
        for bp, act, type_id, qty, prob in q(
            "SELECT blueprint_type_id, activity, type_id, quantity, probability "
            "FROM blueprint_products"
        ):
            if type_id in self.types:  # CCP's data has a few products of removed types
                products[(bp, act)].append(
                    Product(type_id, qty, _dec(prob) if prob is not None else None)
                )
        skills: dict[tuple[int, str], list[SkillRequirement]] = defaultdict(list)
        for bp, act, skill, level in q(
            "SELECT blueprint_type_id, activity, skill_type_id, level FROM blueprint_skills"
        ):
            skills[(bp, act)].append(SkillRequirement(skill, level))

        activities: dict[int, dict[Activity, ActivitySpec]] = defaultdict(dict)
        for bp, act, time in q(
            "SELECT blueprint_type_id, activity, time FROM blueprint_activities"
        ):
            key = (bp, act)
            activities[bp][Activity(act)] = ActivitySpec(
                time,
                tuple(materials[key]),
                tuple(products[key]),
                tuple(skills[key]),
            )
        self.blueprints: dict[int, Blueprint] = {
            bp: Blueprint(bp, limit, activities.get(bp, {}))
            for bp, limit in q("SELECT blueprint_type_id, max_production_limit FROM blueprints")
        }

        # product type -> (blueprint, activity). Prefer a published blueprint.
        self.producers: dict[int, tuple[int, Activity]] = {}
        self.inventors: dict[int, list[int]] = defaultdict(list)  # invented bp -> sources
        for bp in sorted(self.blueprints.values(), key=lambda b: not self._published(b.type_id)):
            for activity in (Activity.MANUFACTURING, Activity.REACTION):
                spec = bp.activities.get(activity)
                if spec is None:
                    continue
                for product in spec.products:
                    self.producers.setdefault(product.type_id, (bp.type_id, activity))
            invention = bp.activities.get(Activity.INVENTION)
            if invention is not None:
                for product in invention.products:
                    self.inventors[product.type_id].append(bp.type_id)

    def _published(self, type_id: int) -> bool:
        info = self.types.get(type_id)
        return bool(info and info.published)

    def _load_dogma(self, conn: sqlite3.Connection) -> None:
        self.attribute_names = dict(
            conn.execute("SELECT attribute_id, name FROM dogma_attributes").fetchall()
        )
        self.attribute_ids = {name: attr for attr, name in self.attribute_names.items()}
        categories = _DOGMA_CATEGORIES + _DOGMA_EXTRA_CATEGORIES
        marks = ",".join("?" * len(categories))
        self.dogma: dict[int, dict[int, Decimal]] = defaultdict(dict)
        for type_id, attr, value in conn.execute(
            "SELECT v.type_id, v.attribute_id, v.value FROM type_dogma v "
            "JOIN types t ON t.type_id = v.type_id JOIN groups g ON g.group_id = t.group_id "
            f"WHERE g.category_id IN ({marks})",
            categories,
        ):
            self.dogma[type_id][attr] = _dec(value)

    # -- lookups --------------------------------------------------------------

    def item(self, type_id: int) -> Item | None:
        info = self.types.get(type_id)
        return info.item if info else None

    def type_id(self, name: str) -> int | None:
        return self.type_ids_by_name.get(name)

    def find_type(self, name: str) -> int | None:
        """Type id by name, ignoring case and surrounding spaces (for pasted text)."""
        return self._ids_by_lower_name.get(name.strip().lower())

    def attribute(self, type_id: int, name: str) -> Decimal | None:
        attr = self.attribute_ids.get(name)
        if attr is None:
            return None
        return self.dogma.get(type_id, {}).get(attr)

    def system(self, name_or_id: str | int) -> SolarSystem | None:
        if isinstance(name_or_id, int):
            return self.systems.get(name_or_id)
        system_id = self.system_ids_by_name.get(name_or_id.lower())
        return self.systems.get(system_id) if system_id is not None else None

    def search(self, text: str, limit: int = 20) -> list[TypeInfo]:
        """Published types whose name contains ``text``; prefix matches first."""
        needle = text.strip().lower()
        if not needle:
            return []
        hits = [t for t in self.types.values() if t.published and needle in t.item.name.lower()]
        hits.sort(key=lambda t: (not t.item.name.lower().startswith(needle), t.item.name))
        return hits[:limit]
